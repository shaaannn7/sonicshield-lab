"""Hardware, OS audio tool, permissions, and offline DSP self-test preflight checker."""

from __future__ import annotations

import argparse
import json
import logging
import platform
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from sonicshield_lab.audio.backends import (
    AudioBackendUnavailable,
    list_audio_devices,
    resolve_capture_backend,
    resolve_playback_backend,
    sounddevice_available,
)
from sonicshield_lab.cli.common import bounded_arg, preparse_config
from sonicshield_lab.config import SonicShieldConfig, default_config_path
from sonicshield_lab.core.modem import (
    MODE_PRESETS,
    StreamDemodulator,
    synthesize_fsk_samples,
)
from sonicshield_lab.logging_config import configure_logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PreflightCheck:
    """Single preflight readiness check entry."""

    name: str
    status: str  # "PASS", "WARN", "FAIL"
    detail: str
    remediation: str = ""


def _check_config_dir(cfg_path: Path) -> PreflightCheck:
    parent = cfg_path.parent
    exists_note = "exists" if cfg_path.exists() else "using defaults (not yet created)"
    try:
        if parent.exists():
            writable = parent.is_dir() and _dir_writable(parent)
        else:
            probe = parent.parent if parent.parent.exists() else Path.home()
            writable = _dir_writable(probe)
        if writable:
            return PreflightCheck("config", "PASS", f"{cfg_path} ({exists_note})")
        return PreflightCheck(
            "config",
            "WARN",
            f"Config parent not writable: {parent}",
            "Pass --config /writable/path/config.toml if saving settings.",
        )
    except OSError as exc:
        return PreflightCheck("config", "WARN", f"Config probe error: {exc}")


def _dir_writable(directory: Path) -> bool:
    import os

    return os.access(directory, os.W_OK)


def _check_dsp_self_test(sample_rate: int, bit_ms: int) -> PreflightCheck:
    started = time.monotonic()
    payload = b"SONICSHIELD_PREFLIGHT"
    modes = [MODE_PRESETS["high"], MODE_PRESETS["audible"]]
    demod = StreamDemodulator(modes, sample_rate=sample_rate, bit_ms=bit_ms)
    lead = np.zeros(int(sample_rate * 0.15), dtype=np.float64)
    v1_sig = synthesize_fsk_samples(
        payload, MODE_PRESETS["audible"], sample_rate=sample_rate, bit_ms=bit_ms, fec=False
    )
    v2_sig = synthesize_fsk_samples(
        payload, MODE_PRESETS["high"], sample_rate=sample_rate, bit_ms=bit_ms, fec=True
    )
    tail = np.zeros(int(sample_rate * 0.25), dtype=np.float64)
    full = np.concatenate([lead, v1_sig, lead, v2_sig, tail])

    events = []
    chunk = max(256, demod.step_samples * 8)
    for off in range(0, full.size, chunk):
        events.extend(demod.feed(full[off : off + chunk]))
    events.extend(demod.flush())
    elapsed_ms = (time.monotonic() - started) * 1000.0

    ok_modes = {ev.mode.name for ev in events if ev.kind == "frame_ok" and ev.payload_bytes == payload}
    if ok_modes == {"audible", "high"}:
        return PreflightCheck(
            "dsp_loopback",
            "PASS",
            f"v1 audible + v2 FEC high decoded ({sample_rate} Hz, {bit_ms} ms/bit in {elapsed_ms:.0f} ms)",
        )
    return PreflightCheck(
        "dsp_loopback",
        "FAIL",
        f"Expected v1+v2 loopback decode, got modes={sorted(ok_modes)}",
        "Verify --sample-rate is >= 40000 Hz when testing 16.2/17.2 kHz high band.",
    )


