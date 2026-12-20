#!/usr/bin/env python3
"""Backward-compatible wrapper over ``sonicshield_lab.cli.tx``."""

from __future__ import annotations

from pathlib import Path
import sys

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from sonicshield_lab.cli.tx import (  # noqa: E402, F401
    FEC_CHUNK_BYTES,
    MAX_CHUNK_BYTES,
    WARMUP_MS,
    TxUiState,
    _describe_tx_phase,
    build_mode,
    estimate_frame_airtime_sec,
    estimate_message_airtime_sec,
    format_frame_strip_parts,
    large_message_warning,
    main,
    next_wav_path,
    parse_args,
    play_wav_with_progress,
    render_tx_banner,
    render_tx_panel_lines,
    render_tx_status_lines,
    resolve_player,
    run_interactive_loop,
    split_text_chunks,
    transmit_once,
    transmit_text,
    tx_stage_text,
)

__all__ = [
    "FEC_CHUNK_BYTES",
    "MAX_CHUNK_BYTES",
    "TxUiState",
    "WARMUP_MS",
    "_describe_tx_phase",
    "build_mode",
    "estimate_frame_airtime_sec",
    "estimate_message_airtime_sec",
    "format_frame_strip_parts",
    "large_message_warning",
    "main",
    "next_wav_path",
    "parse_args",
    "play_wav_with_progress",
    "render_tx_banner",
    "render_tx_panel_lines",
    "render_tx_status_lines",
    "resolve_player",
    "run_interactive_loop",
    "split_text_chunks",
    "transmit_once",
    "transmit_text",
    "tx_stage_text",
]

if __name__ == "__main__":
    raise SystemExit(main())
