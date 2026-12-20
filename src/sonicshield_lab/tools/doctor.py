"""Support diagnostics bundle generator (`airgap doctor`) with strict secret redaction."""

from __future__ import annotations

import argparse
import importlib.metadata as md
import io
import json
import logging
import os
import platform
import sys
import zipfile
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sonicshield_lab import __version__
from sonicshield_lab.audio.backends import list_audio_devices
from sonicshield_lab.cli.common import PSK_ENV_VAR, add_band_args, preparse_config, resolve_cli_bands
from sonicshield_lab.config import SonicShieldConfig, default_config_path, dump_config_toml
from sonicshield_lab.core.bands import Band
from sonicshield_lab.logging_config import configure_logging
from sonicshield_lab.tools.preflight import format_preflight_report, run_preflight_checks

logger = logging.getLogger(__name__)
MAX_OPTIONAL_WAV_BYTES = 10 * 1024 * 1024


def _installed_pkg_version(name: str) -> str:
    try:
        return str(md.version(name))
    except md.PackageNotFoundError:
        return "not-installed"


def _redacted_env_summary() -> dict[str, str]:
    tracked = (
        "SONICSHIELD_CONFIG",
        "SONICSHIELD_BAND",
        "SONICSHIELD_F0",
        "SONICSHIELD_F1",
        "SONICSHIELD_MODE",
        "SONICSHIELD_SAMPLE_RATE",
        "SONICSHIELD_BIT_MS",
        "SONICSHIELD_FEC",
        "SONICSHIELD_PROFILE",
        "SONICSHIELD_VOLUME",
        "SONICSHIELD_DELAY",
        "SONICSHIELD_GAP",
        "SONICSHIELD_PLAYBACK_BACKEND",
        "SONICSHIELD_CAPTURE_BACKEND",
        "SONICSHIELD_CAPTURE_SOURCE",
        "SONICSHIELD_WEB_HOST",
        "SONICSHIELD_WEB_PORT",
        PSK_ENV_VAR,
    )
    out: dict[str, str] = {}
    for var in tracked:
        val = os.environ.get(var)
        if val is None:
            out[var] = "<unset>"
        elif var == PSK_ENV_VAR or "KEY" in var or "SECRET" in var:
            out[var] = f"<REDACTED len={len(val)}>"
        else:
            out[var] = val
    return out


def collect_diagnostics(
    *,
    cfg: SonicShieldConfig,
    config_path: Path | None = None,
    self_test: bool = True,
    attach_wav: Path | None = None,
    bands: list[Band] | None = None,
) -> dict[str, Any]:
    """Collect redacted system, config, audio device, and preflight diagnostics."""
    checks, exit_code = run_preflight_checks(
        sample_rate=cfg.modem.sample_rate,
        bit_ms=cfg.modem.bit_ms,
        config_path=config_path,
        self_test=self_test,
        bands=bands,
        live_probe=False,
    )
    devices = [asdict(d) for d in list_audio_devices()]
    packages = {
        pkg: _installed_pkg_version(pkg)
        for pkg in ("numpy", "tomli", "sounddevice", "fastapi", "uvicorn", "matplotlib")
    }
    resolved_cfg_path = config_path.expanduser() if config_path is not None else default_config_path()

    wav_info: dict[str, Any] | None = None
    if attach_wav is not None:
        wav_p = attach_wav.expanduser()
        if not wav_p.is_file():
            raise FileNotFoundError(f"Attached WAV file not found: {wav_p}")
        size = wav_p.stat().st_size
        if size > MAX_OPTIONAL_WAV_BYTES:
            raise ValueError(f"Attached WAV exceeds {MAX_OPTIONAL_WAV_BYTES // (1024 * 1024)} MiB bundle limit")
        wav_info = {"filename": wav_p.name, "size_bytes": size}

    return {
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sonicshield_version": __version__,
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
        "packages": packages,
        "config_path": str(resolved_cfg_path),
        "config_exists": resolved_cfg_path.exists(),
        "config": asdict(cfg),
        "env_summary": _redacted_env_summary(),
        "audio_included": wav_info is not None,
        "attached_wav": wav_info,
        "devices": devices,
        "preflight_exit_code": exit_code,
        "preflight": [asdict(c) for c in checks],
    }


