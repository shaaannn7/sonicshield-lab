"""Hardware, OS audio tool, permissions, and offline DSP self-test preflight checker."""

from __future__ import annotations

import argparse
import json
import logging
import platform
import sys
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from sonicshield_lab.audio.backends import (
    AudioBackendUnavailable,
    CaptureBackend,
    PlaybackBackend,
    list_audio_devices,
    resolve_capture_backend,
    resolve_playback_backend,
    sounddevice_available,
)
from sonicshield_lab.cli.common import add_band_args, bounded_arg, preparse_config, resolve_cli_bands
from sonicshield_lab.config import SonicShieldConfig, default_config_path
from sonicshield_lab.core.bands import Band, collect_band_warnings
from sonicshield_lab.core.link import MARGINAL_SNR, BandCheck, pcm_levels
from sonicshield_lab.core.modem import (
    StreamDemodulator,
    synthesize_calibration_samples,
    synthesize_fsk_samples,
    write_wav,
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


def _check_dsp_self_test(
    sample_rate: int,
    bit_ms: int,
    *,
    bands: list[Band] | None = None,
) -> PreflightCheck:
    started = time.monotonic()
    payload = b"SONICSHIELD_PREFLIGHT"
    if bands:
        target_bands = bands
    else:
        from sonicshield_lab.core.bands import BAND_PRESETS

        target_bands = [BAND_PRESETS["ultrasonic"], BAND_PRESETS["audible"]]
    modes = [b.to_frequency_mode(legacy_high_name=(b.name == "ultrasonic" and len(target_bands) > 1)) for b in target_bands]
    demod = StreamDemodulator(modes, sample_rate=sample_rate, bit_ms=bit_ms, exclusive_lock=len(modes) > 1)
    checks = [BandCheck(mode=d.mode) for d in demod.demodulators]
    for d, bc in zip(demod.demodulators, checks, strict=True):
        d.metrics_sink = bc.feed

    lead = np.zeros(int(sample_rate * 0.15), dtype=np.float64)
    tail = np.zeros(int(sample_rate * 0.25), dtype=np.float64)
    segments: list[np.ndarray] = []
    for idx, m in enumerate(modes):
        use_fec = (idx % 2 == 0) if len(modes) > 1 else True
        segments.append(lead)
        segments.append(
            synthesize_fsk_samples(payload, m, sample_rate=sample_rate, bit_ms=bit_ms, fec=use_fec)
        )
        segments.append(
            synthesize_calibration_samples(m, sample_rate=sample_rate, tone_ms=300, volume=0.7)
        )
    segments.append(tail)
    full = np.concatenate(segments)

    events = []
    chunk = max(256, demod.step_samples * 8)
    for off in range(0, full.size, chunk):
        events.extend(demod.feed(full[off : off + chunk]))
    events.extend(demod.flush())
    elapsed_ms = (time.monotonic() - started) * 1000.0

    ok_names = {ev.mode.name for ev in events if ev.kind == "frame_ok" and ev.payload_bytes == payload}
    expected_names = {m.name for m in modes}
    snr_summary = ", ".join(
        f"{b.name}(f0={bc.best0:.1f}x,f1={bc.best1:.1f}x)"
        for b, bc in zip(target_bands, checks, strict=True)
    )
    if expected_names <= ok_names:
        return PreflightCheck(
            "dsp_loopback",
            "PASS",
            f"Decoded {snr_summary} ({sample_rate} Hz, {bit_ms} ms/bit in {elapsed_ms:.0f} ms)",
        )
    return PreflightCheck(
        "dsp_loopback",
        "FAIL",
        f"Expected loopback decode for {sorted(expected_names)}, got {sorted(ok_names)}",
        "Verify --sample-rate supports the selected band's carrier frequencies.",
    )


def _check_speaker_to_mic_tones(
    bands: list[Band],
    *,
    sample_rate: int,
    bit_ms: int,
    playback: PlaybackBackend,
    capture: CaptureBackend,
) -> PreflightCheck:
    """Emit a brief low-volume calibration burst and measure live per-tone mic SNRs."""
    probe_band = bands[0]
    mode = probe_band.to_frequency_mode()
    tone_sig = synthesize_calibration_samples(mode, sample_rate=sample_rate, tone_ms=150, volume=0.25)
    demod = StreamDemodulator([mode], sample_rate=sample_rate, bit_ms=bit_ms, exclusive_lock=False)
    chk = BandCheck(mode=demod.demodulators[0].mode)
    demod.demodulators[0].metrics_sink = chk.feed
    peak_dbfs = -120.0

    with tempfile.NamedTemporaryFile(suffix=".wav", prefix="sonicshield_probe_", delete=False) as tf:
        wav_path = Path(tf.name)
    play_err: list[str] = []
    try:
        write_wav(wav_path, tone_sig, sample_rate=sample_rate)

        def _play() -> None:
            try:
                playback.play_wav(wav_path, sample_rate=sample_rate)
            except Exception as exc:  # pragma: no cover - hardware/OS dependent
                play_err.append(str(exc))

        t = threading.Thread(target=_play, daemon=True)
        chunk_samples = demod.step_samples * 4
        hard_deadline = time.monotonic() + 2.5
        done_at: float | None = None
        with capture.open_stream(sample_rate, chunk_samples) as cap:
            t.start()
            for raw in cap.raw_chunks():
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
                _, p_db = pcm_levels(pcm)
                peak_dbfs = max(peak_dbfs, p_db)
                demod.feed(pcm)
                now = time.monotonic()
                if not t.is_alive() and done_at is None:
                    done_at = now + 0.2
                if now >= hard_deadline or (done_at is not None and now >= done_at):
                    break
        t.join(timeout=1.0)
    except Exception as exc:  # pragma: no cover - OS capture backend failures
        return PreflightCheck(
            "speaker_mic_tones",
            "WARN",
            f"Live speaker-to-mic tone probe could not complete: {exc}",
            "Check microphone mute switch and OS audio permissions.",
        )
    finally:
        wav_path.unlink(missing_ok=True)

    if play_err:
        return PreflightCheck(
            "speaker_mic_tones",
            "WARN",
            f"Playback failed during live probe ({probe_band.name}): {play_err[0]}",
        )
    min_snr = min(chk.best0, chk.best1)
    detail = (
        f"band={probe_band.name} f0({mode.f0:.0f}Hz)={chk.best0:.1f}x "
        f"f1({mode.f1:.0f}Hz)={chk.best1:.1f}x peak={peak_dbfs:.1f} dBFS"
    )
    if min_snr >= MARGINAL_SNR:
        return PreflightCheck("speaker_mic_tones", "PASS", detail)
    return PreflightCheck(
        "speaker_mic_tones",
        "WARN",
        f"Low live mic pickup ({detail})",
        "Unmute speaker/mic, raise speaker volume slightly, or disable mic noise suppression.",
    )


def run_preflight_checks(
    *,
    sample_rate: int = 48000,
    bit_ms: int = 50,
    config_path: Path | None = None,
    self_test: bool = True,
    bands: list[Band] | None = None,
    live_probe: bool = False,
) -> tuple[list[PreflightCheck], int]:
    """Execute environment, audio backend, device, and optional DSP/tone checks.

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

    pb_obj: PlaybackBackend | None = None
    try:
        pb_obj = resolve_playback_backend("auto")
        checks.append(PreflightCheck("playback_backend", "PASS", f"Resolved playback: {pb_obj.display_label}"))
    except AudioBackendUnavailable as exc:
        checks.append(
            PreflightCheck(
                "playback_backend",
                "WARN",
                str(exc),
                "Install PipeWire/PulseAudio/ALSA tools (Linux) or pip install \"sonicshield-lab[audio]\".",
            )
        )

    cap_obj: CaptureBackend | None = None
    try:
        cap_obj = resolve_capture_backend("auto", sample_rate=sample_rate)
        checks.append(PreflightCheck("capture_backend", "PASS", f"Resolved capture: {cap_obj.display_label}"))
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
        checks.append(_check_dsp_self_test(sample_rate, bit_ms, bands=bands))
        if live_probe and pb_obj is not None and cap_obj is not None and (phys_in or in_devs):
            target_bands = bands if bands else list(resolve_rx_bands_fallback(sample_rate, bit_ms))
            checks.append(
                _check_speaker_to_mic_tones(
                    target_bands,
                    sample_rate=sample_rate,
                    bit_ms=bit_ms,
                    playback=pb_obj,
                    capture=cap_obj,
                )
            )
        elif live_probe:
            checks.append(
                PreflightCheck(
                    "speaker_mic_tones",
                    "WARN",
                    "No speaker+microphone device pair available; skipped live per-tone probe",
                )
            )

    has_fail = any(c.status == "FAIL" for c in checks)
    return checks, (1 if has_fail else 0)


def resolve_rx_bands_fallback(sample_rate: int, bit_ms: int) -> list[Band]:
    from sonicshield_lab.core.bands import resolve_rx_bands

    return resolve_rx_bands("auto", sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)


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
    add_band_args(ap, allow_auto=True)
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
    ap.add_argument(
        "--no-live-probe",
        action="store_true",
        help="Skip live speaker-to-mic calibration tone level check",
    )
    ap.add_argument("--strict", action="store_true", help="Exit 1 on warnings as well as failures")
    ap.add_argument("--json", action="store_true", help="Output JSON report")
    args = ap.parse_args(argv)
    bands, _ = resolve_cli_bands(args, resolved_cfg, allow_auto=True, emit_warnings=False)
    args._resolved_bands = bands
    args._band_warnings = [
        msg for b in bands for msg in collect_band_warnings(b, sample_rate=args.sample_rate)
    ]
    return args


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(verbose=args.verbose)
    for warn_msg in getattr(args, "_band_warnings", ()):
        print(f"warning: {warn_msg}", file=sys.stderr)
    has_explicit_band = any(
        getattr(args, attr, None) is not None for attr in ("band", "mode", "f0", "f1")
    )
    checks, rc = run_preflight_checks(
        sample_rate=args.sample_rate,
        bit_ms=args.bit_ms,
        config_path=args.config,
        self_test=not args.no_self_test,
        bands=args._resolved_bands if has_explicit_band else None,
        live_probe=(not args.no_self_test) and (not args.no_live_probe),
    )
    if args.json:
        print(json.dumps({"checks": [asdict(c) for c in checks]}, indent=2))
    else:
        print(format_preflight_report(checks))
    if args.strict and any(c.status in ("WARN", "FAIL") for c in checks):
        return 1
    return rc
