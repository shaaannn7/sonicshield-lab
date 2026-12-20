#!/usr/bin/env python3
"""SonicShield Lab — Projector-ready acoustic FSK receiver HUD and CLI."""

from __future__ import annotations

import argparse
import codecs
import logging
import shutil
import sys
import tempfile
import time
import wave
from collections import deque
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from sonicshield_lab.audio.backends import (
    AudioBackendError,
    CaptureBackend,
    CaptureStream,
    _SubprocessCaptureStream,
    build_capture_cmd,
    format_device_report,
    resolve_capture_backend,
)
from sonicshield_lab.cli.common import (
    add_auth_args,
    add_band_args,
    add_profile_arg,
    bounded_arg,
    preparse_config,
    resolve_auth_key,
    resolve_cli_bands,
    resolve_profile_args,
)
from sonicshield_lab.config import SonicShieldConfig
from sonicshield_lab.core.bands import (
    Band,
    band_from_frequency_mode,
    collect_band_warnings,
    resolve_rx_bands,
    spectrum_visual_bounds,
)
from sonicshield_lab.core.link import (
    GOOD_SNR,
    MARGINAL_SNR,
    WEAK_SNR,
    BandCheck,
    classify_link,
    pcm_levels,
)
from sonicshield_lab.core.link import MAX_EQUALIZABLE_TILT_DB as MAX_EQUALIZABLE_TILT_DB
from sonicshield_lab.core.modem import (
    FEC_HEADER_PARITY,
    BandMetrics,
    FrequencyMode,
    ReceiverEvent,
    StreamDemodulator,
    fec_parity_len,
    read_wav,
)
from sonicshield_lab.logging_config import configure_logging
from sonicshield_lab.tui.ui_kit import (
    BG_BADGE_ERR,
    BG_BADGE_IDLE,
    BG_BADGE_LOCK,
    BG_BADGE_OK,
    BG_BADGE_WARN,
    BG_BANNER_ERR,
    BG_BANNER_IDLE,
    BG_BANNER_LOCK,
    BG_BANNER_OK,
    BG_VOID,
    BOLD,
    FG_AMBER,
    FG_CRIMSON,
    FG_CYAN,
    FG_DIM_BAND,
    FG_MATRIX,
    FG_MID,
    FG_PHOSPHOR,
    FG_SLATE,
    RESET,
    SCAN_FRAMES,
    NonBlockingKeyReader,
    badge,
    box_bot,
    box_row,
    box_rule,
    box_split_row,
    box_split_rule,
    box_top,
    clip_ansi,
    display_width,
    format_color_spectrum,
    format_hex_ascii_lines,
    format_meter,
    format_scope_trace,
    format_uptime,
    format_waterfall_row,
    paint,
    printable_text,
    snr_to_db,
    tone_marker_columns,
    wrap_text,
    zoned_meter,
)

logger = logging.getLogger(__name__)

SYNC_BANNER = "0xAA 0xAA 0xD5 / 2A / B3 / 4C"  # v1 / v2 / v2-MF / v3 delimiters
VERIFIED_HOLD_SEC = 6.0


def resolve_recorder(backend: str, sample_rate: int, source: str | None) -> tuple[str, list[str]]:
    """Resolve CLI capture command for parecord, pw-record, or arecord."""
    candidates = ["parecord", "pw-record", "arecord"] if backend == "auto" else [backend]
    for tool in candidates:
        if tool not in ("parecord", "pw-record", "arecord"):
            continue
        exe = shutil.which(tool)
        if exe:
            return tool, build_capture_cmd(tool, exe, sample_rate, source)

    raise RuntimeError(
        f"No audio capture tool found (tried {', '.join(candidates)}). "
        "Install pulseaudio-utils, pipewire-bin, or alsa-utils, or use --backend sounddevice."
    )


def resolve_modes(args: argparse.Namespace) -> list[FrequencyMode]:
    """Resolve list of FSK modes to monitor simultaneously."""
    resolved = getattr(args, "_resolved_bands", None)
    legacy_high = bool(getattr(args, "_legacy_high", False))
    if isinstance(resolved, list) and resolved and all(isinstance(b, Band) for b in resolved):
        return [b.to_frequency_mode(legacy_high_name=legacy_high) for b in resolved]

    sr = int(getattr(args, "sample_rate", 48000))
    bms = int(getattr(args, "bit_ms", None) or 50)
    cli_band = getattr(args, "band", None)
    cli_mode = getattr(args, "mode", None)
    cli_f0 = getattr(args, "f0", None)
    cli_f1 = getattr(args, "f1", None)
    if cli_band is not None and cli_mode is not None:
        raise ValueError("Pass either --band or legacy --mode, not both")
    if (cli_band is not None or cli_mode is not None) and (cli_f0 is not None or cli_f1 is not None):
        raise ValueError("Specify either --band/--mode preset OR custom --f0/--f1 frequencies, not both")
    if cli_f0 is not None or cli_f1 is not None:
        bands = resolve_rx_bands(None, f0=cli_f0, f1=cli_f1, sample_rate=sr, bit_ms=bms, emit_warnings=False)
        return [b.to_frequency_mode(legacy_high_name=False) for b in bands]
    if cli_band is not None:
        bands = resolve_rx_bands(cli_band, sample_rate=sr, bit_ms=bms, emit_warnings=False)
        return [b.to_frequency_mode(legacy_high_name=False) for b in bands]
    raw_mode = cli_mode or "auto"
    bands = resolve_rx_bands(raw_mode, sample_rate=sr, bit_ms=bms, emit_warnings=False)
    return [b.to_frequency_mode(legacy_high_name=(raw_mode in ("high", "auto"))) for b in bands]


@dataclass
class ReceiverUiState:
    """Mutable SIGINT telemetry and presentation state rendered by the projector HUD."""

    status_text: str = "LISTENING FOR ACOUSTIC PREAMBLE..."
    status_tone: str = "idle"  # idle, locked, ok, err
    active_mode_label: str = "-"
    active_mode_name: str = ""
    active_snr: float = 0.0
    active_frame_version: int = 1
    expected_len: int = 0
    received_chars: list[str] = field(default_factory=list)
    received_raw_bytes: list[int] = field(default_factory=list)
    received_count: int = 0
    utf8: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")("replace")
    )
    last_bits: str = "--------"
    last_byte_hex: str = "--"
    last_char: str = "-"
    last_crc_note: str = f"Awaiting preamble {SYNC_BANNER}..."
    last_frame_raw: bytes = b""
    last_frame_len: int = 0
    last_frame_version: int = 1
    last_crc_bits: int = 8
    last_crc_actual: int | None = None
    last_crc_expected: int | None = None
    last_fec_corrected: int = 0
    last_err_note: str = ""
    verified_until: float = 0.0
    history: deque[str] = field(default_factory=lambda: deque(maxlen=6))
    # (ts, tag, mode_name, snr, byte_len, crc_hex, text)
    history_rows: deque[tuple[str, str, str, float, int, str, str]] = field(
        default_factory=lambda: deque(maxlen=6)
    )
    audit_log: deque[tuple[str, str, str]] = field(default_factory=lambda: deque(maxlen=12))
    waterfall: dict[str, deque[list[float]]] = field(default_factory=dict)
    score_trace: dict[str, deque[float]] = field(default_factory=dict)
    band_peak_snr: dict[str, float] = field(default_factory=dict)
    frames_ok: int = 0
    frames_err: int = 0
    frame_seq: int = 0
    total_bytes_rx: int = 0
    peak_snr: float = 0.0
    frame_tick: int = 0
    started_at: float = field(default_factory=time.monotonic)
    level_db: float = -120.0
    peak_db: float = -120.0
    level_warn: str = ""
    _silent_since: float | None = None
    _clip_until: float = 0.0
    auth_enabled: bool = False
    last_auth_status: str = ""  # "", "AUTHENTIC", "UNVERIFIED", "REPLAY"
    last_auth_counter: int = 0
    mf_active: bool = False
    mf_msg_id: int = 0
    mf_chunk_index: int = 0
    mf_chunk_total: int = 1
    mf_chunks_seen: int = 0
    _mf_seen_map: dict[tuple[int, int], set[int]] = field(default_factory=dict)
    band_cycle_key: str = "auto"
    configured_band_label: str = "AUTO [16.2/7.2/1.8k]"
    sample_rate: int = 48000
    custom_band: Band | None = None


RX_CYCLE_ORDER: tuple[str, ...] = ("auto", "audible", "mid", "ultrasonic")


def format_rx_band_header(bands: list[Band], key: str | None = None) -> str:
    """Format concise active RX band + tone frequencies for the HUD header."""
    if not bands:
        return "AUTO"
    if len(bands) > 1 or key == "auto":
        short = "+".join(
            ("ULT" if b.name == "ultrasonic" else b.name[:3].upper()) for b in bands
        )
        return f"AUTO [{short}]"
    b = bands[0]
    if b.f0 >= 10000.0 or b.f1 >= 10000.0:
        return f"{b.name.upper()} {b.f0 / 1000:.1f}/{b.f1 / 1000:.1f}k"
    return f"{b.name.upper()} {b.f0:.0f}/{b.f1:.0f}Hz"


def next_rx_band_key(current_key: str, *, custom_band: Band | None = None) -> str:
    """Advance live RX band selection through presets (and custom if configured)."""
    order = list(RX_CYCLE_ORDER)
    if custom_band is not None:
        order.append("custom")
    norm = current_key.strip().lower()
    if norm == "high":
        norm = "ultrasonic"
    elif norm == "normal":
        norm = "audible"
    if norm not in order:
        return order[0]
    return order[(order.index(norm) + 1) % len(order)]


def cycle_rx_band(
    ui: ReceiverUiState,
    demod: StreamDemodulator,
    *,
    legacy_high_name: bool = False,
) -> list[Band]:
    """Cycle the active RX band live, reconfiguring demodulators and HUD state."""
    nxt = next_rx_band_key(ui.band_cycle_key, custom_band=ui.custom_band)
    if nxt == "custom" and ui.custom_band is not None:
        new_bands = resolve_rx_bands(
            None,
            f0=ui.custom_band.f0,
            f1=ui.custom_band.f1,
            sample_rate=demod.sample_rate,
            bit_ms=demod.bit_ms,
            emit_warnings=False,
        )
    else:
        new_bands = resolve_rx_bands(
            nxt,
            sample_rate=demod.sample_rate,
            bit_ms=demod.bit_ms,
            emit_warnings=False,
        )
    new_modes = [b.to_frequency_mode(legacy_high_name=legacy_high_name) for b in new_bands]
    demod.reconfigure_modes(new_modes)
    ui.band_cycle_key = nxt
    ui.configured_band_label = format_rx_band_header(new_bands, nxt)
    ui.active_mode_name = ""
    if ui.status_tone == "locked":
        ui.status_tone = "idle"
        ui.status_text = f"BAND SWITCHED -> {ui.configured_band_label}"
    keep_keys = {m.name for m in new_modes}
    ui.waterfall = {k: v for k, v in ui.waterfall.items() if k in keep_keys}
    ui.score_trace = {k: v for k, v in ui.score_trace.items() if k in keep_keys}
    log_audit(ui, "BAND", f"Live cycle -> {ui.configured_band_label}")
    return new_bands