def format_doctor_summary(diag: dict[str, Any]) -> str:
    """Render concise plain-text support summary from ``collect_diagnostics`` output."""
    lines = [
        f"SonicShield Lab Diagnostics v{diag['sonicshield_version']}",
        f"Generated (UTC): {diag['generated_utc']}",
        f"Platform: {diag['platform']['system']} {diag['platform']['release']} ({diag['platform']['machine']})",
        f"Python: {diag['python_version']} ({diag['python_implementation']})",
        f"Config: {diag['config_path']} (exists={diag['config_exists']})",
        f"Audio captured/attached: {'YES (opt-in)' if diag['audio_included'] else 'NO (redacted default)'}",
        f"PSK env status: {diag['env_summary'].get(PSK_ENV_VAR, '<unset>')}",
        "",
        "Packages:",
    ]
    for pkg, ver in diag["packages"].items():
        lines.append(f"  - {pkg}: {ver}")
    lines.append("")
    lines.append(f"Audio devices visible: {len(diag['devices'])}")
    for d in diag["devices"]:
        mon = " [MONITOR]" if d.get("is_monitor") else ""
        lines.append(f"  - [{d['backend']}] {d['direction']:<6} {d['name']}{mon}")
    lines.append("")
    from sonicshield_lab.tools.preflight import PreflightCheck

    lines.append(format_preflight_report([PreflightCheck(**c) for c in diag["preflight"]]))
    return "\n".join(lines)


def write_diagnostics_bundle(
    diag: dict[str, Any],
    out_path: Path,
    *,
    cfg: SonicShieldConfig,
    attach_wav: Path | None = None,
) -> Path:
    """Write a redacted support bundle ``.zip`` (with no audio unless ``attach_wav`` is passed)."""
    target = out_path.expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    summary_txt = format_doctor_summary(diag)
    diag_json = json.dumps(diag, indent=2) + "\n"
    cfg_toml = dump_config_toml(cfg)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("diagnostics.json", diag_json)
        zf.writestr("summary.txt", summary_txt + "\n")
        zf.writestr("config_resolved.toml", cfg_toml)
        if attach_wav is not None:
            wav_p = attach_wav.expanduser()
            zf.write(wav_p, arcname=f"opt_in_audio/{wav_p.name}")

    target.write_bytes(buf.getvalue())
    return target


def build_parser(cfg: SonicShieldConfig) -> argparse.ArgumentParser:
    del cfg
    ap = argparse.ArgumentParser(
        prog="airgap doctor",
        description="Collect a redacted SonicShield Lab diagnostics bundle (excludes keys and audio by default).",
    )
    ap.add_argument("--config", type=Path, default=None, help="Path to TOML configuration file")
    ap.add_argument("--verbose", action="store_true", help="Enable structured debug logging")
    add_band_args(ap, allow_auto=True)
    ap.add_argument("--out", type=Path, default=None, help="Write zipped diagnostics bundle to PATH (.zip)")
    ap.add_argument("--json", action="store_true", help="Print full diagnostics JSON to stdout")
    ap.add_argument("--no-self-test", action="store_true", help="Skip DSP loopback self-test")
    ap.add_argument(
        "--attach-wav",
        type=Path,
        default=None,
        help="Optionally include one WAV sample (<= 10 MiB) inside the support bundle",
    )
    return ap


def parse_args(argv: list[str] | None = None, *, cfg: SonicShieldConfig | None = None) -> argparse.Namespace:
    known, resolved_cfg = preparse_config(argv, cfg=cfg)
    parser = build_parser(resolved_cfg)
    args = parser.parse_args(argv)
    args.config = known.config
    args.resolved_config = resolved_cfg
    has_band = any(getattr(args, a, None) is not None for a in ("band", "mode", "f0", "f1"))
    if has_band:
        bands, _ = resolve_cli_bands(args, resolved_cfg, allow_auto=True, emit_warnings=False)
        args._resolved_bands = bands
    else:
        args._resolved_bands = None
    return args


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(verbose=bool(args.verbose))
    try:
        diag = collect_diagnostics(
            cfg=args.resolved_config,
            config_path=args.config,
            self_test=not args.no_self_test,
            attach_wav=args.attach_wav,
            bands=getattr(args, "_resolved_bands", None),
        )
        if args.out is not None:
            out_zip = write_diagnostics_bundle(diag, args.out, cfg=args.resolved_config, attach_wav=args.attach_wav)
            print(f"Wrote redacted diagnostics bundle to {out_zip}")
        elif args.json:
            print(json.dumps(diag, indent=2))
        else:
            print(format_doctor_summary(diag))
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 0 if diag["preflight_exit_code"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
