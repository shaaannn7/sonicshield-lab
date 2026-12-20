"""Shared CLI option parsers, profile resolution, key loading, and bounded validators."""

from __future__ import annotations

import argparse
import logging
import math
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from sonicshield_lab.config import SonicShieldConfig, load_config
from sonicshield_lab.core.bands import Band, canonical_band_name, resolve_band, resolve_rx_bands
from sonicshield_lab.core.modem import MODE_PRESETS, PROFILE_PRESETS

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
        if isinstance(value, float) and not math.isfinite(value):
            raise argparse.ArgumentTypeError(f"{name} must be finite, got {text!r}")
        if not lo <= value <= hi:
            raise argparse.ArgumentTypeError(f"{name} must be between {lo} and {hi}, got {value}")
        return value

    return parse


def finite_float_arg(name: str) -> Callable[[str], float]:
    """Return an argparse float converter that rejects NaN, Inf, and non-numeric strings."""

    def parse(text: str) -> float:
        try:
            val = float(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{name} must be a finite number, got {text!r}") from None
        if not math.isfinite(val):
            raise argparse.ArgumentTypeError(f"{name} must be finite, got {text!r}")
        return val

    return parse


def add_band_args(parser: argparse.ArgumentParser, *, allow_auto: bool = False) -> None:
    """Register unified ``--band``, legacy ``--mode``, ``--f0``, and ``--f1`` CLI options."""
    band_choices = ["audible", "normal", "mid", "ultrasonic", "high"]
    if allow_auto:
        band_choices.append("auto")
    mode_choices = sorted(MODE_PRESETS.keys()) + (["auto"] if allow_auto else [])
    parser.add_argument(
        "--band",
        choices=band_choices,
        default=None,
        help=(
            "Frequency band preset: 'audible' (alias 'normal', 1.8/2.6 kHz), 'mid' (7.2/8.1 kHz), "
            "'ultrasonic' (alias 'high', 16.2/17.2 kHz)"
            + (", or 'auto' (scan all)" if allow_auto else "")
        ),
    )
    parser.add_argument(
        "--mode",
        choices=mode_choices,
        default=None,
        help="Legacy frequency selector alias for --band (kept for backward compatibility)",
    )
    parser.add_argument("--f0", type=finite_float_arg("--f0"), default=None, help="Custom bit-0 carrier frequency (Hz)")
    parser.add_argument("--f1", type=finite_float_arg("--f1"), default=None, help="Custom bit-1 carrier frequency (Hz)")


def resolve_cli_bands(
    args: argparse.Namespace,
    cfg: SonicShieldConfig,
    *,
    allow_auto: bool = False,
    emit_warnings: bool = True,
) -> tuple[list[Band], bool]:
    """Resolve CLI/env/config frequency band(s) and whether legacy 'high' naming applies.

    Precedence: CLI > env > config > default (TX='audible', RX/check/monitor='auto').
    Returns ``(bands, legacy_high_name)``.
    """
    cli_band: str | None = getattr(args, "band", None)
    cli_mode: str | None = getattr(args, "mode", None)
    cli_f0: float | None = getattr(args, "f0", None)
    cli_f1: float | None = getattr(args, "f1", None)
    sample_rate = int(getattr(args, "sample_rate", cfg.modem.sample_rate))
    bit_ms = int(getattr(args, "bit_ms", None) or cfg.modem.bit_ms)

    if cli_band is not None and cli_mode is not None:
        raise ValueError("Pass either --band or legacy --mode, not both")
    if (cli_band is not None or cli_mode is not None) and (cli_f0 is not None or cli_f1 is not None):
        raise ValueError("Cannot combine --band/--mode preset with custom --f0/--f1 frequencies")
    if (cli_f0 is not None) ^ (cli_f1 is not None):
        raise ValueError("Provide both --f0 and --f1 together")

    if cli_f0 is not None and cli_f1 is not None:
        return [
            resolve_band(
                name=None,
                f0=cli_f0,
                f1=cli_f1,
                sample_rate=sample_rate,
                bit_ms=bit_ms,
                emit_warnings=emit_warnings,
            )
        ], False

    if cli_band is not None:
        if allow_auto:
            return (
                resolve_rx_bands(
                    cli_band,
                    sample_rate=sample_rate,
                    bit_ms=bit_ms,
                    emit_warnings=emit_warnings,
                ),
                False,
            )
        return (
            [
                resolve_band(
                    cli_band,
                    sample_rate=sample_rate,
                    bit_ms=bit_ms,
                    emit_warnings=emit_warnings,
                )
            ],
            False,
        )

    if cli_mode is not None:
        legacy_high = cli_mode in ("high", "auto")
        if allow_auto:
            return (
                resolve_rx_bands(
                    cli_mode,
                    sample_rate=sample_rate,
                    bit_ms=bit_ms,
                    emit_warnings=emit_warnings,
                ),
                legacy_high,
            )
        return (
            [
                resolve_band(
                    cli_mode,
                    sample_rate=sample_rate,
                    bit_ms=bit_ms,
                    emit_warnings=emit_warnings,
                )
            ],
            legacy_high,
        )

    # Fallback to env > config > default
    if cfg.modem.f0 is not None or cfg.modem.f1 is not None:
        return [
            resolve_band(
                name=None,
                f0=cfg.modem.f0,
                f1=cfg.modem.f1,
                sample_rate=sample_rate,
                bit_ms=bit_ms,
                emit_warnings=emit_warnings,
            )
        ], False

    cfg_band = cfg.modem.band.strip().lower()
    if cfg_band and cfg_band != "custom":
        canon = canonical_band_name(cfg_band)
        if allow_auto:
            return (
                resolve_rx_bands(
                    canon,
                    sample_rate=sample_rate,
                    bit_ms=bit_ms,
                    emit_warnings=emit_warnings,
                ),
                False,
            )
        return (
            [
                resolve_band(
                    canon,
                    sample_rate=sample_rate,
                    bit_ms=bit_ms,
                    emit_warnings=emit_warnings,
                )
            ],
            False,
        )

    # Legacy mode setting or bare defaults
    env_mode_set = "SONICSHIELD_MODE" in os.environ
    raw_mode = cfg.modem.mode.strip().lower()
    if allow_auto and not env_mode_set and raw_mode == "audible":
        return (
            resolve_rx_bands(
                "auto",
                sample_rate=sample_rate,
                bit_ms=bit_ms,
                emit_warnings=emit_warnings,
            ),
            True,
        )
    if allow_auto:
        return (
            resolve_rx_bands(
                raw_mode,
                sample_rate=sample_rate,
                bit_ms=bit_ms,
                emit_warnings=emit_warnings,
            ),
            raw_mode in ("high", "auto"),
        )
    return (
        [
            resolve_band(
                "audible" if raw_mode == "auto" else raw_mode,
                sample_rate=sample_rate,
                bit_ms=bit_ms,
                emit_warnings=emit_warnings,
            )
        ],
        raw_mode == "high",
    )


def format_tx_announcement(band: Band) -> str:
    """Return mandatory visible TX carrier announcement line."""
    visibility = "audible" if band.audible else "near-inaudible"
    return f"TRANSMITTING band={band.name} f0={band.f0:.0f} f1={band.f1:.0f} ({visibility})"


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