def update_level(
    ui: ReceiverUiState,
    pcm: np.ndarray,
    *,
    live: bool,
    now: float | None = None,
) -> None:
    """Update mic dBFS level meter and clipping / silence warnings from one chunk."""
    rms_db, peak_db = pcm_levels(pcm)
    ui.level_db = rms_db if rms_db > ui.level_db else (0.8 * ui.level_db + 0.2 * rms_db)
    ui.peak_db = max(peak_db, ui.peak_db - 0.6)  # fast attack, ~30 dB/s release
    if not live:
        return
    ts = time.monotonic() if now is None else now
    if peak_db >= -0.2:
        ui._clip_until = ts + 2.0
    if peak_db < -80.0:
        if ui._silent_since is None:
            ui._silent_since = ts
    else:
        ui._silent_since = None
    if ts < ui._clip_until:
        ui.level_warn = "CLIPPING - lower the speaker volume"
    elif ui._silent_since is not None and (ts - ui._silent_since) > 3.0:
        ui.level_warn = "NO AUDIO - mic muted or wrong input? (try --list-devices)"
    else:
        ui.level_warn = ""


def settle_verified_banner(ui: ReceiverUiState, *, now: float | None = None) -> None:
    """Return VERIFIED/WARN/ERROR banner to calm LISTENING after ~6s hold so the next frame stands out."""
    if ui.status_tone not in ("ok", "warn", "err") or ui.verified_until <= 0.0:
        return
    ts = time.monotonic() if now is None else now
    if ts > ui.verified_until:
        ui.status_tone = "idle"
        ui.status_text = "LISTENING FOR ACOUSTIC PREAMBLE..."
        ui.active_mode_name = ""
        ui.verified_until = 0.0


def record_metrics(ui: ReceiverUiState, metrics_list: list[BandMetrics]) -> None:
    """Append instantaneous FFT spectrum and FSK discriminator samples to rolling traces."""
    ui.frame_tick += 1
    for m in metrics_list:
        key = m.mode.name
        wf = ui.waterfall.setdefault(key, deque(maxlen=3))
        wf.appendleft(list(m.spectrum_bins))
        trace = ui.score_trace.setdefault(key, deque(maxlen=36))
        trace.append(m.score)
        ui.band_peak_snr[key] = max(ui.band_peak_snr.get(key, 0.0), m.snr)
        ui.peak_snr = max(ui.peak_snr, m.snr)


def log_audit(ui: ReceiverUiState, tag: str, detail: str) -> None:
    """Record a timestamped SIGINT audit event."""
    ts = datetime.now().strftime("%H:%M:%S")
    ui.audit_log.append((ts, tag, printable_text(detail)))


# ---------------------------------------------------------------------------
# Pure HUD Render Functions (data in -> list[str] out, exact width guaranteed)
# ---------------------------------------------------------------------------


def _status_tokens(ui: ReceiverUiState, *, use_color: bool) -> tuple[str, str, str, str, str]:
    """Return (pill, state_headline, fg, banner_bg, border_fg) for the projector status banner."""
    if ui.status_tone == "locked":
        pill = badge("SYNC LOCKED", FG_PHOSPHOR, BG_BADGE_LOCK, use_color=use_color)
        if ui.expected_len > 0:
            prog = f"BYTES {ui.received_count:02d}/{ui.expected_len:02d}"
        else:
            prog = "READING LEN HDR"
        proto = (
            "V3+AUTH"
            if ui.active_frame_version == 3
            else ("V2+MF" if ui.mf_active else ("V2+FEC" if ui.active_frame_version == 2 else "V1"))
        )
        headline = f"{ui.active_mode_label} {proto}  |  SNR {ui.active_snr:4.1f}x  |  {prog}"
        return pill, headline, FG_CYAN, BG_BANNER_LOCK, FG_CYAN

    if ui.status_tone == "warn":
        if ui.last_auth_status == "REPLAY":
            pill = badge("REPLAY BLOCKED", FG_CRIMSON, BG_BADGE_ERR, use_color=use_color)
            headline = (
                f"{ui.active_mode_label}  |  REPLAY #{ui.last_auth_counter} BLOCKED  |  CRC-16 PASS"
            )
            return pill, headline, FG_CRIMSON, BG_BANNER_ERR, FG_CRIMSON
        pill = badge("UNVERIFIED", FG_AMBER, BG_BADGE_WARN, use_color=use_color)
        headline = f"{ui.active_mode_label}  |  UNVERIFIED #{ui.last_auth_counter}  |  NO/WRONG PSK"
        return pill, headline, FG_AMBER, BG_BANNER_IDLE, FG_AMBER

    if ui.status_tone == "ok":
        pill = badge("VERIFIED", FG_MATRIX, BG_BADGE_OK, use_color=use_color)
        if ui.last_frame_version == 3 and ui.last_auth_status == "AUTHENTIC":
            fec_note = f"fix:{ui.last_fec_corrected}" if ui.last_fec_corrected else "FEC CLEAN"
            headline = (
                f"{ui.active_mode_label}  |  AUTHENTIC #{ui.last_auth_counter}  |  {fec_note}"
            )
        elif ui.mf_active and ui.mf_chunk_total > 1:
            headline = (
                f"{ui.active_mode_label}  |  CHUNK {ui.mf_chunks_seen}/{ui.mf_chunk_total} OK  |  CRC-16 PASS"
            )
        elif ui.last_frame_version == 2 and ui.last_fec_corrected > 0:
            suffix = (
                f"FEC REPAIRED {ui.last_fec_corrected} "
                f"BYTE{'S' if ui.last_fec_corrected != 1 else ''}"
            )
            headline = f"{ui.active_mode_label}  |  CRC-16 PASS  |  {suffix}"
        elif ui.last_frame_version == 2:
            headline = f"{ui.active_mode_label}  |  CRC-16 PASS  |  FEC CLEAN"
        else:
            headline = f"{ui.active_mode_label}  |  CRC-8 PASS  |  PAYLOAD INTACT"
        return pill, headline, FG_MATRIX, BG_BANNER_OK, FG_MATRIX

    if ui.status_tone == "err":
        pill = badge("ERROR", FG_CRIMSON, BG_BADGE_ERR, use_color=use_color)
        if ui.last_err_note and "message crc" in ui.last_err_note.lower():
            headline = f"{ui.active_mode_label}  |  {ui.last_err_note.upper()}"
        elif ui.last_err_note:
            headline = f"{ui.active_mode_label}  |  FEC COULD NOT REPAIR FRAME"
        else:
            headline = f"{ui.active_mode_label}  |  CRC-{ui.last_crc_bits} CHECKSUM MISMATCH"
        return pill, headline, FG_CRIMSON, BG_BANNER_ERR, FG_CRIMSON

    spin = SCAN_FRAMES[ui.frame_tick % len(SCAN_FRAMES)]
    pill = badge(f"{spin} LISTENING", FG_AMBER, BG_BADGE_IDLE, use_color=use_color)
    headline = f"ARMED // SCANNING PREAMBLE {SYNC_BANNER}"
    return pill, headline, FG_MID, BG_BANNER_IDLE, FG_SLATE


def render_status_banner_lines(
    ui: ReceiverUiState,
    width: int,
    *,
    border_fg: str,
    use_color: bool,
) -> list[str]:
    """Render the high-visibility 3-state projector status banner."""
    pill, headline, fg, banner_bg, _ = _status_tokens(ui, use_color=use_color)
    inner_w = max(0, width - 4)
    counters = (
        f"{paint(f'OK:{ui.frames_ok}', BOLD, FG_MATRIX, use_color=use_color)} "
        f"{paint(f'ERR:{ui.frames_err}', BOLD, FG_CRIMSON if ui.frames_err else FG_SLATE, use_color=use_color)}"
    )
    head_txt = paint(headline, BOLD, fg, use_color=use_color)
    left = f"{pill}  {head_txt}"
    gap = max(1, inner_w - display_width(left) - display_width(counters))
    row = f"{left}{' ' * gap}{counters}"
    if display_width(row) > inner_w:
        row = f"{pill}  {paint(headline, BOLD, fg, use_color=use_color)}"
    return [box_row(row, width, border_fg=border_fg, bg=banner_bg, use_color=use_color)]


def render_mic_level_lines(
    ui: ReceiverUiState,
    width: int,
    compact: bool,
    *,
    border_fg: str,
    use_color: bool,
) -> list[str]:
    """Render mic warning line (if active) above the green/amber/red zoned dBFS meter row."""
    lines: list[str] = []
    if ui.level_warn:
        warn_pill = badge("ALERT", FG_PHOSPHOR, BG_BADGE_ERR, use_color=use_color)
        warn_fg = FG_CRIMSON if ui.level_warn.startswith("CLIPPING") else FG_AMBER
        lines.append(
            box_row(
                f"{warn_pill} {paint(ui.level_warn, BOLD, warn_fg, use_color=use_color)}",
                width,
                border_fg=border_fg,
                bg=BG_VOID,
                use_color=use_color,
            )
        )

    norm = (ui.level_db + 60.0) / 60.0
    meter_w = 12 if compact else 22
    meter = zoned_meter(norm, meter_w, use_color=use_color)
    db_fg = FG_CRIMSON if ui.peak_db >= -0.2 else (FG_AMBER if ui.peak_db < -80.0 else FG_MID)
    lvl_line = (
        f"{paint('MIC LEVEL:', FG_SLATE, use_color=use_color)} "
        f"[{meter}] "
        f"{paint(f'{ui.level_db:5.0f} dBFS', BOLD, db_fg, use_color=use_color)}  "
        f"{paint(f'PK {ui.peak_db:4.0f} dBFS', FG_SLATE, use_color=use_color)}"
    )
    if not compact and not ui.level_warn:
        lvl_line += f"  {paint('|', FG_SLATE, use_color=use_color)} {paint('SIGNAL OK', FG_MATRIX if ui.peak_db >= -80.0 else FG_SLATE, use_color=use_color)}"
    lines.append(box_row(lvl_line, width, border_fg=border_fg, bg=BG_VOID, use_color=use_color))
    return lines