def run_preflight_checks(
    *,
    sample_rate: int = 48000,
    bit_ms: int = 50,
    config_path: Path | None = None,
    self_test: bool = True,
) -> tuple[list[PreflightCheck], int]:
    """Execute environment, audio backend, device, and optional DSP self-tests.

    Returns ``(checks, suggested_exit_code)`` where exit code is ``0`` unless any check failed.
    """
    checks: list[PreflightCheck] = []

    py_ver = platform.python_version()
    py_ok = sys.version_info >= (3, 10)
    checks.append(
        PreflightCheck(
            "python_runtime",
            "PASS" if py_ok else "FAIL",
            f"Python {py_ver} on {platform.system()} ({platform.machine()})",
            "" if py_ok else "SonicShield Lab requires Python 3.10 or newer.",
        )
    )
    checks.append(PreflightCheck("numpy", "PASS", f"NumPy {np.__version__}"))

    checks.append(
        PreflightCheck(
            "portaudio_extra",
            "PASS" if sounddevice_available() else "WARN",
            "sounddevice installed" if sounddevice_available() else "sounddevice not installed (optional [audio] extra)",
            "" if sounddevice_available() else "Optional for Windows/macOS live I/O: pip install \"sonicshield-lab[audio]\"",
        )
    )

    cfg_target = config_path.expanduser() if config_path is not None else default_config_path()
    checks.append(_check_config_dir(cfg_target))

    try:
        pb = resolve_playback_backend("auto")
        checks.append(PreflightCheck("playback_backend", "PASS", f"Resolved playback: {pb.display_label}"))
    except AudioBackendUnavailable as exc:
        checks.append(
            PreflightCheck(
                "playback_backend",
                "WARN",
                str(exc),
                "Install PipeWire/PulseAudio/ALSA tools (Linux) or pip install \"sonicshield-lab[audio]\".",
            )
        )

    try:
        cap = resolve_capture_backend("auto", sample_rate=sample_rate)
        checks.append(PreflightCheck("capture_backend", "PASS", f"Resolved capture: {cap.display_label}"))
    except AudioBackendUnavailable as exc:
        checks.append(
            PreflightCheck(
                "capture_backend",
                "WARN",
                str(exc),
                "Install pulseaudio-utils/pipewire-bin/alsa-utils or pip install \"sonicshield-lab[audio]\".",
            )
        )

    devices = list_audio_devices()
    in_devs = [d for d in devices if d.direction == "input"]
    phys_in = [d for d in in_devs if not d.is_monitor]
    if phys_in:
        checks.append(
            PreflightCheck(
                "input_devices",
                "PASS",
                f"{len(phys_in)} physical input source(s) detected (first: {phys_in[0].name})",
            )
        )
    elif in_devs:
        checks.append(
            PreflightCheck(
                "input_devices",
                "WARN",
                f"Only monitor loopback sources found ({len(in_devs)}); no hardware microphone visible",
                "Verify microphone mute/privacy permission or plug in a USB mic before stage demo.",
            )
        )
    else:
        checks.append(
            PreflightCheck(
                "input_devices",
                "WARN",
                "No live input devices enumerated (offline --wav loopback still works)",
                "Run `airgap rx --list-devices` on target laptop or verify OS microphone permissions.",
            )
        )

    if self_test:
        checks.append(_check_dsp_self_test(sample_rate, bit_ms))

    has_fail = any(c.status == "FAIL" for c in checks)
    return checks, (1 if has_fail else 0)


def format_preflight_report(checks: list[PreflightCheck]) -> str:
    """Format preflight check results as an operator-friendly table."""
    lines = ["SONICSHIELD LAB PREFLIGHT CHECK", "=" * 68]
    for chk in checks:
        lines.append(f"[{chk.status:<4}] {chk.name:<18} {chk.detail}")
        if chk.remediation:
            lines.append(f"       -> Fix: {chk.remediation}")
    passes = sum(1 for c in checks if c.status == "PASS")
    warns = sum(1 for c in checks if c.status == "WARN")
    fails = sum(1 for c in checks if c.status == "FAIL")
    lines.append("-" * 68)
    lines.append(f"Summary: {passes} PASS | {warns} WARN | {fails} FAIL")
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None, *, cfg: SonicShieldConfig | None = None) -> argparse.Namespace:
    known, resolved_cfg = preparse_config(argv, cfg=cfg)
    ap = argparse.ArgumentParser(description="SonicShield Lab — Audio, Config & DSP Preflight Check")
    ap.add_argument("--config", type=Path, default=known.config, help="Path to TOML configuration file")
    ap.add_argument("--verbose", action="store_true", help="Enable structured debug logging")
    ap.add_argument(
        "--sample-rate",
        type=bounded_arg(int, 8000, 192000, "--sample-rate"),
        default=resolved_cfg.modem.sample_rate,
        help="Sample rate for DSP loopback check (default: 48000)",
    )
    ap.add_argument(
        "--bit-ms",
        type=bounded_arg(int, 20, 500, "--bit-ms"),
        default=resolved_cfg.modem.bit_ms,
        help="Bit duration in ms for DSP loopback check (default: 50)",
    )
    ap.add_argument("--no-self-test", action="store_true", help="Skip offline v1/v2 DSP roundtrip check")
    ap.add_argument("--strict", action="store_true", help="Exit 1 on warnings as well as failures")
    ap.add_argument("--json", action="store_true", help="Output JSON report")
    return ap.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(verbose=args.verbose)
    checks, rc = run_preflight_checks(
        sample_rate=args.sample_rate,
        bit_ms=args.bit_ms,
        config_path=args.config,
        self_test=not args.no_self_test,
    )
    if args.json:
        print(json.dumps({"checks": [asdict(c) for c in checks]}, indent=2))
    else:
        print(format_preflight_report(checks))
    if args.strict and any(c.status in ("WARN", "FAIL") for c in checks):
        return 1
    return rc
