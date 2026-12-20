#!/usr/bin/env python3
"""Backward-compatible wrapper over ``sonicshield_lab.cli.rx``."""

from __future__ import annotations

from pathlib import Path
import sys

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from sonicshield_lab.cli.rx import (  # noqa: E402, F401
    GOOD_SNR,
    MARGINAL_SNR,
    MAX_EQUALIZABLE_TILT_DB,
    SYNC_BANNER,
    VERIFIED_HOLD_SEC,
    WEAK_SNR,
    BandCheck,
    HudRenderer,
    LiveCapture,
    ReceiverUiState,
    apply_events,
    classify_link,
    format_check_report,
    list_devices,
    log_audit,
    main,
    parse_args,
    pcm_levels,
    print_exit_summary,
    record_metrics,
    render_audit_lines,
    render_band_lines,
    render_dissector_lines,
    render_history_lines,
    render_mic_level_lines,
    render_payload_lines,
    render_status_banner_lines,
    resolve_modes,
    resolve_recorder,
    run_link_check,
    run_live_capture,
    run_wav_input,
    settle_verified_banner,
    update_level,
)

__all__ = [
    "BandCheck",
    "GOOD_SNR",
    "HudRenderer",
    "LiveCapture",
    "MARGINAL_SNR",
    "MAX_EQUALIZABLE_TILT_DB",
    "ReceiverUiState",
    "SYNC_BANNER",
    "VERIFIED_HOLD_SEC",
    "WEAK_SNR",
    "apply_events",
    "classify_link",
    "format_check_report",
    "list_devices",
    "log_audit",
    "main",
    "parse_args",
    "pcm_levels",
    "print_exit_summary",
    "record_metrics",
    "render_audit_lines",
    "render_band_lines",
    "render_dissector_lines",
    "render_history_lines",
    "render_mic_level_lines",
    "render_payload_lines",
    "render_status_banner_lines",
    "resolve_modes",
    "resolve_recorder",
    "run_link_check",
    "run_live_capture",
    "run_wav_input",
    "settle_verified_banner",
    "update_level",
]

if __name__ == "__main__":
    raise SystemExit(main())