def render_band_lines(
    m: BandMetrics,
    ui: ReceiverUiState,
    width: int,
    wf_rows: int,
    *,
    border_fg: str,
    use_color: bool,
) -> list[str]:
    """Render live spectrum, f0/f1 meters, discriminator scope, and optional waterfall for one band."""
    inner_w = max(0, width - 4)
    compact = width < 68
    is_locked_state = ui.status_tone == "locked" and bool(ui.active_mode_name)
    is_active = is_locked_state and ui.active_mode_name == m.mode.name
    is_dimmed = is_locked_state and not is_active
    is_hot = (not is_dimmed) and m.snr >= 2.2

    raw_tag = (
        "HIGH"
        if m.mode.name == "high"
        else ("ULTRA" if m.mode.name == "ultrasonic" else m.mode.name.upper())
    )
    tag = raw_tag[:4] if compact else raw_tag[:7]
    e_sum = m.e0 + m.e1 + 1e-9
    p0 = m.e0 / e_sum
    p1 = m.e1 / e_sum
    sig_level = min(1.0, max(0.0, snr_to_db(max(1.0, m.snr)) / 30.0))
    snr_db = snr_to_db(m.snr)

    if is_active:
        band_pill = badge("LOCK", FG_PHOSPHOR, BG_BADGE_LOCK, use_color=use_color)
    elif is_dimmed:
        band_pill = badge("DIM ", FG_DIM_BAND, BG_BADGE_IDLE, use_color=use_color)
    elif is_hot:
        band_pill = badge("SIG!", FG_AMBER, BG_BADGE_WARN, use_color=use_color)
    else:
        band_pill = badge("SCAN", FG_SLATE, BG_BADGE_IDLE, use_color=use_color)

    sym_char = "1" if (m.snr >= 2.0 and m.score >= 0.0) else ("0" if m.snr >= 2.0 else "-")
    if is_dimmed:
        sym_style = FG_DIM_BAND
    else:
        sym_style = FG_CYAN if sym_char == "1" else (FG_MATRIX if sym_char == "0" else FG_SLATE)

    tag_fg = FG_DIM_BAND if is_dimmed else (FG_CYAN if is_active else (FG_MATRIX if is_hot else FG_MID))
    tag_str = paint(f"[{tag:<4}]" if compact else f"[{tag:<7}]", BOLD if not is_dimmed else "", tag_fg, use_color=use_color)
    freq_fg = FG_DIM_BAND if is_dimmed else (FG_PHOSPHOR if (is_active or is_hot) else FG_MID)
    freq_str = paint(
        f"{m.mode.f0 / 1000:4.1f}/{m.mode.f1 / 1000:4.1f}k" if compact else f"{m.mode.f0:5.0f}/{m.mode.f1:5.0f}Hz",
        freq_fg,
        use_color=use_color,
    )
    snr_text = (
        f"SNR{m.snr:4.1f}x"
        if compact
        else (f"SNR {m.snr:4.1f}x" if inner_w < 84 else f"SNR {m.snr:5.1f}x ({snr_db:+5.1f}dB)")
    )
    snr_fg = FG_DIM_BAND if is_dimmed else (FG_AMBER if m.snr >= 8.0 else (FG_MATRIX if is_hot else FG_SLATE))
    snr_styled = paint(snr_text, BOLD if is_hot else "", snr_fg, use_color=use_color)

    prefix_r1 = f"{tag_str} {freq_str} "
    spec_lbl = paint("SP" if compact else "SPEC", FG_DIM_BAND if is_dimmed else FG_SLATE, use_color=use_color)
    suffix_r1 = (
        f" {snr_styled} "
        f"{paint('B:' if compact else 'BIT:', FG_DIM_BAND if is_dimmed else FG_SLATE, use_color=use_color)}"
        f"{paint(sym_char, BOLD if not is_dimmed else '', sym_style, use_color=use_color)} "
        f"{band_pill}"
    )
    spec_w = max(8, min(36, inner_w - display_width(prefix_r1) - display_width(spec_lbl) - 2 - display_width(suffix_r1)))
    vis_low, vis_high = spectrum_visual_bounds(m.mode.f0, m.mode.f1, ui.sample_rate)
    marker_cols = tone_marker_columns(m.mode.f0, m.mode.f1, vis_low=vis_low, vis_high=vis_high, width=spec_w)
    spec_graph = format_color_spectrum(
        m.spectrum_bins, spec_w, use_color=use_color, dimmed=is_dimmed, marker_cols=marker_cols
    )
    row1 = f"{prefix_r1}{spec_lbl}[{spec_graph}]{suffix_r1}"

    meter_w = 6 if compact else (8 if inner_w < 84 else 11)
    m0_fg = FG_DIM_BAND if is_dimmed else (FG_MATRIX if (is_active or is_hot) else FG_SLATE)
    m1_fg = FG_DIM_BAND if is_dimmed else (FG_CYAN if (is_active or is_hot) else FG_SLATE)
    m0 = paint(format_meter(p0 * sig_level, meter_w), m0_fg, use_color=use_color)
    m1 = paint(format_meter(p1 * sig_level, meter_w), m1_fg, use_color=use_color)
    peak_val = ui.band_peak_snr.get(m.mode.name, m.snr)
    pk_fg = FG_DIM_BAND if is_dimmed else (FG_MID if peak_val >= 2.2 else FG_SLATE)
    peak_str = paint(f"PK:{peak_val:4.1f}x", pk_fg, use_color=use_color)

    indent = " " * (7 if compact else 10)
    prefix_r2 = (
        f"{indent}"
        f"{paint('f0', FG_DIM_BAND if is_dimmed else FG_MATRIX, use_color=use_color)}[{m0}] "
        f"{paint('f1', FG_DIM_BAND if is_dimmed else FG_CYAN, use_color=use_color)}[{m1}] "
    )
    scope_lbl = paint("SC" if compact else "SCOPE", FG_DIM_BAND if is_dimmed else FG_SLATE, use_color=use_color)
    suffix_r2 = f" {peak_str}"
    scope_w = max(6, min(36, inner_w - display_width(prefix_r2) - display_width(scope_lbl) - 2 - display_width(suffix_r2)))
    trace = format_scope_trace(
        ui.score_trace.get(m.mode.name, ()),
        scope_w,
        use_color=use_color,
        dimmed=is_dimmed,
    )
    row2 = f"{prefix_r2}{scope_lbl}[{trace}]{suffix_r2}"

    row_bg = BG_VOID
    out = [
        box_row(row1, width, border_fg=border_fg, bg=row_bg, use_color=use_color),
        box_row(row2, width, border_fg=border_fg, bg=row_bg, use_color=use_color),
    ]

    if wf_rows > 0:
        wf_hist = list(ui.waterfall.get(m.mode.name, ()))
        wf_prefix_len = display_width(prefix_r1) + display_width(spec_lbl)
        for idx in range(wf_rows):
            bins = wf_hist[idx] if idx < len(wf_hist) else []
            wf_bar = format_waterfall_row(
                bins, spec_w, use_color=use_color, dimmed=is_dimmed, marker_cols=marker_cols
            )
            lbl_txt = f"{indent}WF-{idx + 1}"
            pad_to_spec = max(1, wf_prefix_len - len(lbl_txt))
            lbl = paint(lbl_txt, FG_DIM_BAND if is_dimmed else FG_SLATE, use_color=use_color) + (" " * pad_to_spec)
            axis = (
                f"{paint(f'f0:{m.mode.f0 / 1000:.1f}k', FG_DIM_BAND if is_dimmed else FG_MATRIX, use_color=use_color)} "
                f"{paint('◄──►', FG_DIM_BAND if is_dimmed else FG_SLATE, use_color=use_color)} "
                f"{paint(f'f1:{m.mode.f1 / 1000:.1f}k', FG_DIM_BAND if is_dimmed else FG_CYAN, use_color=use_color)}"
                if idx == 0 and not compact
                else paint(f"t-{(idx + 1) * 50}ms", FG_DIM_BAND if is_dimmed else FG_SLATE, use_color=use_color)
            )
            out.append(box_row(f"{lbl}[{wf_bar}] {axis}", width, border_fg=border_fg, bg=row_bg, use_color=use_color))

    return out


def _integrity_line(ui: ReceiverUiState, *, use_color: bool) -> str:
    """Render single integrity badge + hex check + auth/FEC badges."""
    lbl = paint("INTEGRITY:", FG_SLATE, use_color=use_color)
    if ui.status_tone in ("ok", "warn"):
        crc_name = f"CRC-{ui.last_crc_bits} PASS"
        crc_pill = badge(crc_name, FG_MATRIX, BG_BADGE_OK, use_color=use_color)
        actual_hex = (
            f"0x{ui.last_crc_actual:04X}"
            if ui.last_crc_bits == 16
            else f"0x{ui.last_crc_actual:02X}"
        ) if ui.last_crc_actual is not None else "--"
        expected_hex = (
            f"0x{ui.last_crc_expected:04X}"
            if ui.last_crc_bits == 16
            else f"0x{ui.last_crc_expected:02X}"
        ) if ui.last_crc_expected is not None else "--"
        hex_note = paint(
            f"{actual_hex}" if ui.last_crc_bits == 16 else f"{actual_hex} == {expected_hex}",
            FG_PHOSPHOR,
            use_color=use_color,
        )
        fec_pill = ""
        if ui.last_frame_version in (2, 3):
            if ui.last_fec_corrected > 0:
                fec_pill = badge(
                    f"FEC REPAIRED {ui.last_fec_corrected} BYTE{'S' if ui.last_fec_corrected != 1 else ''}",
                    FG_AMBER,
                    BG_BADGE_WARN,
                    use_color=use_color,
                )
            else:
                fec_pill = badge("FEC CLEAN", FG_MID, BG_BADGE_IDLE, use_color=use_color)
        if ui.last_frame_version == 3:
            auth = ui.last_auth_status or "UNVERIFIED"
            if auth == "AUTHENTIC":
                auth_pill = badge(f"AUTHENTIC #{ui.last_auth_counter}", FG_MATRIX, BG_BADGE_OK, use_color=use_color)
            elif auth == "REPLAY":
                auth_pill = badge(f"REPLAY #{ui.last_auth_counter}", FG_CRIMSON, BG_BADGE_ERR, use_color=use_color)
            else:
                auth_pill = badge(f"UNVERIFIED #{ui.last_auth_counter}", FG_AMBER, BG_BADGE_WARN, use_color=use_color)
            return f"{lbl} {crc_pill} {hex_note} {auth_pill} {fec_pill}"
        if ui.last_frame_version == 2:
            return f"{lbl} {crc_pill} {hex_note} {fec_pill}"
        return f"{lbl} {crc_pill} {hex_note}"

    if ui.status_tone == "err":
        crc_name = f"CRC-{ui.last_crc_bits} FAIL"
        crc_pill = badge(crc_name, FG_CRIMSON, BG_BADGE_ERR, use_color=use_color)
        actual_hex = (
            f"0x{ui.last_crc_actual:04X}"
            if ui.last_crc_bits == 16
            else f"0x{ui.last_crc_actual:02X}"
        ) if ui.last_crc_actual is not None else "--"
        expected_hex = (
            f"0x{ui.last_crc_expected:04X}"
            if ui.last_crc_bits == 16
            else f"0x{ui.last_crc_expected:02X}"
        ) if ui.last_crc_expected is not None else "--"
        detail = f"got {actual_hex} != {expected_hex}"
        if ui.last_err_note:
            fail_pill = badge("FEC UNRECOVERABLE", FG_CRIMSON, BG_BADGE_ERR, use_color=use_color)
            return f"{lbl} {crc_pill} {paint(detail, FG_CRIMSON, use_color=use_color)} {fail_pill}"
        return f"{lbl} {crc_pill} {paint(detail, FG_CRIMSON, use_color=use_color)}"

    if ui.status_tone == "locked":
        pill = badge("STREAMING", FG_CYAN, BG_BADGE_LOCK, use_color=use_color)
        proto_note = "RS(3,1) + payload + CRC-16 + parity" if ui.active_frame_version == 2 else "LEN + payload + CRC-8"
        return f"{lbl} {pill} {paint(proto_note, FG_CYAN, use_color=use_color)}"

    pill = badge("STANDBY", FG_SLATE, BG_BADGE_IDLE, use_color=use_color)
    return f"{lbl} {pill} {paint(ui.last_crc_note, FG_SLATE, use_color=use_color)}"


