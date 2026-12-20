"""Shared CLI option parsers, profile resolution, key loading, and bounded validators."""

from __future__ import annotations

import argparse
import logging
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from sonicshield_lab.config import SonicShieldConfig, load_config
from sonicshield_lab.core.modem import PROFILE_PRESETS

logger = logging.getLogger(__name__)
_T = TypeVar("_T", int, float)
PSK_ENV_VAR = "SONICSHIELD_PSK"


def bounded_arg(cast: Callable[[str], _T], lo: _T, hi: _T, name: str) -> Callable[[str], _T]:
    """Return an argparse converter validating numeric values inside ``[lo, hi]``."""

    def parse(text: str) -> _T:
        try:
            value = cast(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a number, got {text!r}") from None
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError(f"{name} must be between {lo} and {hi}, got {value}")
        return value

    return parse


def preparse_config(
    argv: list[str] | None,
    *,
    cfg: SonicShieldConfig | None = None,
) -> tuple[argparse.Namespace, SonicShieldConfig]:
    """Pre-parse ``--config`` and ``--verbose`` before building subcommand defaults."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config", type=Path, default=None)
    pre.add_argument("--verbose", action="store_true")
    known, _ = pre.parse_known_args(argv)
    resolved_cfg = cfg if cfg is not None else load_config(known.config)
    return known, resolved_cfg


def add_profile_arg(parser: argparse.ArgumentParser, cfg: SonicShieldConfig) -> None:
    """Register ``--profile`` on subcommand parsers."""
    default_prof = cfg.modem.profile or None
    parser.add_argument(
        "--profile",
        choices=sorted(PROFILE_PRESETS.keys()),
        default=default_prof,
        help="Reliability preset: 'fast' (30ms v1), 'standard' (50ms v2 FEC), 'robust' (100ms v2 FEC)",
    )


def resolve_profile_args(
    args: argparse.Namespace,
    cfg: SonicShieldConfig,
    *,
    include_fec: bool = True,
) -> None:
    """Resolve ``args.bit_ms`` (and optionally ``args.fec``) with CLI > profile > config precedence."""
    profile_name = getattr(args, "profile", None)
    preset = PROFILE_PRESETS[profile_name] if profile_name else None
    base_bit_ms = preset.bit_ms if preset is not None else cfg.modem.bit_ms
    if getattr(args, "bit_ms", None) is None:
        args.bit_ms = base_bit_ms
    if include_fec:
        base_fec = preset.fec if preset is not None else cfg.modem.fec
        if getattr(args, "fec", None) is None:
            args.fec = base_fec


def add_auth_args(parser: argparse.ArgumentParser, *, for_tx: bool = False) -> None:
    """Register ``--key`` and ``--key-file`` (plus ``--counter`` for TX) for v3 frames."""
    parser.add_argument(
        "--key",
        type=str,
        default=None,
        help="Pre-shared key string for v3 HMAC-SHA256 frames (prefer --key-file or SONICSHIELD_PSK)",
    )
    parser.add_argument(
        "--key-file",
        type=Path,
        default=None,
        help="Read pre-shared key bytes from file for v3 authenticated frames",
    )
    if for_tx:
        parser.add_argument(
            "--counter",
            type=bounded_arg(int, 1, 0xFFFFFFFF, "--counter"),
            default=1,
            help="Starting uint32 anti-replay counter for v3 authenticated frames (default: 1)",
        )


def resolve_auth_key(args: argparse.Namespace) -> bytes | None:
    """Resolve runtime PSK bytes from ``--key``, ``--key-file``, or ``SONICSHIELD_PSK``."""
    raw_key = getattr(args, "key", None)
    key_file = getattr(args, "key_file", None)
    if raw_key is not None and key_file is not None:
        raise ValueError("Pass either --key or --key-file, not both")

    if isinstance(raw_key, str):
        key_bytes = raw_key.encode("utf-8")
        if not key_bytes:
            raise ValueError("--key must not be empty")
        logger.warning(
            "Pre-shared key passed via --key is visible to local process listings; prefer --key-file or %s",
            PSK_ENV_VAR,
        )
        return key_bytes

    if key_file is not None:
        path = Path(key_file).expanduser()
        if not path.is_file():
            raise FileNotFoundError(f"Key file not found: {path}")
        if sys.platform != "win32":
            try:
                mode = stat.S_IMODE(path.stat().st_mode)
                if mode & 0o077:
                    logger.warning(
                        "Key file %s has permissive permissions (%03o); recommend `chmod 600`",
                        path,
                        mode,
                    )
            except OSError:
                pass
        key_bytes = path.read_bytes().rstrip(b"\r\n")
        if not key_bytes:
            raise ValueError(f"Key file must not be empty: {path}")
        return key_bytes

    env_val = os.environ.get(PSK_ENV_VAR)
    if env_val is not None:
        key_bytes = env_val.encode("utf-8")
        if not key_bytes:
            raise ValueError(f"{PSK_ENV_VAR} must not be empty when set")
        return key_bytes

    return None