def render_payload_lines(
    ui: ReceiverUiState,
    width: int,
    max_payload_lines: int,
    *,
    border_fg: str,
    use_color: bool,
    now: float | None = None,
) -> list[str]:
    """Render live byte progress, full-width verified payload banner, and single integrity row."""
    inner_w = max(0, width - 4)
    compact = width < 68
    meter_w = 10 if compact else 16

    if ui.expected_len > 0:
        ratio = min(1.0, ui.received_count / ui.expected_len)
        prog = f"{ui.received_count:2d}/{ui.expected_len:<2d} [{format_meter(ratio, meter_w)}]"
    else:
        prog = f" 0/ ? [{format_meter(0.0, meter_w)}]"

    safe_last_char = printable_text(ui.last_char)
    if compact:
        meta_row = (
            f"{paint('BAND:', FG_SLATE, use_color=use_color)}{paint(ui.active_mode_label, BOLD, FG_CYAN, use_color=use_color)} "
            f"{paint(prog, FG_MATRIX, use_color=use_color)} "
            f"{paint(ui.last_byte_hex, FG_AMBER, use_color=use_color)} "
            f"{paint(repr(safe_last_char), FG_PHOSPHOR, use_color=use_color)}"
        )
    else:
        meta_row = (
            f"{paint('BAND:', FG_SLATE, use_color=use_color)} {paint(ui.active_mode_label, BOLD, FG_CYAN, use_color=use_color)}  "
            f"{paint('BYTES:', FG_SLATE, use_color=use_color)} {paint(prog, FG_MATRIX, use_color=use_color)}  "
            f"{paint('REG:', FG_SLATE, use_color=use_color)} {paint('[' + ui.last_bits + ']', FG_CYAN, use_color=use_color)} "
            f"{paint(ui.last_byte_hex, FG_AMBER, use_color=use_color)} "
            f"{paint('▸ ' + repr(safe_last_char), FG_PHOSPHOR, use_color=use_color)}"
        )

    cur_ts = time.monotonic() if now is None else now
    holding_verified = ui.status_tone in ("ok", "warn", "err") and (ui.verified_until == 0.0 or cur_ts <= ui.verified_until)
    cur_text = printable_text("".join(ui.received_chars))
    if ui.mf_active and ui.mf_chunk_total > 1:
        chunk_tag = f"  {paint(f'[CHUNK {ui.mf_chunks_seen}/{ui.mf_chunk_total}]', BOLD, FG_AMBER, use_color=use_color)}"
        meta_row = f"{meta_row}{chunk_tag}"

    if ui.status_tone == "locked":
        hero_raw = f"▸ {cur_text}_"
        hero_fg = FG_PHOSPHOR
        hero_bg = BG_BANNER_LOCK
    elif holding_verified and cur_text:
        hero_raw = f"▸ {cur_text}"
        if ui.status_tone == "ok":
            hero_fg, hero_bg = FG_PHOSPHOR, BG_BANNER_OK
        elif ui.status_tone == "warn" and ui.last_auth_status != "REPLAY":
            hero_fg, hero_bg = FG_AMBER, BG_BANNER_IDLE
        else:
            hero_fg, hero_bg = FG_CRIMSON, BG_BANNER_ERR
    elif cur_text:
        hero_raw = f"▸ {cur_text}"
        hero_fg = FG_MATRIX
        hero_bg = BG_VOID
    else:
        hero_raw = f"▸ (awaiting acoustic preamble {SYNC_BANNER} ...)"
        hero_fg = FG_SLATE
        hero_bg = BG_VOID

    wrapped = wrap_text(hero_raw, max(16, inner_w))
    lines = [box_row(meta_row, width, border_fg=border_fg, bg=BG_VOID, use_color=use_color, ellipsis="…")]
    for p_line in wrapped[:max(1, max_payload_lines)]:
        lines.append(
            box_row(
                paint(p_line, BOLD if (cur_text or ui.status_tone == "locked") else "", hero_fg, use_color=use_color),
                width,
                border_fg=border_fg,
                bg=hero_bg,
                use_color=use_color,
            )
        )
    lines.append(
        box_row(
            _integrity_line(ui, use_color=use_color),
            width,
            border_fg=border_fg,
            bg=BG_VOID,
            use_color=use_color,
        )
    )
    return lines


def render_dissector_lines(
    ui: ReceiverUiState,
    max_rows: int,
    *,
    use_color: bool,
    max_width: int = 64,
) -> list[str]:
    """Build Packet Dissector lines with v1/v2 FEC section labels and xxd hex/ASCII rows."""
    if ui.status_tone == "locked" or ui.received_raw_bytes:
        raw_data = ui.received_raw_bytes
        exp_len = ui.expected_len
        ver = ui.active_frame_version
    elif ui.last_frame_raw:
        raw_data = list(ui.last_frame_raw)
        exp_len = ui.last_frame_len
        ver = ui.last_frame_version
    else:
        raw_data = []
        exp_len = 0
        ver = 1

    len_hex = f"{exp_len:02X}" if exp_len > 0 else "--"
    if ver in (2, 3):
        par_len = fec_parity_len(exp_len) if exp_len > 0 else 6
        if ui.status_tone in ("ok", "warn", "err") and ui.last_crc_actual is not None:
            crc_hex = f"{ui.last_crc_actual:04X}"
            crc_fg = FG_MATRIX if ui.status_tone == "ok" else (FG_AMBER if ui.status_tone == "warn" else FG_CRIMSON)
        else:
            crc_hex = "----"
            crc_fg = FG_SLATE
        if ver == 3:
            sfd_lbl = "SFD3[4C]" if max_width >= 58 else "4C"
            ctr_lbl = f"CTR[{ui.last_auth_counter}]" if ui.last_auth_counter else "CTR"
            hdr_line = (
                f"{paint('V3:', FG_SLATE, use_color=use_color)} "
                f"{paint('PRE', FG_MID, use_color=use_color)}|"
                f"{paint(sfd_lbl, FG_CYAN, use_color=use_color)}|"
                f"{paint(ctr_lbl, FG_AMBER, use_color=use_color)}|"
                f"{paint(f'PAY[{exp_len}B]', FG_MATRIX, use_color=use_color)}|"
                f"{paint('MAC[8B]', FG_AMBER, use_color=use_color)}|"
                f"{paint(f'CRC16[{crc_hex}]', BOLD, crc_fg, use_color=use_color)}"
            )
        elif max_width >= 58:
            hdr_line = (
                f"{paint('V2:', FG_SLATE, use_color=use_color)} "
                f"{paint('PRE', FG_MID, use_color=use_color)}|"
                f"{paint('SFD2[2A]', FG_CYAN, use_color=use_color)}|"
                f"{paint(f'HDR[{1 + FEC_HEADER_PARITY}B:{len_hex}]', FG_AMBER if exp_len else FG_SLATE, use_color=use_color)}|"
                f"{paint(f'PAY[{exp_len}B]', FG_MATRIX, use_color=use_color)}|"
                f"{paint(f'PAR[{par_len}B]', FG_AMBER, use_color=use_color)}|"
                f"{paint(f'CRC16[{crc_hex}]', BOLD, crc_fg, use_color=use_color)}"
            )
        else:
            hdr_line = (
                f"{paint('V2:', FG_SLATE, use_color=use_color)} "
                f"{paint('PRE', FG_MID, use_color=use_color)}|"
                f"{paint('2A', FG_CYAN, use_color=use_color)}|"
                f"{paint(f'HDR[{len_hex}]', FG_AMBER if exp_len else FG_SLATE, use_color=use_color)}|"
                f"{paint(f'PAY[{exp_len}B]', FG_MATRIX, use_color=use_color)}|"
                f"{paint(f'PAR[{par_len}B]', FG_AMBER, use_color=use_color)}|"
                f"{paint(f'CRC16[{crc_hex}]', BOLD, crc_fg, use_color=use_color)}"
            )
    else:
        if ui.status_tone in ("ok", "err") and ui.last_crc_actual is not None:
            crc_hex = f"{ui.last_crc_actual:02X}"
            crc_fg = FG_MATRIX if ui.status_tone == "ok" else FG_CRIMSON
        else:
            crc_hex = "--"
            crc_fg = FG_SLATE
        hdr_line = (
            f"{paint('V1:', FG_SLATE, use_color=use_color)} "
            f"{paint('PRE[AA AA]', FG_MID, use_color=use_color)}|"
            f"{paint('SFD[D5]', FG_CYAN, use_color=use_color)}|"
            f"{paint(f'LEN[{len_hex}]', FG_AMBER if exp_len else FG_SLATE, use_color=use_color)}|"
            f"{paint(f'PAY[{exp_len}B]', FG_MATRIX, use_color=use_color)}|"
            f"{paint(f'CRC8[{crc_hex}]', BOLD, crc_fg, use_color=use_color)}"
        )

    out = [hdr_line]
    body_slots = max(1, max_rows - 1)
    hex_rows = format_hex_ascii_lines(
        raw_data,
        bytes_per_row=8,
        max_rows=body_slots,
        expected_len=exp_len,
    )
    if not hex_rows:
        out.append(paint("0000: .. .. .. .. .. .. .. ..  |........|", FG_SLATE, use_color=use_color))
    else:
        for offset, hex_cells, ascii_cells in hex_rows:
            out.append(
                f"{paint(offset + ':', FG_SLATE, use_color=use_color)} "
                f"{paint(hex_cells, FG_CYAN, use_color=use_color)}  "
                f"{paint('|', FG_SLATE, use_color=use_color)}"
                f"{paint(ascii_cells, FG_PHOSPHOR, use_color=use_color)}"
                f"{paint('|', FG_SLATE, use_color=use_color)}"
            )
    while len(out) < max_rows:
        out.append("")
    return out[:max_rows]


def render_audit_lines(ui: ReceiverUiState, max_rows: int, *, use_color: bool) -> list[str]:
    """Build right-pane SIGINT event stream rows."""
    tag_colors = {
        "SYS": FG_CYAN,
        "LOCK": FG_AMBER,
        "RX": FG_MID,
        "OK": FG_MATRIX,
        "FEC": FG_AMBER,
        "ERR": FG_CRIMSON,
        "DROP": FG_CRIMSON,
    }
    entries = list(ui.audit_log)[-max_rows:]
    out: list[str] = []
    for ts, tag, detail in entries:
        t_fg = tag_colors.get(tag, FG_MID)
        out.append(
            f"{paint(ts, FG_SLATE, use_color=use_color)} "
            f"{paint(f'[{tag:<4}]', BOLD, t_fg, use_color=use_color)} "
            f"{paint(detail, FG_PHOSPHOR if tag in ('OK', 'LOCK', 'FEC') else FG_MID, use_color=use_color)}"
        )
    if not out:
        out.append(paint("Awaiting acoustic sensor telemetry...", FG_SLATE, use_color=use_color))
    while len(out) < max_rows:
        out.append("")
    return out[:max_rows]


def render_history_lines(
    ui: ReceiverUiState,
    width: int,
    max_rows: int,
    *,
    border_fg: str,
    use_color: bool,
) -> list[str]:
    """Render up to 6 verified frame log entries with OK / OK+FEC / ERR tags."""
    hist_items = list(ui.history_rows)[:max_rows]
    if not hist_items:
        return [
            box_row(
                paint("(No intercepted frames yet — awaiting acoustic payload)", FG_SLATE, use_color=use_color),
                width,
                border_fg=border_fg,
                bg=BG_VOID,
                use_color=use_color,
            )
        ]

    compact = width < 68
    out: list[str] = []
    for ts, status, mode_name, snr, byte_len, crc_txt, text in hist_items:
        if status in ("OK+FEC", "UNVER") or status.startswith("MF "):
            tag_fg = FG_AMBER
        elif status in ("OK", "AUTH", "MSG"):
            tag_fg = FG_MATRIX
        else:
            tag_fg = FG_CRIMSON
        safe_txt = printable_text(text)
        txt_fg = FG_CRIMSON if status in ("ERR", "REPLAY") else FG_PHOSPHOR
        if compact:
            row = (
                f"{paint(ts[3:], FG_SLATE, use_color=use_color)} "
                f"{paint(f'[{status:<6}]', BOLD, tag_fg, use_color=use_color)} "
                f"{paint(f'{mode_name[:4]:<4}', FG_CYAN, use_color=use_color)} "
                f"{paint(safe_txt, BOLD, txt_fg, use_color=use_color)}"
            )
        else:
            row = (
                f"{paint(ts, FG_SLATE, use_color=use_color)} "
                f"{paint(f'[{status:<6}]', BOLD, tag_fg, use_color=use_color)} "
                f"{paint(f'{mode_name:<7}', FG_CYAN, use_color=use_color)} "
                f"{paint(f'SNR:{snr:4.1f}x', FG_MID, use_color=use_color)} "
                f"{paint(f'{byte_len:3d}B', FG_SLATE, use_color=use_color)} "
                f"{paint(f'{crc_txt:<6}', FG_MID, use_color=use_color)} "
                f"{paint('▸ ' + safe_txt, BOLD, txt_fg, use_color=use_color)}"
            )
        out.append(
            box_row(
                row,
                width,
                border_fg=border_fg,
                bg=BG_VOID,
                use_color=use_color,
                ellipsis="…",
            )
        )
    return out


class HudRenderer:
    """Flicker-free cyber-SIGINT obsidian/phosphor projector terminal HUD."""

    def __init__(self, backend_label: str, sample_rate: int, bit_ms: int, use_color: bool) -> None:
        self.backend_label = printable_text(backend_label)
        self.sample_rate = sample_rate
        self.bit_ms = bit_ms
        self.use_color = use_color
        self._entered = False

    def __enter__(self) -> HudRenderer:
        if sys.stdout.isatty():
            sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J\x1b[H")
            sys.stdout.flush()
            self._entered = True
        return self

    def __exit__(self, *_: object) -> None:
        if self._entered:
            sys.stdout.write(f"{RESET}\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()
            self._entered = False

    def render_lines(
        self,
        ui: ReceiverUiState,
        metrics_list: list[BandMetrics],
        *,
        cols: int,
        rows: int,
        now: float | None = None,
    ) -> list[str]:
        """Pure layout composer returning exact-width HUD lines sized to (cols, rows)."""
        use_color = self.use_color
        width = max(52, min(136, cols))
        inner_w = width - 4
        compact = width < 68
        split_mode = inner_w >= 90
        num_bands = len(metrics_list)

        _, _, _, _, frame_border_fg = _status_tokens(ui, use_color=use_color)
        warn_rows = 1 if ui.level_warn else 0

        # Base vertical cost (borders + header + status + mic + bands + payload + integrity + log rule + footer):
        ui.sample_rate = self.sample_rate
        base_lines = 14 + warn_rows + (2 * num_bands)
        avail_extra = max(0, rows - base_lines)

        # Auto-collapse Packet Dissector on terminals under 30 rows to preserve log & legibility.
        split_body_rows = 0
        if rows >= 30 and split_mode and avail_extra >= 7:
            split_body_rows = 4 if rows >= 36 and avail_extra >= 12 else 3
            avail_extra -= split_body_rows + 1

        wf_rows = 0
        if num_bands > 0 and rows >= 34:
            if avail_extra >= (num_bands * 2) + 5:
                wf_rows = 2
                avail_extra -= num_bands * 2
            elif avail_extra >= num_bands + 5:
                wf_rows = 1
                avail_extra -= num_bands

        extra_payload_lines = 0
        if avail_extra >= 4:
            extra_payload_lines = min(2, avail_extra // 4)
            avail_extra -= extra_payload_lines

        stacked_dissector_rows = 0
        if rows >= 30 and (not split_mode) and avail_extra >= 5:
            stacked_dissector_rows = 3
            avail_extra -= stacked_dissector_rows + 1

        max_history_rows = max(1, min(6, avail_extra))

        uptime_str = format_uptime(time.monotonic() - ui.started_at)
        clock_str = datetime.now().strftime("%H:%M:%S")
        baud = 1000.0 / self.bit_ms

        band_hdr = ui.configured_band_label
        if compact or inner_w < 72:
            title_left = paint(f"◈ RX [{band_hdr}]", BOLD, FG_MATRIX, use_color=use_color)
            title_right = paint(f"UP {uptime_str}  {clock_str}", FG_MID, use_color=use_color)
            info_row = (
                f"{paint('SRC:', FG_SLATE, use_color=use_color)}{paint(self.backend_label, FG_CYAN, use_color=use_color)} "
                f"{paint(f'@{self.sample_rate // 1000}kHz', FG_MID, use_color=use_color)} "
                f"{paint('|', FG_SLATE, use_color=use_color)} {paint(f'{baud:.1f}bps', FG_MID, use_color=use_color)} "
                f"{paint('|', FG_SLATE, use_color=use_color)} {paint(f'RX:{ui.total_bytes_rx}B', FG_MATRIX, use_color=use_color)}"
            )
        elif inner_w < 86:
            title_left = paint(
                f"◈ AIRGAP-RX [{band_hdr}]",
                BOLD,
                FG_MATRIX,
                use_color=use_color,
            )
            title_right = (
                f"{paint('UP ' + uptime_str, FG_SLATE, use_color=use_color)}  "
                f"{paint(clock_str, FG_MID, use_color=use_color)}  "
                f"{paint(f'PK:{ui.peak_snr:4.1f}x', FG_AMBER if ui.peak_snr >= 6.0 else FG_SLATE, use_color=use_color)}"
            )
            proto_str = "v1+v2+v3 [PSK]" if ui.auth_enabled else "v1+v2(RS+CRC16)+v3"
            info_row = (
                f"{paint('SENSOR:', FG_SLATE, use_color=use_color)} {paint(self.backend_label, BOLD, FG_CYAN, use_color=use_color)} "
                f"{paint(f'@ {self.sample_rate} Hz', FG_MID, use_color=use_color)} "
                f"{paint('|', FG_SLATE, use_color=use_color)} {paint(f'{baud:.1f} bps ({self.bit_ms}ms)', FG_MID, use_color=use_color)} "
                f"{paint('|', FG_SLATE, use_color=use_color)} {paint(proto_str, FG_AMBER if ui.auth_enabled else FG_MID, use_color=use_color)}"
            )
        else:
            title_left = paint(
                f"◈ AIRGAP-SIGINT // BAND: {band_hdr}",
                BOLD,
                FG_MATRIX,
                use_color=use_color,
            )
            title_right = (
                f"{paint('UP ' + uptime_str, FG_SLATE, use_color=use_color)}  "
                f"{paint(clock_str, FG_MID, use_color=use_color)}  "
                f"{paint(f'PK:{ui.peak_snr:4.1f}x', FG_AMBER if ui.peak_snr >= 6.0 else FG_SLATE, use_color=use_color)}"
            )
            proto_str = "v1 + v2(RS) + v3(HMAC:PSK)" if ui.auth_enabled else "v1(CRC8) + v2(RS+CRC16) + v3"
            info_row = (
                f"{paint('SENSOR:', FG_SLATE, use_color=use_color)} {paint(self.backend_label, BOLD, FG_CYAN, use_color=use_color)} "
                f"{paint(f'@ {self.sample_rate} Hz', FG_MID, use_color=use_color)}  "
                f"{paint('|', FG_SLATE, use_color=use_color)}  {paint('RATE:', FG_SLATE, use_color=use_color)} {paint(f'{baud:.1f} bps ({self.bit_ms}ms)', FG_MID, use_color=use_color)}  "
                f"{paint('|', FG_SLATE, use_color=use_color)}  {paint('PROTO:', FG_SLATE, use_color=use_color)} {paint(proto_str, FG_AMBER if ui.auth_enabled else FG_MID, use_color=use_color)}"
            )

        gap_w = max(1, inner_w - display_width(title_left) - display_width(title_right))
        title_row = f"{title_left}{' ' * gap_w}{title_right}"

        lines: list[str] = [
            box_top(width, border_fg=frame_border_fg, use_color=self.use_color),
            box_row(title_row, width, border_fg=frame_border_fg, use_color=self.use_color),
            box_row(info_row, width, border_fg=frame_border_fg, use_color=self.use_color),
            box_rule("", width, border_fg=frame_border_fg, use_color=self.use_color),
            *render_status_banner_lines(ui, width, border_fg=frame_border_fg, use_color=self.use_color),
            *render_mic_level_lines(ui, width, compact, border_fg=frame_border_fg, use_color=self.use_color),
            box_rule(
                "ACOUSTIC SPECTRUM & FSK DISCRIMINATOR",
                width,
                border_fg=frame_border_fg,
                title_fg=FG_CYAN,
                use_color=self.use_color,
            ),
        ]

        for m in metrics_list:
            lines.extend(
                render_band_lines(m, ui, width, wf_rows, border_fg=frame_border_fg, use_color=self.use_color)
            )

        lines.append(
            box_rule(
                "INTERCEPTED PAYLOAD (LIVE STREAM)",
                width,
                border_fg=frame_border_fg,
                title_fg=FG_CYAN,
                use_color=self.use_color,
            )
        )
        lines.extend(
            render_payload_lines(
                ui,
                width,
                1 + extra_payload_lines,
                border_fg=frame_border_fg,
                use_color=self.use_color,
                now=now,
            )
        )

        if split_body_rows > 0:
            left_w = max(48, min(58, (inner_w - 3) // 2 + 6))
            right_w = inner_w - 3 - left_w
            lines.append(
                box_split_rule(
                    "PACKET DISSECTOR (HEX / ASCII)",
                    "SIGINT EVENT LOG",
                    left_w,
                    right_w,
                    border_fg=frame_border_fg,
                    title_fg=FG_CYAN,
                    use_color=self.use_color,
                )
            )
            dissector_lines = render_dissector_lines(ui, split_body_rows, use_color=use_color, max_width=left_w)
            audit_lines = render_audit_lines(ui, split_body_rows, use_color=use_color)
            for l_cell, r_cell in zip(dissector_lines, audit_lines, strict=True):
                lines.append(
                    box_split_row(
                        l_cell,
                        r_cell,
                        left_w,
                        right_w,
                        border_fg=frame_border_fg,
                        use_color=self.use_color,
                    )
                )
            lines.append(
                box_rule(
                    "VERIFIED INTERCEPT LOG",
                    width,
                    border_fg=frame_border_fg,
                    title_fg=FG_CYAN,
                    join_char="╧",
                    join_left_w=left_w,
                    use_color=self.use_color,
                )
            )
        elif stacked_dissector_rows > 0:
            lines.append(
                box_rule(
                    "PACKET DISSECTOR (HEX / ASCII)",
                    width,
                    border_fg=frame_border_fg,
                    title_fg=FG_CYAN,
                    use_color=self.use_color,
                )
            )
            for d_line in render_dissector_lines(ui, stacked_dissector_rows, use_color=use_color, max_width=inner_w):
                lines.append(box_row(d_line, width, border_fg=frame_border_fg, use_color=self.use_color))
            lines.append(
                box_rule(
                    "VERIFIED INTERCEPT LOG",
                    width,
                    border_fg=frame_border_fg,
                    title_fg=FG_CYAN,
                    use_color=self.use_color,
                )
            )
        else:
            lines.append(
                box_rule(
                    "VERIFIED INTERCEPT LOG",
                    width,
                    border_fg=frame_border_fg,
                    title_fg=FG_CYAN,
                    use_color=self.use_color,
                )
            )

        lines.extend(
            render_history_lines(
                ui,
                width,
                max_history_rows,
                border_fg=frame_border_fg,
                use_color=self.use_color,
            )
        )
        lines.append(box_bot(width, border_fg=frame_border_fg, use_color=self.use_color))

        if width >= 92:
            footer_text = " [B] CYCLE BAND | [CTRL+C] QUIT | --check LINK TEST | TIP: DISABLE MIC NOISE SUPPRESSION FOR 16+ kHz "
        elif width >= 68:
            footer_text = " [B] BAND | [CTRL+C] QUIT | TIP: DISABLE MIC NOISE SUPPRESSION FOR 16+ kHz "
        else:
            footer_text = " [B] BAND | [CTRL+C] QUIT | NO MIC AI NOISE SUPP "
        lines.append(paint(clip_ansi(footer_text, width), FG_AMBER, use_color=self.use_color))
        return lines

    def render_frame(
        self,
        ui: ReceiverUiState,
        metrics_list: list[BandMetrics],
        *,
        cols: int,
        rows: int,
        now: float | None = None,
    ) -> str:
        """Build cursor-home ANSI HUD redraw string sized to (cols, rows)."""
        lines = self.render_lines(ui, metrics_list, cols=cols, rows=rows, now=now)
        return "\x1b[H" + "\n".join(line + "\x1b[K" for line in lines) + "\x1b[J"

    def render(self, ui: ReceiverUiState, metrics_list: list[BandMetrics]) -> None:
        """Redraw the full terminal dashboard from the top-left cursor position."""
        cols, rows = shutil.get_terminal_size((100, 32))
        frame_str = self.render_frame(ui, metrics_list, cols=cols, rows=rows)
        sys.stdout.write(frame_str)
        sys.stdout.flush()


def _crc_label(ev: ReceiverEvent) -> str:
    return f"CRC-{ev.crc_bits}"


def _crc_hex(value: int, ev: ReceiverEvent) -> str:
    return f"0x{value:04X}" if ev.crc_bits == 16 else f"0x{value:02X}"


def apply_events(
    ui: ReceiverUiState,
    events: list[ReceiverEvent],
    *,
    plain: bool,
    now: float | None = None,
) -> None:
    """Apply decoded protocol events to UI state and optionally print plain log lines."""
    for ev in events:
        ts = datetime.now().strftime("%H:%M:%S")
        cur_mono = time.monotonic() if now is None else now
        if ev.kind == "sync_locked":
            ui.status_tone = "locked"
            ui.status_text = f"SYNC LOCKED :: {ev.mode.label} (SNR {ev.snr:.1f}x)"
            ui.active_mode_label = ev.mode.name.upper()
            ui.active_mode_name = ev.mode.name
            ui.active_snr = ev.snr
            ui.active_frame_version = ev.frame_version
            ui.expected_len = 0
            ui.received_chars = []
            ui.received_raw_bytes = []
            ui.received_count = 0
            ui.utf8 = codecs.getincrementaldecoder("utf-8")("replace")
            ui.last_bits = "--------"
            ui.last_byte_hex = "--"
            ui.last_char = "-"
            ui.last_crc_actual = None
            ui.last_crc_expected = None
            ui.last_fec_corrected = 0
            ui.last_auth_status = ""
            ui.last_auth_counter = 0
            ui.last_err_note = ""
            ui.verified_until = 0.0
            ui.last_crc_note = "Receiving length + payload bytes..."
            sfd_tag = "v3.AUTH" if ev.frame_version == 3 else ("v2.FEC" if ev.frame_version == 2 else "v1")
            log_audit(ui, "LOCK", f"{ev.mode.name.upper()} {sfd_tag} ({ev.snr:.1f}x)")
            if plain:
                bname = band_from_frequency_mode(ev.mode).name
                print(
                    f"[{ts}] SYNC_LOCKED mode={ev.mode.name} snr={ev.snr:.1f} "
                    f"band={bname} f0={ev.mode.f0:.0f} f1={ev.mode.f1:.0f}",
                    flush=True,
                )

        elif ev.kind == "byte":
            ui.expected_len = ev.expected_len
            ui.active_frame_version = ev.frame_version
            ui.received_count += 1
            raw_byte = ev.raw_byte if (ev.raw_byte or ev.bits_snapshot == "00000000") else (
                int(ev.bits_snapshot, 2) if len(ev.bits_snapshot) == 8 else 0
            )
            ui.received_raw_bytes.append(raw_byte)
            ui.total_bytes_rx += 1
            piece = ui.utf8.decode(bytes([raw_byte]))
            if piece:
                ui.received_chars.extend(piece)
                ui.last_char = printable_text(piece)
            else:
                ui.last_char = "…"
            ui.last_bits = ev.bits_snapshot
            ui.last_byte_hex = f"0x{raw_byte:02X}"
            log_audit(
                ui,
                "RX",
                f"[{ev.byte_index:02d}/{ev.expected_len:02d}] {ev.bits_snapshot} 0x{raw_byte:02X} '{ui.last_char}'",
            )
            if plain:
                print(
                    f"[{ts}] CHAR [{ev.byte_index}/{ev.expected_len}] {ev.bits_snapshot} -> {ev.char!r}",
                    flush=True,
                )

        elif ev.kind == "frame_ok":
            raw_text = ev.payload_bytes.decode("utf-8", errors="replace")
            safe_text = printable_text(raw_text)
            ui.frame_seq += 1
            ui.frames_ok += 1
            ui.active_mode_label = ev.mode.name.upper()
            ui.active_mode_name = ""
            ui.received_chars = list(raw_text)
            ui.received_count = len(ev.payload_bytes)
            ui.expected_len = len(ev.payload_bytes)
            ui.last_frame_raw = ev.payload_bytes
            ui.last_frame_len = len(ev.payload_bytes)
            ui.last_frame_version = ev.frame_version
            ui.last_crc_bits = ev.crc_bits
            ui.last_crc_actual = ev.crc_actual
            ui.last_crc_expected = ev.crc_expected
            ui.last_fec_corrected = ev.fec_corrected
            ui.last_auth_status = ev.auth_status
            ui.last_auth_counter = ev.auth_counter
            ui.last_err_note = ""
            ui.verified_until = cur_mono + VERIFIED_HOLD_SEC

            if ev.chunk_total > 1 and (ev.frame_version != 3 or ev.auth_status == "AUTHENTIC"):
                mf_key = (ev.frame_version, ev.msg_id)
                seen_set = ui._mf_seen_map.setdefault(mf_key, set())
                seen_set.add(ev.chunk_index)
                if len(ui._mf_seen_map) > 16:
                    oldest_key = next(iter(ui._mf_seen_map))
                    if oldest_key != mf_key:
                        del ui._mf_seen_map[oldest_key]
                ui.mf_active = True
                ui.mf_msg_id = ev.msg_id
                ui.mf_chunk_index = ev.chunk_index
                ui.mf_chunk_total = ev.chunk_total
                ui.mf_chunks_seen = len(seen_set)
            elif ev.chunk_total <= 1:
                ui.mf_active = False
                ui.mf_chunks_seen = 0
                ui.mf_chunk_total = 1

            repaired = (
                f"FEC repaired {ev.fec_corrected} byte{'s' if ev.fec_corrected != 1 else ''}"
                if ev.fec_corrected
                else "FEC clean"
            )
            if ev.frame_version == 3:
                if ev.auth_status == "AUTHENTIC":
                    ui.status_tone = "ok"
                    ui.status_text = f"AUTHENTIC v3 #{ev.auth_counter} ({ev.mode.name.upper()}) ▸ {safe_text}"
                    tag = "AUTH"
                    audit_tag = "AUTH"
                elif ev.auth_status == "REPLAY":
                    ui.status_tone = "warn"
                    ui.status_text = f"REPLAY BLOCKED #{ev.auth_counter} ({ev.mode.name.upper()}) ▸ {safe_text}"
                    tag = "REPLAY"
                    audit_tag = "REPLAY"
                else:
                    ui.status_tone = "warn"
                    ui.status_text = f"UNVERIFIED v3 #{ev.auth_counter} ({ev.mode.name.upper()}) ▸ {safe_text}"
                    tag = "UNVER"
                    audit_tag = "UNVER"
                ui.last_crc_note = f"CRC-16 PASS (0x{ev.crc_actual:04X}) | {ev.auth_status} #{ev.auth_counter} | {repaired}"
                hist_crc = f"CRC16:0x{ev.crc_actual:04X} #{ev.auth_counter}"
                row_crc = f"0x{ev.crc_actual:04X}"
                audit_msg = f"#{ui.frame_seq:02d} v3 {ev.auth_status} ctr={ev.auth_counter} fix={ev.fec_corrected}"
            elif ev.frame_version == 2:
                ui.status_tone = "ok"
                ui.status_text = f"DECODED & VERIFIED ({ev.mode.name.upper()}) ▸ {safe_text}"
                ui.last_crc_note = f"CRC-16 PASS (0x{ev.crc_actual:04X}) | {repaired}"
                tag = f"MF {ev.chunk_index + 1}/{ev.chunk_total}" if ev.chunk_total > 1 else "OK+FEC"
                hist_crc = f"CRC16:0x{ev.crc_actual:04X} fix:{ev.fec_corrected}"
                row_crc = f"0x{ev.crc_actual:04X}"
                audit_tag = "FEC" if ev.fec_corrected else "OK"
                audit_msg = f"#{ui.frame_seq:02d} {len(ev.payload_bytes)}B 0x{ev.crc_actual:04X} fix={ev.fec_corrected}"
            else:
                ui.status_tone = "ok"
                ui.status_text = f"DECODED & VERIFIED ({ev.mode.name.upper()}) ▸ {safe_text}"
                ui.last_crc_note = f"CRC-8 PASS (0x{ev.crc_actual:02X} == 0x{ev.crc_expected:02X})"
                tag = "OK"
                hist_crc = f"CRC:0x{ev.crc_actual:02X}"
                row_crc = f"0x{ev.crc_actual:02X}"
                audit_tag = "OK"
                audit_msg = f"#{ui.frame_seq:02d} {len(ev.payload_bytes)}B 0x{ev.crc_actual:02X} PASS"

            ui.history.appendleft(
                f"[{ts}] [{tag}] {ev.mode.name.upper():<7} SNR:{ev.snr:4.1f}x {hist_crc} | {safe_text}"
            )
            ui.history_rows.appendleft(
                (ts, tag, ev.mode.name.upper(), ev.snr, len(ev.payload_bytes), row_crc, safe_text)
            )
            log_audit(ui, audit_tag, audit_msg)
            if plain:
                bname = band_from_frequency_mode(ev.mode).name
                extra = f" fec_fixed={ev.fec_corrected}" if ev.frame_version in (2, 3) else ""
                tail = ""
                if ev.frame_version == 3:
                    tail += f" ver=3 auth={ev.auth_status} ctr={ev.auth_counter}"
                if ev.chunk_total > 1:
                    tail += f" msg=0x{ev.msg_id:04X} chunk={ev.chunk_index + 1}/{ev.chunk_total}"
                tail += f" band={bname} f0={ev.mode.f0:.0f} f1={ev.mode.f1:.0f}"
                print(
                    f"[{ts}] FRAME_OK mode={ev.mode.name} crc={_crc_hex(ev.crc_actual, ev)}{extra} text={raw_text!r}{tail}",
                    flush=True,
                )

        elif ev.kind == "message_ok":
            raw_text = ev.message_bytes.decode("utf-8", errors="replace")
            safe_text = printable_text(raw_text)
            ui.status_tone = "ok"
            ui.active_mode_label = ev.mode.name.upper()
            ui.active_mode_name = ""
            ui.status_text = f"MESSAGE REASSEMBLED ({ev.chunk_total} chunks) ▸ {safe_text}"
            ui.received_chars = list(raw_text)
            ui.received_count = len(ev.message_bytes)
            ui.expected_len = len(ev.message_bytes)
            ui.last_frame_raw = ev.message_bytes
            ui.last_frame_len = len(ev.message_bytes)
            ui.last_frame_version = ev.frame_version
            ui.last_crc_bits = 16
            ui.last_crc_actual = ev.crc_actual
            ui.last_crc_expected = ev.crc_expected
            ui.last_fec_corrected = ev.fec_corrected
            ui.last_auth_status = ev.auth_status
            ui.last_auth_counter = ev.auth_counter
            ui.mf_active = False
            ui.mf_chunks_seen = ev.chunk_total
            ui.mf_chunk_total = ev.chunk_total
            ui._mf_seen_map.pop((ev.frame_version, ev.msg_id), None)
            ui.verified_until = cur_mono + VERIFIED_HOLD_SEC
            ui.last_crc_note = (
                f"MSG CRC-16 PASS (0x{ev.crc_actual:04X}) | {ev.chunk_total} chunks | fix:{ev.fec_corrected}"
            )
            ui.history.appendleft(
                f"[{ts}] [MSG] {ev.mode.name.upper():<7} SNR:{ev.snr:4.1f}x {ev.chunk_total}chunks CRC16:0x{ev.crc_actual:04X} | {safe_text}"
            )
            ui.history_rows.appendleft(
                (ts, "MSG", ev.mode.name.upper(), ev.snr, len(ev.message_bytes), f"0x{ev.crc_actual:04X}", safe_text)
            )
            log_audit(ui, "MSG", f"msg=0x{ev.msg_id:04X} {ev.chunk_total}ch {len(ev.message_bytes)}B 0x{ev.crc_actual:04X}")
            if plain:
                bname = band_from_frequency_mode(ev.mode).name
                auth_part = f" auth={ev.auth_status}" if ev.frame_version == 3 else ""
                print(
                    f"[{ts}] MESSAGE_OK mode={ev.mode.name} chunks={ev.chunk_total} "
                    f"msg=0x{ev.msg_id:04X} crc=0x{ev.crc_actual:04X}{auth_part} text={raw_text!r} "
                    f"band={bname} f0={ev.mode.f0:.0f} f1={ev.mode.f1:.0f}",
                    flush=True,
                )

        elif ev.kind == "message_crc_err":
            ui.status_tone = "err"
            ui.last_err_note = ev.note or "Multi-frame CRC-16 mismatch"
            ui.mf_active = False
            ui._mf_seen_map.pop((ev.frame_version, ev.msg_id), None)
            ui.verified_until = cur_mono + VERIFIED_HOLD_SEC
            ui.status_text = f"MESSAGE CRC-16 MISMATCH ({ev.mode.name.upper()})"
            log_audit(ui, "MSGERR", f"msg=0x{ev.msg_id:04X} {ui.last_err_note}")
            if plain:
                print(
                    f"[{ts}] MESSAGE_CRC_ERR mode={ev.mode.name} msg=0x{ev.msg_id:04X} "
                    f"got=0x{ev.crc_actual:04X} expected=0x{ev.crc_expected:04X}",
                    flush=True,
                )

        elif ev.kind == "frame_crc_err":
            raw_text = ev.payload_bytes.decode("utf-8", errors="replace")
            safe_text = printable_text(raw_text)
            ui.frame_seq += 1
            ui.frames_err += 1
            ui.status_tone = "err"
            ui.active_mode_label = ev.mode.name.upper()
            ui.active_mode_name = ""
            label = _crc_label(ev)
            ui.status_text = (
                f"FEC COULD NOT REPAIR FRAME ({ev.mode.name.upper()})"
                if ev.note
                else f"{label} MISMATCH ({ev.mode.name.upper()})"
            )
            ui.received_chars = list(raw_text)
            ui.received_count = len(ev.payload_bytes)
            ui.expected_len = len(ev.payload_bytes)
            ui.last_frame_raw = ev.payload_bytes
            ui.last_frame_len = len(ev.payload_bytes)
            ui.last_frame_version = ev.frame_version
            ui.last_crc_bits = ev.crc_bits
            ui.last_crc_actual = ev.crc_actual
            ui.last_crc_expected = ev.crc_expected
            ui.last_fec_corrected = 0
            ui.last_err_note = ev.note
            ui.verified_until = cur_mono + VERIFIED_HOLD_SEC
            ui.last_crc_note = (
                f"{label} FAIL (got {_crc_hex(ev.crc_actual, ev)}, expected {_crc_hex(ev.crc_expected, ev)})"
                + (f" | {ev.note}" if ev.note else "")
            )
            ui.history.appendleft(
                f"[{ts}] [ERR] {ev.mode.name.upper():<7} {label}:{_crc_hex(ev.crc_actual, ev)}"
                f"!={_crc_hex(ev.crc_expected, ev)} | {safe_text}"
            )
            ui.history_rows.appendleft(
                (ts, "ERR", ev.mode.name.upper(), ev.snr, len(ev.payload_bytes), _crc_hex(ev.crc_actual, ev), safe_text)
            )
            log_audit(
                ui,
                "ERR",
                f"#{ui.frame_seq:02d} {label} FAIL {_crc_hex(ev.crc_actual, ev)}",
            )
            if plain:
                print(
                    f"[{ts}] FRAME_CRC_ERR mode={ev.mode.name} got={_crc_hex(ev.crc_actual, ev)} "
                    f"expected={_crc_hex(ev.crc_expected, ev)} text={raw_text!r}",
                    flush=True,
                )

        elif ev.kind == "sync_lost":
            ui.status_tone = "idle"
            ui.active_mode_name = ""
            ui.verified_until = 0.0
            ui.status_text = "CARRIER LOST — RESUMING PREAMBLE SEARCH..."
            ui.last_crc_note = ev.note or "Signal dropped before frame completion"
            log_audit(ui, "DROP", f"{ev.mode.name.upper()} {ui.last_crc_note}")
            if plain:
                suffix = f" note={ev.note!r}" if ev.note else ""
                print(f"[{ts}] SYNC_LOST mode={ev.mode.name}{suffix}", flush=True)


class LiveCapture:
    """Backward-compatible wrapper over ``_SubprocessCaptureStream``."""

    def __init__(self, cmd: list[str], chunk_bytes: int) -> None:
        self.cmd = cmd
        self.chunk_bytes = chunk_bytes
        self._stack = ExitStack()
        self._inner: _SubprocessCaptureStream | None = None

    def __enter__(self) -> LiveCapture:
        err_file = self._stack.enter_context(tempfile.TemporaryFile())
        self._inner = self._stack.enter_context(_SubprocessCaptureStream(self.cmd, self.chunk_bytes, err_file))
        return self

    def raw_chunks(self) -> Iterator[bytes]:
        assert self._inner is not None
        return self._inner.raw_chunks()

    def chunks(self) -> Iterator[bytes]:
        return self.raw_chunks()

    def pcm_chunks(self) -> Iterator[np.ndarray]:
        assert self._inner is not None
        return self._inner.pcm_chunks()

    def error_text(self) -> str:
        assert self._inner is not None
        return self._inner.error_text()

    def check_exit(self) -> None:
        assert self._inner is not None
        self._inner.check_exit()

    def __exit__(self, *_: object) -> None:
        self._stack.close()


def run_wav_input(
    wav_path: Path,
    demod: StreamDemodulator,
    ui: ReceiverUiState,
    hud: HudRenderer | None,
    *,
    realtime: bool,
    plain: bool,
) -> int:
    """Process an existing WAV file through the demodulator."""
    wav_rate, samples = read_wav(wav_path)
    if wav_rate != demod.sample_rate:
        raise ValueError(
            f"WAV sample rate {wav_rate} Hz does not match receiver --sample-rate {demod.sample_rate} Hz"
        )
    band_names = "+".join(d.mode.name.upper() for d in demod.demodulators)
    log_audit(ui, "SYS", f"Replay armed: {wav_path.name} ({band_names})")
    chunk_samples = demod.step_samples * 8  # ~40 ms chunks
    chunk_sec = chunk_samples / float(wav_rate)

    for chunk_idx, offset in enumerate(range(0, samples.size, chunk_samples)):
        chunk = samples[offset : offset + chunk_samples]
        update_level(ui, chunk, live=False)
        events = demod.feed(chunk)
        apply_events(ui, events, plain=plain)
        metrics_list = [d.latest_metrics for d in demod.demodulators]
        record_metrics(ui, metrics_list)
        if hud is not None and (realtime or events or (chunk_idx % 4 == 0)):
            hud.render(ui, metrics_list)
        if realtime:
            time.sleep(chunk_sec)

    events = demod.flush()
    apply_events(ui, events, plain=plain)
    metrics_list = [d.latest_metrics for d in demod.demodulators]
    record_metrics(ui, metrics_list)
    if hud is not None:
        hud.render(ui, metrics_list)
        if realtime:
            time.sleep(1.5)
    return 0


def run_live_capture(
    source: CaptureBackend | list[str],
    demod: StreamDemodulator,
    ui: ReceiverUiState,
    hud: HudRenderer | None,
    *,
    plain: bool,
    record_path: Path | None = None,
) -> int:
    """Stream live mono S16_LE PCM from audio capture backend (optionally recording it)."""
    band_names = "+".join(d.mode.name.upper() for d in demod.demodulators)
    log_audit(ui, "SYS", f"Acoustic sensor armed ({band_names})")
    chunk_samples = demod.step_samples * 4  # ~20 ms chunks
    chunk_bytes = chunk_samples * 2

    last_draw = 0.0
    with ExitStack() as stack:
        recorder: wave.Wave_write | None = None
        if record_path is not None:
            record_path.parent.mkdir(parents=True, exist_ok=True)
            recorder = stack.enter_context(wave.open(str(record_path), "wb"))
            recorder.setnchannels(1)
            recorder.setsampwidth(2)
            recorder.setframerate(demod.sample_rate)

        ctx: AbstractContextManager[CaptureStream | LiveCapture] = (
            LiveCapture(source, chunk_bytes)
            if isinstance(source, list)
            else source.open_stream(demod.sample_rate, chunk_samples)
        )
        cap = stack.enter_context(ctx)
        key_reader = stack.enter_context(NonBlockingKeyReader()) if hud is not None else None
        try:
            for raw in cap.raw_chunks():
                if recorder is not None:
                    recorder.writeframes(raw)
                if hud is not None and key_reader is not None and key_reader.poll_key() == "b":
                    cycle_rx_band(ui, demod)
                    metrics_list = [d.latest_metrics for d in demod.demodulators]
                    hud.render(ui, metrics_list)
                    last_draw = time.monotonic()
                pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
                now = time.monotonic()
                update_level(ui, pcm, live=True, now=now)
                events = demod.feed(pcm)
                apply_events(ui, events, plain=plain, now=now)
                settle_verified_banner(ui, now=now)
                metrics_list = [d.latest_metrics for d in demod.demodulators]

                if hud is not None and (events or (now - last_draw) >= 0.05):
                    record_metrics(ui, metrics_list)
                    hud.render(ui, metrics_list)
                    last_draw = now
        except KeyboardInterrupt:
            return 0
        cap.check_exit()
    return 0


# ---------------------------------------------------------------------------------------------
# Link check: measure how well each band reaches this microphone before going on stage.
# (Shared classification helpers imported from sonicshield_lab.core.link.)
# ---------------------------------------------------------------------------------------------


def format_check_report(bands: list[BandCheck], ui: ReceiverUiState, snr_threshold: float) -> str:
    lines = [
        "",
        "LINK CHECK RESULT",
        f"  mic level: avg {ui.level_db:.0f} dBFS, peak {ui.peak_db:.0f} dBFS"
        + ("   !! CLIPPING SEEN" if ui.level_warn.startswith("CLIPPING") else ""),
        f"  (receiver locks at {snr_threshold:.1f}x; GOOD >= {GOOD_SNR:.0f}x on both tones)",
        "",
        f"  {'band':<11}{'f0 SNR':>9}{'f1 SNR':>9}{'tilt':>9}   verdict",
    ]
    best_band_name = None
    best_mode_obj: FrequencyMode | None = None
    best_score = 0.0
    for b in bands:
        canon_name = band_from_frequency_mode(b.mode).name
        tilt = b.tilt_db
        tilt_txt = f"{tilt:+.1f} dB" if tilt is not None and min(b.best0, b.best1) >= WEAK_SNR else "--"
        lines.append(
            f"  {canon_name.upper():<11}{b.best0:8.1f}x{b.best1:8.1f}x{tilt_txt:>10}   "
            f"{classify_link(b.best0, b.best1, tilt)}"
        )
        score = min(b.best0, b.best1)
        if score > best_score:
            best_band_name = canon_name
            best_mode_obj = b.mode
            best_score = score
    lines.append("")
    if best_band_name is not None and best_score >= GOOD_SNR:
        hint = (
            f"--f0 {best_mode_obj.f0:.0f} --f1 {best_mode_obj.f1:.0f}"
            if best_band_name == "custom" and best_mode_obj is not None
            else f"--band {best_band_name}"
        )
        lines.append(f"  -> Use {hint} on the transmitter. Both tones arrive comfortably.")
    elif best_band_name is not None and best_score >= MARGINAL_SNR:
        lines.append(
            f"  -> {best_band_name.upper()} works but with little margin: raise TX volume, move the speaker closer,"
            " or use --bit-ms 100 on both laptops (and --fec on the transmitter)."
        )
    else:
        lines.append(
            "  -> No band arrives cleanly. Check the mic input (--list-devices), disable noise suppression,"
            " raise TX volume, move the laptops closer, then run the check again."
        )
    return "\n".join(lines)


def run_link_check(
    args: argparse.Namespace,
    modes: list[FrequencyMode],
    ui: ReceiverUiState,
) -> int:
    """Listen for the transmitter's --calibrate tones and report per-band link quality."""
    demod = StreamDemodulator(
        modes,
        sample_rate=args.sample_rate,
        bit_ms=args.bit_ms,
        snr_threshold=args.snr,
        exclusive_lock=False,
    )
    bands = [BandCheck(mode=d.mode) for d in demod.demodulators]
    for d, band in zip(demod.demodulators, bands, strict=True):
        d.metrics_sink = band.feed

    def progress(elapsed: float, total: float) -> None:
        if not sys.stdout.isatty():
            return
        cells = "  ".join(f"{b.mode.name.upper()} f0 {b.best0:4.1f}x f1 {b.best1:4.1f}x" for b in bands)
        warn = f"  !! {ui.level_warn}" if ui.level_warn else ""
        sys.stdout.write(f"\r  listening {elapsed:4.1f}/{total:.0f}s  {cells}{warn}\x1b[K")
        sys.stdout.flush()

    if args.wav is not None:
        rate, samples = read_wav(args.wav)
        if rate != args.sample_rate:
            raise ValueError(f"WAV sample rate {rate} Hz does not match --sample-rate {args.sample_rate} Hz")
        chunk = demod.step_samples * 8
        for offset in range(0, samples.size, chunk):
            piece = samples[offset : offset + chunk]
            update_level(ui, piece, live=False)
            demod.feed(piece)
    else:
        capture = resolve_capture_backend(args.backend, args.sample_rate, args.source)
        total = float(args.check_seconds)
        print(
            f"Link check via {capture.display_label}: run  airgap tx --calibrate --band <audible|mid|ultrasonic>  "
            f"on the transmitter now ({total:.0f} s window).",
            flush=True,
        )
        chunk_samples = demod.step_samples * 4
        started = time.monotonic()
        last_draw = 0.0
        try:
            with capture.open_stream(args.sample_rate, chunk_samples) as cap:
                for raw in cap.raw_chunks():
                    pcm = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
                    update_level(ui, pcm, live=True)
                    demod.feed(pcm)
                    elapsed = time.monotonic() - started
                    if elapsed - last_draw >= 0.25:
                        progress(elapsed, total)
                        last_draw = elapsed
                    if elapsed >= total:
                        break
                else:
                    cap.check_exit()
        except KeyboardInterrupt:
            pass
        if sys.stdout.isatty():
            sys.stdout.write("\r\x1b[K")
    print(format_check_report(bands, ui, args.snr), flush=True)
    return 0 if any(min(b.best0, b.best1) >= MARGINAL_SNR for b in bands) else 1


def list_devices() -> int:
    """Print capture devices from whichever audio tools are installed."""
    report, found = format_device_report()
    print(report)
    return 0 if found else 1


def parse_args(argv: list[str] | None = None, *, cfg: SonicShieldConfig | None = None) -> argparse.Namespace:
    """Parse CLI options for the live FSK receiver."""
    known, resolved_cfg = preparse_config(argv, cfg=cfg)
    default_backend = (
        resolved_cfg.rx.capture_backend
        if resolved_cfg.rx.capture_backend in ("auto", "parecord", "pw-record", "arecord", "sounddevice")
        else "auto"
    )

    parser = argparse.ArgumentParser(
        description="SonicShield Lab — Projector-Ready Acoustic FSK Receiver HUD"
    )
    parser.add_argument("--config", type=Path, default=known.config, help="Path to TOML configuration file")
    parser.add_argument("--verbose", action="store_true", help="Enable structured debug logging to stderr")
    add_band_args(parser, allow_auto=True)
    parser.add_argument(
        "--sample-rate",
        type=bounded_arg(int, 8000, 192000, "--sample-rate"),
        default=resolved_cfg.modem.sample_rate,
        help="Sample rate in Hz (default: 48000)",
    )
    add_profile_arg(parser, resolved_cfg)
    add_auth_args(parser, for_tx=False)
    parser.add_argument(
        "--bit-ms",
        type=bounded_arg(int, 20, 500, "--bit-ms"),
        default=None,
        help="Bit duration in ms, 20..500 (default: 50 or --profile default). Must match the transmitter.",
    )
    parser.add_argument(
        "--snr",
        type=bounded_arg(float, 1.0, 20.0, "--snr"),
        default=resolved_cfg.rx.snr,
        help="Sync detection SNR threshold (default: 2.2)",
    )
    parser.add_argument(
        "--backend",
        choices=["auto", "parecord", "pw-record", "arecord", "sounddevice"],
        default=default_backend,
        help="Audio capture backend (default: auto)",
    )
    parser.add_argument(
        "--source",
        type=str,
        default=resolved_cfg.rx.source or None,
        help="Optional audio input source/device name",
    )
    parser.add_argument("--list-devices", action="store_true", help="List audio capture devices and exit")
    parser.add_argument("--wav", type=Path, default=None, help="Decode from a WAV file instead of live mic")
    parser.add_argument(
        "--record",
        type=Path,
        default=None,
        help="Also save the live microphone audio to this WAV file (replay a bad run later with --wav)",
    )
    parser.add_argument("--realtime", action="store_true", help="Pace --wav decoding at wall-clock speed")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Link check: listen for the transmitter's --calibrate tones and report per-band quality",
    )
    parser.add_argument(
        "--check-seconds",
        type=bounded_arg(int, 3, 300, "--check-seconds"),
        default=resolved_cfg.rx.check_seconds,
        help="Length of the --check listening window (default: 20)",
    )
    parser.add_argument("--plain", action="store_true", help="Plain line-based log output instead of terminal HUD")
    parser.add_argument(
        "--no-color",
        action="store_true",
        default=resolved_cfg.ui.no_color,
        help="Render HUD without ANSI colors",
    )
    args = parser.parse_args(argv)
    resolve_profile_args(args, resolved_cfg, include_fec=False)
    if args.record is not None and args.wav is not None:
        parser.error("--record saves live microphone audio; it cannot be combined with --wav")
    bands, legacy_high = resolve_cli_bands(args, resolved_cfg, allow_auto=True, emit_warnings=False)
    args._resolved_bands = bands
    args._legacy_high = legacy_high
    args._band_warnings = [
        msg for b in bands for msg in collect_band_warnings(b, sample_rate=args.sample_rate)
    ]
    if len(bands) > 1:
        args.band = "auto"
        args.mode = "auto"
    elif bands[0].name == "custom":
        args.band = "custom"
        args.mode = "custom"
        args.f0 = bands[0].f0
        args.f1 = bands[0].f1
    else:
        args.band = bands[0].name
        args.mode = "high" if (legacy_high and bands[0].name == "ultrasonic") else bands[0].name
    return args


def print_exit_summary(ui: ReceiverUiState) -> None:
    """Print decoded session history to stdout after leaving the HUD alternate screen."""
    print(f"SonicShield Receiver exited (OK: {ui.frames_ok}, CRC Err: {ui.frames_err}).")
    for item in reversed(ui.history):
        print(f"  {item}")


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    try:
        args = parse_args(argv)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(verbose=args.verbose)
    try:
        return _run(args)
    except KeyboardInterrupt:
        return 0
    except (ValueError, AudioBackendError, RuntimeError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:
    if args.list_devices:
        return list_devices()

    for warn_msg in getattr(args, "_band_warnings", ()):
        print(f"warning: {warn_msg}", file=sys.stderr)

    auth_key = resolve_auth_key(args)
    modes = resolve_modes(args)
    resolved_bands: list[Band] = list(getattr(args, "_resolved_bands", []))
    band_key = getattr(args, "band", None) or ("auto" if len(modes) > 1 else modes[0].name)
    custom_band = resolved_bands[0] if (len(resolved_bands) == 1 and resolved_bands[0].name == "custom") else None
    ui = ReceiverUiState(
        auth_enabled=auth_key is not None,
        sample_rate=args.sample_rate,
        band_cycle_key=band_key,
        configured_band_label=(
            format_rx_band_header(resolved_bands, band_key)
            if resolved_bands
            else format_rx_band_header([band_from_frequency_mode(m) for m in modes], band_key)
        ),
        custom_band=custom_band,
    )

    if args.check:
        return run_link_check(args, modes, ui)

    demod = StreamDemodulator(
        modes,
        sample_rate=args.sample_rate,
        bit_ms=args.bit_ms,
        snr_threshold=args.snr,
        spectrum_bars=20,
        auth_key=auth_key,
    )
    use_hud = (not args.plain) and sys.stdout.isatty()
    use_color = (not args.no_color) and sys.stdout.isatty()

    if args.wav is not None:
        backend_label = f"WAV:{args.wav.name}"
        if use_hud:
            with HudRenderer(backend_label, args.sample_rate, args.bit_ms, use_color) as hud:
                rc = run_wav_input(
                    args.wav,
                    demod,
                    ui,
                    hud,
                    realtime=args.realtime,
                    plain=False,
                )
            print_exit_summary(ui)
            return rc
        return run_wav_input(args.wav, demod, ui, None, realtime=args.realtime, plain=True)

    capture = resolve_capture_backend(args.backend, args.sample_rate, args.source)
    if use_hud:
        with HudRenderer(capture.display_label, args.sample_rate, args.bit_ms, use_color) as hud:
            hud.render(ui, [d.latest_metrics for d in demod.demodulators])
            rc = run_live_capture(capture, demod, ui, hud, plain=False, record_path=args.record)
        print_exit_summary(ui)
        return rc

    print(
        f"Listening via {capture.display_label} @ {args.sample_rate} Hz | Modes: {', '.join(m.label for m in modes)}"
        + (f" | Recording to {args.record}" if args.record else ""),
        flush=True,
    )
    return run_live_capture(capture, demod, ui, None, plain=True, record_path=args.record)


if __name__ == "__main__":
    raise SystemExit(main())
