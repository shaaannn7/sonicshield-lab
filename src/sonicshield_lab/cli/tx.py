"""SonicShield Lab — Offline FSK transmitter console, pure HUD layout, and WAV exporter."""

from __future__ import annotations

import argparse
import logging
import shutil
import sys
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from sonicshield_lab.audio.backends import (
    AudioBackendError,
    PlaybackBackend,
    build_playback_cmd,
    resolve_playback_backend,
)
from sonicshield_lab.cli.common import (
    add_auth_args,
    add_band_args,
    add_profile_arg,
    bounded_arg,
    format_tx_announcement,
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
    resolve_band,
)
from sonicshield_lab.core.modem import (
    DEFAULT_BIT_MS,
    DEFAULT_SAMPLE_RATE,
    FEC_HEADER_PARITY,
    FEC_MAX_PAYLOAD,
    PROFILE_PRESETS,
    V3_MAX_PAYLOAD,
    V3_MF_MAX_PAYLOAD,
    EncodedFrameSpec,
    FrequencyMode,
    bits_to_byte,
    compute_timing,
    crc16_ccitt,
    encode_frame,
    encode_frame_fec,
    encode_frame_v2_mf,
    encode_frame_v3,
    fec_parity_len,
    frame_layout,
    synthesize_calibration_samples,
    synthesize_fsk_samples,
    write_wav,
)
from sonicshield_lab.core.modem import (
    estimate_airtime_sec as core_estimate_airtime_sec,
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
    FG_MATRIX,
    FG_MID,
    FG_PHOSPHOR,
    FG_SLATE,
    SCAN_FRAMES,
    badge,
    box_bot,
    box_row,
    box_rule,
    box_top,
    clip_ansi,
    display_width,
    format_meter,
    paint,
    printable_text,
)

logger = logging.getLogger(__name__)

WARMUP_MS = 400
MAX_CHUNK_BYTES = 240
FEC_CHUNK_BYTES = min(FEC_MAX_PAYLOAD, 100)  # shorter FEC frames limit burst damage exposure
LARGE_AIRTIME_WARN_SEC = 20.0


@dataclass
class TxUiState:
    """Mutable interactive transmitter state rendered by pure TX panel functions."""

    mode: FrequencyMode
    bit_ms: int = DEFAULT_BIT_MS
    sample_rate: int = DEFAULT_SAMPLE_RATE
    volume: float = 0.85
    fec: bool = False
    backend_label: str = "OFFLINE-WAV"
    status_state: str = "ready"  # ready, tx, done, err
    phase_badge: str = "READY"
    mod_tag: str = "-"
    stage_detail: str = "Type text + Enter to send"
    progress: float = 0.0
    elapsed_sec: float = 0.0
    total_sec: float = 0.0
    last_payload: str = ""
    last_bytes: int = 0
    last_checksum: int | None = None
    last_crc_bits: int = 8
    last_parity_len: int = 0
    last_est_sec: float | None = None
    last_wav_path: str = ""
    last_notice: str = ""
    last_error: str = ""
    large_warning: str = ""
    sent_count: int = 0
    tick: int = 0
    auth_enabled: bool = False
    next_counter: int = 1
    last_counter: int | None = None
    last_proto_version: int = 1
    last_is_multiframe: bool = False
    # (ts, mode_tag, proto_tag, duration_sec, text)
    sent_log: deque[tuple[str, str, str, float, str]] = field(
        default_factory=lambda: deque(maxlen=3)
    )


def resolve_player(backend: str) -> list[str]:
    """Select an available Linux CLI audio player command prefix."""
    candidates = ["pw-play", "paplay", "aplay"] if backend == "auto" else [backend]
    for tool in candidates:
        if tool not in ("pw-play", "paplay", "aplay"):
            continue
        path = shutil.which(tool)
        if path:
            return build_playback_cmd(tool, path)
    raise RuntimeError(
        f"No audio playback tool found (tried {', '.join(candidates)}). "
        "Use --save-wav --no-play, install pipewire/pulseaudio/alsa-utils, or use --backend sounddevice."
    )


def build_mode(args: argparse.Namespace) -> FrequencyMode:
    """Resolve preset or custom FSK frequencies via canonical band validation."""
    resolved: object = getattr(args, "_resolved_band", None)
    if resolved is not None and isinstance(resolved, Band):
        return resolved.to_frequency_mode(legacy_high_name=bool(getattr(args, "_legacy_high", False)))

    sr = int(getattr(args, "sample_rate", DEFAULT_SAMPLE_RATE))
    bms = int(getattr(args, "bit_ms", None) or DEFAULT_BIT_MS)
    f0 = getattr(args, "f0", None)
    f1 = getattr(args, "f1", None)
    cli_band = getattr(args, "band", None)
    cli_mode = getattr(args, "mode", None)

    if cli_band is not None and cli_mode is not None:
        raise ValueError("Pass either --band or legacy --mode, not both")
    if (cli_band is not None or cli_mode is not None) and (f0 is not None or f1 is not None):
        raise ValueError("Cannot combine --band/--mode preset with custom --f0/--f1 frequencies")

    if f0 is not None or f1 is not None:
        band = resolve_band(None, f0=f0, f1=f1, sample_rate=sr, bit_ms=bms, emit_warnings=False)
        return band.to_frequency_mode(legacy_high_name=False)
    if cli_band is not None:
        band = resolve_band(cli_band, sample_rate=sr, bit_ms=bms, emit_warnings=False)
        return band.to_frequency_mode(legacy_high_name=False)
    raw_mode = cli_mode or "audible"
    band = resolve_band(raw_mode, sample_rate=sr, bit_ms=bms, emit_warnings=False)
    return band.to_frequency_mode(legacy_high_name=(raw_mode == "high"))


def split_text_chunks(text: str, max_bytes: int = MAX_CHUNK_BYTES) -> list[str]:
    """Split a long UTF-8 string into character-aligned chunks within ``max_bytes``."""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return [text]
    chunks: list[str] = []
    cur_chars: list[str] = []
    cur_bytes = 0
    for ch in text:
        ch_len = len(ch.encode("utf-8"))
        if cur_chars and (cur_bytes + ch_len) > max_bytes:
            chunks.append("".join(cur_chars))
            cur_chars = [ch]
            cur_bytes = ch_len
        else:
            cur_chars.append(ch)
            cur_bytes += ch_len
    if cur_chars:
        chunks.append("".join(cur_chars))
    return chunks


def build_tx_frame_specs(
    text: str,
    *,
    fec: bool = False,
    auth_key: bytes | None = None,
    start_counter: int = 1,
    msg_id: int | None = None,
) -> list[EncodedFrameSpec]:
    """Split UTF-8 text safely into v1, v2, v2-MF, or authenticated v3 wire frames."""
    raw = text.encode("utf-8")
    if not raw:
        raise ValueError("Payload text must not be empty")
    msg_crc = crc16_ccitt(raw)
    resolved_id = (msg_crc ^ (start_counter & 0xFFFF)) if msg_id is None else (msg_id & 0xFFFF)

    if auth_key is not None:
        if len(raw) <= V3_MAX_PAYLOAD:
            bits = encode_frame_v3(raw, key=auth_key, counter=start_counter)
            return [EncodedFrameSpec(bits=bits, chunk_payload=raw, frame_version=3, counter=start_counter)]
        chunks = split_text_chunks(text, min(V3_MF_MAX_PAYLOAD, FEC_CHUNK_BYTES))
        if start_counter + len(chunks) - 1 > 0xFFFFFFFF:
            raise ValueError("v3 anti-replay counter overflow for multi-frame transmission")
        specs: list[EncodedFrameSpec] = []
        for idx, chunk in enumerate(chunks):
            c_bytes = chunk.encode("utf-8")
            ctr = start_counter + idx
            specs.append(
                EncodedFrameSpec(
                    bits=encode_frame_v3(
                        c_bytes,
                        key=auth_key,
                        counter=ctr,
                        msg_id=resolved_id,
                        chunk_index=idx,
                        chunk_total=len(chunks),
                        msg_crc16=msg_crc,
                    ),
                    chunk_payload=c_bytes,
                    frame_version=3,
                    is_multiframe=True,
                    msg_id=resolved_id,
                    chunk_index=idx,
                    chunk_total=len(chunks),
                    msg_crc16=msg_crc,
                    counter=ctr,
                )
            )
        return specs

    if fec:
        chunks = split_text_chunks(text, FEC_CHUNK_BYTES)
        if len(chunks) == 1:
            c_bytes = chunks[0].encode("utf-8")
            return [EncodedFrameSpec(bits=encode_frame_fec(c_bytes), chunk_payload=c_bytes, frame_version=2)]
        return [
            EncodedFrameSpec(
                bits=encode_frame_v2_mf(
                    chunk.encode("utf-8"),
                    msg_id=resolved_id,
                    chunk_index=idx,
                    chunk_total=len(chunks),
                    msg_crc16=msg_crc,
                ),
                chunk_payload=chunk.encode("utf-8"),
                frame_version=2,
                is_multiframe=True,
                msg_id=resolved_id,
                chunk_index=idx,
                chunk_total=len(chunks),
                msg_crc16=msg_crc,
            )
            for idx, chunk in enumerate(chunks)
        ]

    chunks = split_text_chunks(text, MAX_CHUNK_BYTES)
    return [
        EncodedFrameSpec(
            bits=encode_frame(chunk.encode("utf-8")),
            chunk_payload=chunk.encode("utf-8"),
            frame_version=1,
            chunk_index=idx,
            chunk_total=len(chunks),
        )
        for idx, chunk in enumerate(chunks)
    ]


def estimate_frame_airtime_sec(
    payload_len: int,
    *,
    bit_ms: int,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    warmup_ms: int = WARMUP_MS,
    fec: bool = False,
    frame_bits_len: int | None = None,
) -> float:
    """Estimate duration in seconds matching ``synthesize_fsk_samples`` (with 120 ms tail)."""
    return core_estimate_airtime_sec(
        payload_len,
        sample_rate=sample_rate,
        bit_ms=bit_ms,
        warmup_ms=warmup_ms,
        tail_ms=120,
        fec=fec,
        frame_bits_len=frame_bits_len,
    )


def estimate_message_airtime_sec(
    text: str,
    *,
    bit_ms: int,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    warmup_ms: int = WARMUP_MS,
    fec: bool = False,
    auth_key: bytes | None = None,
) -> float:
    """Estimate total airtime in seconds across all frames required to transmit ``text``."""
    specs = build_tx_frame_specs(text, fec=fec, auth_key=auth_key, start_counter=1)
    total = sum(
        estimate_frame_airtime_sec(
            len(spec.chunk_payload),
            bit_ms=bit_ms,
            sample_rate=sample_rate,
            warmup_ms=warmup_ms,
            fec=fec,
            frame_bits_len=len(spec.bits),
        )
        for spec in specs
    )
    if len(specs) > 1:
        total += 0.35 * (len(specs) - 1)
    return total


def large_message_warning(
    est_sec: float,
    *,
    bit_ms: int,
    threshold_sec: float = LARGE_AIRTIME_WARN_SEC,
) -> str:
    """Return an operator warning string if estimated airtime exceeds ``threshold_sec``."""
    if est_sec <= threshold_sec:
        return ""
    faster = f" or --bit-ms {max(20, bit_ms // 2)}" if bit_ms > 30 else ""
    return f"Est ~{est_sec:.1f}s (>{threshold_sec:.0f}s); shorten text{faster}."


def next_wav_path(args: argparse.Namespace, *, force_numbered: bool = False) -> Path | None:
    """Return the WAV path for the next burst; numbered (``name_001.wav``) when several are written.

    A single one-shot message keeps the exact ``--save-wav`` name. Chunked messages, ``--repeat``,
    interactive, and piped sessions get ``name_001.wav``, ``name_002.wav``, ... so nothing is overwritten.
    """
    if args.save_wav is None:
        return None
    seq = getattr(args, "_wav_seq", 0) + 1
    args._wav_seq = seq
    multi = getattr(args, "_wav_multi", False)
    base = Path(args.save_wav)
    if force_numbered or multi:
        return base.with_name(f"{base.stem}_{seq:03d}{base.suffix}")
    return base


def tx_stage_text(
    elapsed: float,
    total_sec: float,
    payload_text: str | None,
    *,
    warmup_ms: int,
    bit_ms: int,
    fec: bool = False,
) -> str:
    """Describe what the transmitter is sending ``elapsed`` seconds into the burst."""
    if payload_text is None:
        return "TONE 0" if elapsed < (total_sec * 0.5) else "TONE 1"
    payload_bytes = payload_text.encode("utf-8")
    pre_bits, payload_bits, _ = frame_layout(len(payload_bytes), fec)
    byte_sec = (8 * bit_ms) / 1000.0
    header_sec = (warmup_ms / 1000.0) + (pre_bits * bit_ms / 1000.0)
    payload_end_sec = header_sec + (payload_bits / 8) * byte_sec
    if elapsed < (warmup_ms / 1000.0):
        return "WAKEUP"
    if elapsed < header_sec:
        return "SYNC 0xAA 0xAA 0x2A +LEN" if fec else "SYNC 0xAA 0xAA 0xD5"
    if elapsed < payload_end_sec:
        n_sent = min(len(payload_bytes), max(0, int((elapsed - header_sec) / byte_sec) + 1))
        return f"TX: {payload_bytes[:n_sent].decode('utf-8', errors='ignore')}"
    return f"TX: {payload_text}  +{'FEC parity + CRC-16' if fec else 'CRC-8'}"


def _describe_tx_phase(
    elapsed: float,
    *,
    warmup_sec: float,
    bit_sec: float,
    mode: FrequencyMode,
    payload_text: str | None,
    payload_bytes: bytes | None,
    frame_bits: list[int] | None,
    checksum: int | None,
    total_sec: float,
    fec: bool = False,
) -> tuple[str, str, str]:
    """Compute ``(phase_badge_text, modulator_indicator, live_tail)`` for elapsed playback time."""
    if payload_text is None or frame_bits is None or payload_bytes is None:
        if elapsed < 1.50:
            return "TONE_0", f"f0:{mode.f0 / 1000:.1f}k", "CALIBRATING CARRIER 0"
        if elapsed < 1.70:
            return "GAP", "MUTE", "INTER-TONE GUARD"
        if elapsed < 3.20:
            return "TONE_1", f"f1:{mode.f1 / 1000:.1f}k", "CALIBRATING CARRIER 1"
        return "TAIL", "MUTE", "CALIBRATION SWEEP"

    if elapsed < warmup_sec:
        return "WAKEUP", f"0:{mode.f0 / 1000:.1f}k", "CARRIER PRE-CHARGE"

    bit_idx = int((elapsed - warmup_sec) / max(1e-6, bit_sec))
    total_bits = len(frame_bits)
    if bit_idx >= total_bits:
        crc_lbl = f"CRC-16:0x{checksum:04X}" if (fec and checksum is not None) else (
            f"CRC-8:0x{checksum:02X}" if checksum is not None else "SEALED"
        )
        return "TAIL", f"0:{mode.f0 / 1000:.1f}k", f"{printable_text(payload_text)} ({crc_lbl})"

    cur_bit = frame_bits[bit_idx]
    cur_freq = mode.f1 if cur_bit else mode.f0
    mod_tag = f"{cur_bit}:{cur_freq / 1000:.1f}k"
    bit_pos = f"[{bit_idx + 1:03d}/{total_bits:03d}]"

    bit_ms = max(1, round(bit_sec * 1000.0))
    warmup_ms = round(warmup_sec * 1000.0)
    stage_txt = tx_stage_text(
        elapsed,
        total_sec,
        payload_text,
        warmup_ms=warmup_ms,
        bit_ms=bit_ms,
        fec=fec,
    )
    if stage_txt.startswith("SYNC"):
        return f"SYNC {bit_pos}", mod_tag, f"PREAMBLE {stage_txt[5:]}"
    if stage_txt.startswith("TX:") and "+" in stage_txt:
        tag = "FEC/CRC16" if fec else "CRC-8"
        return f"{tag} {bit_pos}", mod_tag, printable_text(stage_txt[4:])
    return f"DATA {bit_pos}", mod_tag, printable_text(stage_txt[4:] if stage_txt.startswith("TX: ") else stage_txt)


# ---------------------------------------------------------------------------
# Pure TX Panel Render Functions (data in -> list[str] out, exact width)
# ---------------------------------------------------------------------------


def format_frame_strip_parts(
    payload_len: int,
    *,
    fec: bool,
    checksum: int | None = None,
    parity_len: int = 0,
    use_color: bool = True,
    proto_version: int | None = None,
    counter: int | None = None,
    is_multiframe: bool = False,
) -> list[str]:
    """Build labeled frame tokens (without breaking a multi-char field across lines)."""
    resolved_ver = proto_version if proto_version is not None else (2 if fec else 1)
    len_txt = f"LEN[{payload_len:02X}]" if payload_len > 0 else "LEN"
    pay_txt = f"payload[{payload_len}B]" if payload_len > 0 else "payload"
    if resolved_ver == 3:
        par_val = parity_len if parity_len > 0 else 6
        ctr_txt = f"CTR[{counter}]" if counter is not None else "CTR"
        crc_txt = f"CRC-16[{checksum:04X}]" if checksum is not None else "CRC-16"
        raw = [
            ("PRE", FG_MID),
            ("SFD3[4C]", FG_CYAN),
            (ctr_txt, FG_AMBER),
            *( [("MF", FG_AMBER)] if is_multiframe else [] ),
            (pay_txt, FG_MATRIX),
            ("MAC[8B]", FG_AMBER),
            (f"parity[{par_val}B]", FG_AMBER),
            (crc_txt, FG_CYAN),
        ]
    elif resolved_ver == 2:
        par_val = parity_len if parity_len > 0 else (fec_parity_len(payload_len) if payload_len > 0 else 6)
        hdr_txt = f"HDR[{1 + FEC_HEADER_PARITY}B:{payload_len:02X}]" if payload_len > 0 else "HDR"
        crc_txt = f"CRC-16[{checksum:04X}]" if checksum is not None else "CRC-16"
        raw = [
            ("PRE", FG_MID),
            ("SFD_MF" if is_multiframe else "SFD2", FG_CYAN),
            (hdr_txt, FG_AMBER),
            (pay_txt, FG_MATRIX),
            (f"parity[{par_val}B]", FG_AMBER),
            (crc_txt, FG_CYAN),
        ]
    else:
        crc_txt = f"CRC-8[{checksum:02X}]" if checksum is not None else "CRC-8"
        raw = [
            ("PRE", FG_MID),
            ("SFD", FG_CYAN),
            (len_txt, FG_AMBER),
            (pay_txt, FG_MATRIX),
            (crc_txt, FG_CYAN),
        ]
    return [paint(label, color, use_color=use_color) for label, color in raw]


def _join_wrapped_tokens(
    prefix: str,
    tokens: list[str],
    sep: str,
    inner_w: int,
    *,
    cont_indent: str = "         ",
    use_color: bool = True,
) -> list[str]:
    """Join styled tokens with ``sep`` and wrap onto aligned continuation rows when needed."""
    lines: list[str] = []
    cur = prefix
    sep_styled = paint(sep, FG_SLATE, use_color=use_color)
    sep_w = display_width(sep)

    first_on_line = True
    for tok in tokens:
        tok_w = display_width(tok)
        add_w = tok_w if first_on_line else (sep_w + tok_w)
        if not first_on_line and (display_width(cur) + add_w) > inner_w:
            lines.append(cur)
            cur = cont_indent + tok
            first_on_line = False
        elif first_on_line and (display_width(cur) + tok_w) > inner_w:
            cur += tok
            first_on_line = False
        else:
            cur = cur + ("" if first_on_line else sep_styled) + tok
            first_on_line = False
    lines.append(cur)
    return lines


def render_tx_status_lines(ui: TxUiState, width: int, *, use_color: bool) -> list[str]:
    """Render READY vs active TRANSMITTING / DONE / ERROR banner + live countdown."""
    if ui.status_state == "tx":
        spin = SCAN_FRAMES[ui.tick % len(SCAN_FRAMES)]
        pill = badge(f"{spin} TRANSMITTING", FG_PHOSPHOR, BG_BADGE_LOCK, use_color=use_color)
        banner_bg = BG_BANNER_LOCK
        fg = FG_CYAN
        rem = max(0.0, ui.total_sec - ui.elapsed_sec)
        b_info = band_from_frequency_mode(ui.mode)
        vis_note = "audible" if b_info.audible else "near-inaudible"
        head = (
            f"band={b_info.name} {b_info.f0:.0f}/{b_info.f1:.0f}Hz ({vis_note}) | "
            f"{ui.phase_badge} | {ui.elapsed_sec:4.1f}/{ui.total_sec:4.1f}s (REM {rem:4.1f}s)"
        )
    elif ui.status_state == "err":
        pill = badge("TX ERROR", FG_CRIMSON, BG_BADGE_ERR, use_color=use_color)
        banner_bg = BG_BANNER_ERR
        fg = FG_CRIMSON
        head = printable_text(ui.last_error or "Transmission failed")
    elif ui.status_state == "done":
        pill = badge("TX COMPLETE", FG_MATRIX, BG_BADGE_OK, use_color=use_color)
        banner_bg = BG_BANNER_OK
        fg = FG_MATRIX
        head = f"DISPATCHED ({ui.total_sec:.2f}s)  |  SENT COUNT: {ui.sent_count}"
    else:
        mode_tag = "DRY-RUN // WAV" if ui.backend_label == "OFFLINE-WAV" else "READY // TX LAB"
        pill = badge(
            mode_tag,
            FG_MATRIX if ui.backend_label != "OFFLINE-WAV" else FG_AMBER,
            BG_BADGE_OK if ui.backend_label != "OFFLINE-WAV" else BG_BADGE_WARN,
            use_color=use_color,
        )
        banner_bg = BG_BANNER_IDLE
        fg = FG_MID
        est_note = (
            f"LAST EST {ui.last_est_sec:.2f}s"
            if ui.last_est_sec is not None
            else f"40B EST {estimate_frame_airtime_sec(40, bit_ms=ui.bit_ms, sample_rate=ui.sample_rate, fec=ui.fec):.1f}s"
        )
        head = f"ARMED // {ui.mode.name.upper()} | {est_note} | SENT: {ui.sent_count}"

    inner_w = max(0, width - 4)
    row = f"{pill}  {paint(head, BOLD, fg, use_color=use_color)}"
    if display_width(row) > inner_w:
        row = f"{pill} {paint(head, BOLD, fg, use_color=use_color)}"

    out = [box_row(row, width, border_fg=FG_CYAN if ui.status_state == "tx" else FG_SLATE, bg=banner_bg, use_color=use_color, ellipsis="…")]

    bar_w = max(10, min(28, inner_w - 42))
    meter = format_meter(ui.progress, bar_w, filled_char="█", empty_char="░")
    mod_fg = FG_CYAN if ui.mod_tag.startswith("1:") else (FG_MATRIX if ui.mod_tag.startswith("0:") else FG_AMBER)
    prog_row = (
        f"{paint('MOD:', FG_SLATE, use_color=use_color)} "
        f"[{paint(meter, FG_CYAN if ui.status_state == 'tx' else FG_MATRIX, use_color=use_color)}] "
        f"{paint(f'{ui.progress * 100:5.1f}%', BOLD, FG_PHOSPHOR, use_color=use_color)} "
        f"{paint(f'[{ui.mod_tag}]', BOLD, mod_fg, use_color=use_color)} "
        f"{paint(printable_text(ui.stage_detail), FG_PHOSPHOR if ui.status_state == 'tx' else FG_MID, use_color=use_color)}"
    )
    out.append(box_row(prog_row, width, bg=BG_VOID, use_color=use_color, ellipsis="…"))

    if ui.large_warning:
        warn_pill = badge("AIRTIME WARN", FG_AMBER, BG_BADGE_WARN, use_color=use_color)
        out.append(
            box_row(
                f"{warn_pill} {paint(ui.large_warning, BOLD, FG_AMBER, use_color=use_color)}",
                width,
                bg=BG_VOID,
                use_color=use_color,
                ellipsis="…",
            )
        )
    elif ui.last_notice:
        out.append(
            box_row(
                f"{paint('NOTE:', FG_CYAN, use_color=use_color)} {paint(printable_text(ui.last_notice), FG_MID, use_color=use_color)}",
                width,
                bg=BG_VOID,
                use_color=use_color,
                ellipsis="…",
            )
        )
    return out


def render_tx_panel_lines(
    ui: TxUiState,
    *,
    cols: int,
    rows: int = 24,
    use_color: bool = True,
) -> list[str]:
    """Compose the fixed-width interactive transmitter dashboard lines."""
    width = max(54, min(124, cols))
    inner_w = width - 4
    compact = width < 68
    baud = 1000.0 / max(1, ui.bit_ms)
    border_fg = FG_CYAN if ui.status_state == "tx" else (FG_CRIMSON if ui.status_state == "err" else FG_SLATE)

    title_str = (
        "◈ SONICSHIELD-TX // LAB"
        if compact
        else (
            "◈ SONICSHIELD-TX // MODULATOR"
            if inner_w < 80
            else "◈ SONICSHIELD-TX // ACOUSTIC LAB MODULATOR"
        )
    )
    title_txt = paint(title_str, BOLD, FG_MATRIX, use_color=use_color)
    if ui.auth_enabled:
        fec_pill = badge(
            f"V3+AUTH #{ui.next_counter}",
            FG_CYAN,
            BG_BADGE_LOCK,
            use_color=use_color,
        )
    else:
        fec_pill = badge(
            "FEC:ON(v2)" if ui.fec else "FEC:OFF(v1)",
            FG_AMBER if ui.fec else FG_SLATE,
            BG_BADGE_WARN if ui.fec else BG_BADGE_IDLE,
            use_color=use_color,
        )
    band_obj = band_from_frequency_mode(ui.mode)
    short_tag = "ULTRA" if band_obj.name == "ultrasonic" else band_obj.name.upper()
    band_short = (
        f"{short_tag} {band_obj.f0 / 1000:.1f}/{band_obj.f1 / 1000:.1f}k"
        if (band_obj.f0 >= 10000 or band_obj.f1 >= 10000 or compact)
        else f"{short_tag} {band_obj.f0:.0f}/{band_obj.f1:.0f}Hz"
    )
    band_pill = badge(
        band_short,
        FG_MATRIX if band_obj.audible else FG_CYAN,
        BG_BADGE_OK if band_obj.audible else BG_BADGE_LOCK,
        use_color=use_color,
    )
    right_pills = fec_pill if compact else f"{band_pill} {fec_pill}"
    gap_w = max(1, inner_w - display_width(title_txt) - display_width(right_pills))
    title_row = f"{title_txt}{' ' * gap_w}{right_pills}"

    aud_tag = "audible" if band_obj.audible else "near-inaudible"
    carrier_row = (
        f"{paint('BAND   :', FG_SLATE, use_color=use_color)} "
        f"{paint(f'{band_obj.name.upper()} ({band_obj.f0:.0f}/{band_obj.f1:.0f} Hz, {aud_tag})', BOLD, FG_CYAN, use_color=use_color)} "
        f"{paint('|', FG_SLATE, use_color=use_color)} "
        f"{paint(f'{baud:.1f}bps ({ui.bit_ms}ms)', FG_MID, use_color=use_color)} "
        f"{paint('|', FG_SLATE, use_color=use_color)} "
        f"{paint(f'VOL:{int(round(ui.volume * 100))}%', FG_MID, use_color=use_color)}"
    )
    audio_row = (
        f"{paint('AUDIO  :', FG_SLATE, use_color=use_color)} "
        f"{paint(f'{ui.backend_label} @ {ui.sample_rate} Hz', FG_PHOSPHOR, use_color=use_color)}"
    )
    if ui.last_wav_path:
        audio_row += f"  {paint('|', FG_SLATE, use_color=use_color)} {paint(f'WAV:{ui.last_wav_path}', FG_MATRIX, use_color=use_color)}"

    frame_prefix = paint("FRAME  : ", FG_SLATE, use_color=use_color)
    proto_ver = (
        3
        if (ui.auth_enabled or ui.last_proto_version == 3)
        else (2 if (ui.fec or ui.last_crc_bits == 16 or ui.last_proto_version == 2) else 1)
    )
    frame_tokens = format_frame_strip_parts(
        ui.last_bytes,
        fec=ui.fec,
        checksum=ui.last_checksum,
        parity_len=ui.last_parity_len,
        use_color=use_color,
        proto_version=proto_ver if ui.last_bytes > 0 or ui.auth_enabled else None,
        counter=ui.last_counter if ui.last_counter is not None else (ui.next_counter if ui.auth_enabled else None),
        is_multiframe=ui.last_is_multiframe,
    )
    frame_rows_inner = _join_wrapped_tokens(
        frame_prefix,
        frame_tokens,
        " | ",
        inner_w,
        cont_indent="         ",
        use_color=use_color,
    )

    cmd_list = [":band", ":audible", ":mid", ":high", ":profile", ":fec [on|off]", ":cal", ":status", ":clear", ":help", ":quit"]
    cmd_tokens = [paint(c, FG_AMBER, use_color=use_color) for c in cmd_list]
    cmd_prefix = paint("CMDS   : ", FG_SLATE, use_color=use_color)
    cmd_rows_inner = _join_wrapped_tokens(
        cmd_prefix,
        cmd_tokens,
        "  ",
        inner_w,
        cont_indent="         ",
        use_color=use_color,
    )

    lines = [
        box_top(width, border_fg=border_fg, use_color=use_color),
        box_row(title_row, width, border_fg=border_fg, use_color=use_color, ellipsis="…"),
        box_rule("", width, border_fg=border_fg, use_color=use_color),
        box_row(carrier_row, width, border_fg=border_fg, use_color=use_color, ellipsis="…"),
        box_row(audio_row, width, border_fg=border_fg, use_color=use_color, ellipsis="…"),
        *[box_row(fr, width, border_fg=border_fg, use_color=use_color, ellipsis="…") for fr in frame_rows_inner],
        *[box_row(cr, width, border_fg=border_fg, use_color=use_color, ellipsis="…") for cr in cmd_rows_inner],
        box_rule("TRANSMITTER STATUS", width, border_fg=border_fg, title_fg=FG_CYAN, use_color=use_color),
        *render_tx_status_lines(ui, width, use_color=use_color),
    ]

    log_budget = max(1, min(3, rows - len(lines) - 4))
    lines.append(box_rule("SENT LOG (LAST 3)", width, border_fg=border_fg, title_fg=FG_CYAN, use_color=use_color))
    if not ui.sent_log:
        lines.append(
            box_row(
                paint("(No frames transmitted yet this session)", FG_SLATE, use_color=use_color),
                width,
                border_fg=border_fg,
                use_color=use_color,
            )
        )
    else:
        for ts, mode_tag, proto_tag, dur, text in list(ui.sent_log)[:log_budget]:
            safe_txt = printable_text(text)
            entry = (
                f"{paint(ts, FG_SLATE, use_color=use_color)} "
                f"{paint(f'[{mode_tag:<7}]', BOLD, FG_CYAN, use_color=use_color)} "
                f"{paint(f'{proto_tag:<7}', FG_AMBER if 'FEC' in proto_tag else FG_MATRIX, use_color=use_color)} "
                f"{paint(f'{dur:5.2f}s', FG_MID, use_color=use_color)} "
                f"{paint('▸ ' + safe_txt, FG_PHOSPHOR, use_color=use_color)}"
            )
            lines.append(box_row(entry, width, border_fg=border_fg, use_color=use_color, ellipsis="…"))

    lines.append(box_bot(width, border_fg=border_fg, use_color=use_color))
    return lines[:max(1, rows - 1)]


def render_tx_banner(
    mode: FrequencyMode,
    args: argparse.Namespace,
    player_cmd: list[str] | None,
    *,
    use_color: bool,
    cols: int | None = None,
) -> str:
    """Build single-panel banner string (backward-compatible helper for interactive TX & tests)."""
    term_cols = cols if cols is not None else shutil.get_terminal_size((84, 24)).columns
    backend_name = Path(player_cmd[0]).name if player_cmd else "OFFLINE-WAV"
    ui = TxUiState(
        mode=mode,
        bit_ms=args.bit_ms,
        sample_rate=args.sample_rate,
        volume=args.volume,
        fec=bool(getattr(args, "fec", False)),
        backend_label=backend_name,
    )
    return "\n".join(render_tx_panel_lines(ui, cols=term_cols, rows=24, use_color=use_color))


class _TxLiveConsole:
    """In-place cursor-home redraw manager for interactive TTY transmitter sessions."""

    def __init__(self, use_color: bool, *, interactive_tty: bool) -> None:
        self.use_color = use_color
        self.interactive_tty = interactive_tty

    def draw(self, ui: TxUiState) -> None:
        if not self.interactive_tty:
            return
        cols, rows = shutil.get_terminal_size((84, 24))
        lines = render_tx_panel_lines(ui, cols=cols, rows=max(14, rows - 3), use_color=self.use_color)
        frame = "\x1b[H" + "\n".join(ln + "\x1b[K" for ln in lines) + "\x1b[J\n"
        sys.stdout.write(frame)
        sys.stdout.flush()


# ---------------------------------------------------------------------------
# Playback & Synthesis Helpers
# ---------------------------------------------------------------------------


def play_wav_with_progress(
    wav_path: Path,
    player_cmd: list[str] | PlaybackBackend,
    payload_text: str | None,
    total_sec: float,
    *,
    mode: FrequencyMode,
    sample_rate: int,
    warmup_ms: int,
    bit_ms: int,
    payload_bytes: bytes | None = None,
    frame_bits: list[int] | None = None,
    checksum: int | None = None,
    use_color: bool,
    fec: bool = False,
    ui: TxUiState | None = None,
    live_console: _TxLiveConsole | None = None,
) -> None:
    """Play a WAV file and animate synchronized FSK modulator telemetry."""
    bit_samples, _, _ = compute_timing(sample_rate, bit_ms)
    warmup_sec = round(sample_rate * warmup_ms / 1000.0) / float(sample_rate)
    bit_sec = bit_samples / float(sample_rate)

    if isinstance(player_cmd, list):
        from sonicshield_lab.audio.backends import SubprocessPlaybackBackend

        backend: PlaybackBackend = SubprocessPlaybackBackend(Path(player_cmd[0]).name, player_cmd)
    else:
        backend = player_cmd

    def on_progress(elapsed: float) -> None:
        frac = min(1.0, elapsed / max(0.1, total_sec))
        phase_txt, mod_txt, live_tail = _describe_tx_phase(
            elapsed,
            warmup_sec=warmup_sec,
            bit_sec=bit_sec,
            mode=mode,
            payload_text=payload_text,
            payload_bytes=payload_bytes,
            frame_bits=frame_bits,
            checksum=checksum,
            total_sec=total_sec,
            fec=fec,
        )
        if ui is not None and live_console is not None and live_console.interactive_tty:
            ui.tick += 1
            ui.status_state = "tx"
            ui.phase_badge = phase_txt
            ui.mod_tag = mod_txt
            ui.stage_detail = live_tail
            ui.progress = frac
            ui.elapsed_sec = elapsed
            ui.total_sec = total_sec
            live_console.draw(ui)
            return

        if not sys.stdout.isatty():
            return

        cols = shutil.get_terminal_size((84, 24)).columns
        bar_w = max(8, min(20, cols - 58))
        meter = format_meter(frac, bar_w, filled_char="█", empty_char="░")
        mod_fg = FG_CYAN if mod_txt.startswith("1:") else (FG_MATRIX if mod_txt.startswith("0:") else FG_AMBER)
        rem = max(0.0, total_sec - elapsed)
        line = (
            f"  {paint('TX', BOLD, FG_CYAN, use_color=use_color)} "
            f"[{paint(meter, FG_MATRIX, use_color=use_color)}] "
            f"{paint(f'{frac * 100:5.1f}%', BOLD, FG_PHOSPHOR, use_color=use_color)} "
            f"{paint(f'{rem:4.1f}s', FG_SLATE, use_color=use_color)} "
            f"{paint(f'[{mod_txt}]', BOLD, mod_fg, use_color=use_color)} "
            f"{paint(phase_txt, FG_AMBER, use_color=use_color)} "
            f"{paint(live_tail, FG_PHOSPHOR, use_color=use_color)}"
        )
        sys.stdout.write(f"\r{clip_ansi(line, max(12, cols - 1))}\x1b[K")
        sys.stdout.flush()

    backend.play_wav(wav_path, sample_rate=sample_rate, progress_cb=on_progress)

    if ui is not None and live_console is not None and live_console.interactive_tty:
        ui.progress = 1.0
        ui.elapsed_sec = total_sec
        ui.status_state = "done"
        ui.phase_badge = "DONE"
        ui.stage_detail = (
            f"SENT: {printable_text(payload_text)}"
            if payload_text is not None
            else "CALIBRATION SWEEP COMPLETE"
        )
        live_console.draw(ui)
    elif sys.stdout.isatty():
        cols = shutil.get_terminal_size((84, 24)).columns
        bar_w = max(8, min(20, cols - 58))
        done_meter = format_meter(1.0, bar_w, filled_char="█", empty_char="░")
        if payload_text is not None and checksum is not None:
            crc_tag = f"CRC-16: 0x{checksum:04X}" if fec else f"CRC-8: 0x{checksum:02X}"
            tail = f"SENT: {printable_text(payload_text)} ({crc_tag})"
        else:
            tail = payload_text if payload_text is not None else "CALIBRATION COMPLETE"
        done_badge = badge("TX DONE", FG_MATRIX, BG_BADGE_OK, use_color=use_color)
        done_line = (
            f"  {done_badge} [{paint(done_meter, FG_MATRIX, use_color=use_color)}] "
            f"{paint('100.0%', BOLD, FG_MATRIX, use_color=use_color)}  "
            f"{paint(tail, BOLD, FG_PHOSPHOR, use_color=use_color)}"
        )
        sys.stdout.write(f"\r{clip_ansi(done_line, max(12, cols - 1))}\x1b[K\n")
        sys.stdout.flush()


def transmit_once(
    payload_text: str | None,
    mode: FrequencyMode,
    args: argparse.Namespace,
    player: list[str] | PlaybackBackend | None,
    *,
    use_color: bool,
    delay_sec: int | None = None,
    force_numbered_wav: bool = False,
    ui: TxUiState | None = None,
    live_console: _TxLiveConsole | None = None,
    frame_spec: EncodedFrameSpec | None = None,
) -> float:
    """Synthesize and optionally save/play one FSK burst or calibration sweep; return duration (s)."""
    warmup_ms = WARMUP_MS
    effective_delay = args.delay if delay_sec is None else delay_sec
    payload_bytes: bytes | None = None
    frame_bits: list[int] | None = None
    checksum: int | None = None
    parity_len = 0
    is_fec = bool(getattr(args, "fec", False))
    proto_ver = 1
    is_multiframe = False
    tx_counter: int | None = None
    tx_band = band_from_frequency_mode(mode)
    announce = format_tx_announcement(tx_band)

    if not (live_console and live_console.interactive_tty):
        print(
            paint(announce, BOLD, FG_CYAN if not tx_band.audible else FG_MATRIX, use_color=use_color),
            flush=True,
        )

    if payload_text is None:
        samples = synthesize_calibration_samples(
            mode,
            sample_rate=args.sample_rate,
            tone_ms=1500,
            volume=args.volume,
        )
        duration_sec = samples.size / float(args.sample_rate)
        if ui is not None:
            ui.total_sec = duration_sec
            ui.last_est_sec = duration_sec
            ui.stage_detail = f"Calibration sweep f0={mode.f0:.0f} Hz -> f1={mode.f1:.0f} Hz"
        elif not (live_console and live_console.interactive_tty):
            print(
                f"{paint('┌─[', FG_SLATE, use_color=use_color)}"
                f"{paint(f'CALIBRATION // {mode.label}', BOLD, FG_CYAN, use_color=use_color)}"
                f"{paint(']', FG_SLATE, use_color=use_color)}"
            )
            print(
                f"{paint('│ SWEEP   :', FG_SLATE, use_color=use_color)} "
                f"{paint(f'f0={mode.f0:.0f} Hz', FG_MATRIX, use_color=use_color)} -> "
                f"{paint(f'f1={mode.f1:.0f} Hz', FG_CYAN, use_color=use_color)} | "
                f"{paint(f'{duration_sec:.2f}s', FG_MID, use_color=use_color)}"
            )
    else:
        auth_key = getattr(args, "_resolved_auth_key", None)
        if auth_key is None and (getattr(args, "key", None) is not None or getattr(args, "key_file", None) is not None):
            auth_key = resolve_auth_key(args)
        if frame_spec is not None:
            spec = frame_spec
        elif auth_key is not None:
            spec = build_tx_frame_specs(
                payload_text,
                fec=True,
                auth_key=auth_key,
                start_counter=int(getattr(args, "_tx_counter", 1)),
            )[0]
        else:
            payload_bytes = payload_text.encode("utf-8")
            max_len = FEC_MAX_PAYLOAD if is_fec else 255
            if not 1 <= len(payload_bytes) <= max_len:
                raise ValueError(f"Message must be 1..{max_len} UTF-8 bytes (got {len(payload_bytes)})")
            spec = EncodedFrameSpec(
                bits=encode_frame_fec(payload_bytes) if is_fec else encode_frame(payload_bytes),
                chunk_payload=payload_bytes,
                frame_version=2 if is_fec else 1,
            )

        payload_bytes = spec.chunk_payload
        frame_bits = spec.bits
        proto_ver = spec.frame_version
        is_multiframe = spec.is_multiframe
        tx_counter = spec.counter if proto_ver == 3 else None
        is_fec_frame = proto_ver in (2, 3)

        samples = synthesize_fsk_samples(
            b"",
            mode,
            sample_rate=args.sample_rate,
            bit_ms=args.bit_ms,
            warmup_ms=warmup_ms,
            volume=args.volume,
            fec=is_fec_frame,
            frame_bits=frame_bits,
        )
        duration_sec = samples.size / float(args.sample_rate)
        if is_fec_frame:
            inner_len = bits_to_byte(frame_bits[24:32])
            crc_off = (6 + inner_len) * 8
            checksum = (bits_to_byte(frame_bits[crc_off : crc_off + 8]) << 8) | bits_to_byte(
                frame_bits[crc_off + 8 : crc_off + 16]
            )
            parity_len = fec_parity_len(inner_len)
            if proto_ver == 3:
                args._tx_counter = int(getattr(args, "_tx_counter", 1)) + 1
        else:
            checksum = bits_to_byte(frame_bits[-8:])
            parity_len = 0

        if ui is not None:
            ui.last_payload = payload_text
            ui.last_bytes = len(payload_bytes)
            ui.last_checksum = checksum
            ui.last_crc_bits = 16 if is_fec_frame else 8
            ui.last_parity_len = parity_len
            ui.last_proto_version = proto_ver
            ui.last_is_multiframe = is_multiframe
            ui.last_counter = tx_counter
            if hasattr(args, "_tx_counter"):
                ui.next_counter = int(args._tx_counter)
            ui.total_sec = duration_sec
            ui.last_est_sec = duration_sec
            ui.last_error = ""
            ui.large_warning = large_message_warning(duration_sec, bit_ms=args.bit_ms)
        else:
            warn_msg = large_message_warning(duration_sec, bit_ms=args.bit_ms)
            if warn_msg:
                print(paint(f"[WARN] {warn_msg}", BOLD, FG_AMBER, use_color=use_color))
            if proto_ver == 3:
                crc_desc = f"v3+AUTH #{tx_counter} | CRC-16: 0x{checksum:04X}"
            elif is_multiframe:
                crc_desc = f"v2-MF {spec.chunk_index + 1}/{spec.chunk_total} | CRC-16: 0x{checksum:04X}"
            elif is_fec_frame:
                crc_desc = f"CRC-16: 0x{checksum:04X} (+RS {parity_len}B)"
            else:
                crc_desc = f"CRC-8: 0x{checksum:02X}"
            print(
                f"{paint('┌─[', FG_SLATE, use_color=use_color)}"
                f"{paint(f'TX LAB // {mode.label}', BOLD, FG_CYAN, use_color=use_color)}"
                f"{paint(']', FG_SLATE, use_color=use_color)}"
            )
            print(
                f"{paint('│ PAYLOAD :', FG_SLATE, use_color=use_color)} "
                f"{paint(repr(payload_text), BOLD, FG_PHOSPHOR, use_color=use_color)} "
                f"{paint(f'({len(payload_bytes)}B) | {crc_desc} | {1000.0 / args.bit_ms:.1f} bps | {duration_sec:.2f}s', FG_MID, use_color=use_color)}"
            )
            tokens = format_frame_strip_parts(
                len(payload_bytes),
                fec=is_fec_frame,
                checksum=checksum,
                parity_len=parity_len,
                use_color=use_color,
                proto_version=proto_ver,
                counter=tx_counter,
                is_multiframe=is_multiframe,
            )
            for ln in _join_wrapped_tokens(
                paint("│ FRAME   : ", FG_SLATE, use_color=use_color),
                tokens,
                " | ",
                76,
                cont_indent=paint("│           ", FG_SLATE, use_color=use_color),
                use_color=use_color,
            ):
                print(ln)

    if effective_delay > 0 and not args.no_play:
        for sec in range(effective_delay, 0, -1):
            if ui is not None and live_console is not None and live_console.interactive_tty:
                ui.status_state = "tx"
                ui.phase_badge = f"ARM T-{sec:02d}s"
                live_console.draw(ui)
            else:
                print(paint(f"│ [ARMING] T-{sec:02d}s...", BOLD, FG_AMBER, use_color=use_color), end="\r", flush=True)
            time.sleep(1.0)
        if sys.stdout.isatty() and not (live_console and live_console.interactive_tty):
            sys.stdout.write("\x1b[K")

    wav_path = next_wav_path(args, force_numbered=force_numbered_wav)
    if wav_path is not None:
        write_wav(wav_path, samples, sample_rate=args.sample_rate)
        if ui is not None:
            ui.last_wav_path = str(wav_path)
        else:
            print(f"{paint('│ WAV_OUT :', FG_SLATE, use_color=use_color)} {paint(str(wav_path), FG_MATRIX, use_color=use_color)}")

    if args.no_play:
        if ui is not None:
            ui.status_state = "done"
            ui.progress = 1.0
            ui.stage_detail = f"WAV written ({duration_sec:.2f}s, --no-play)"
        else:
            print(paint("└─[QUEUED / NO-PLAY]", FG_SLATE, use_color=use_color))
        return duration_sec

    assert player is not None
    if wav_path is not None:
        play_wav_with_progress(
            wav_path,
            player,
            payload_text,
            duration_sec,
            mode=mode,
            sample_rate=args.sample_rate,
            warmup_ms=warmup_ms,
            bit_ms=args.bit_ms,
            payload_bytes=payload_bytes,
            frame_bits=frame_bits,
            checksum=checksum,
            use_color=use_color,
            fec=is_fec,
            ui=ui,
            live_console=live_console,
        )
        return duration_sec

    with tempfile.NamedTemporaryFile(suffix=".wav", prefix="sonicshield_tx_", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        write_wav(tmp_path, samples, sample_rate=args.sample_rate)
        play_wav_with_progress(
            tmp_path,
            player,
            payload_text,
            duration_sec,
            mode=mode,
            sample_rate=args.sample_rate,
            warmup_ms=warmup_ms,
            bit_ms=args.bit_ms,
            payload_bytes=payload_bytes,
            frame_bits=frame_bits,
            checksum=checksum,
            use_color=use_color,
            fec=is_fec,
            ui=ui,
            live_console=live_console,
        )
    finally:
        tmp_path.unlink(missing_ok=True)
    return duration_sec


def transmit_text(
    text: str,
    mode: FrequencyMode,
    args: argparse.Namespace,
    player: list[str] | PlaybackBackend | None,
    *,
    use_color: bool,
    delay_sec: int,
    ui: TxUiState | None = None,
    live_console: _TxLiveConsole | None = None,
) -> int:
    """Transmit a word or sentence of arbitrary length as one or more FSK frames."""
    is_fec = bool(getattr(args, "fec", False))
    auth_key = getattr(args, "_resolved_auth_key", None)
    if auth_key is None and (getattr(args, "key", None) is not None or getattr(args, "key_file", None) is not None):
        auth_key = resolve_auth_key(args)
    start_ctr = int(getattr(args, "_tx_counter", 1))
    specs = build_tx_frame_specs(
        text,
        fec=is_fec,
        auth_key=auth_key,
        start_counter=start_ctr,
    )
    est_total = estimate_message_airtime_sec(
        text,
        bit_ms=args.bit_ms,
        sample_rate=args.sample_rate,
        fec=is_fec,
        auth_key=auth_key,
    )
    if ui is not None:
        ui.last_est_sec = est_total
        ui.large_warning = large_message_warning(est_total, bit_ms=args.bit_ms)

    total_dur = 0.0
    for idx, spec in enumerate(specs):
        chunk_str = spec.chunk_payload.decode("utf-8", errors="replace")
        if len(specs) > 1 and ui is None:
            print(paint(f"[TX] Chunk {idx + 1}/{len(specs)}", BOLD, FG_AMBER, use_color=use_color))
        elif len(specs) > 1 and ui is not None:
            ui.last_notice = f"Sending chunk {idx + 1}/{len(specs)}"
        total_dur += transmit_once(
            chunk_str,
            mode,
            args,
            player,
            use_color=use_color,
            delay_sec=delay_sec if idx == 0 else 0,
            force_numbered_wav=len(specs) > 1,
            ui=ui,
            live_console=live_console,
            frame_spec=spec,
        )
        if idx + 1 < len(specs):
            time.sleep(0.35)

    if ui is not None:
        ui.sent_count += len(specs)
        proto_tag = (
            "V3+AUTH"
            if auth_key is not None
            else ("V2+MF" if (is_fec and len(specs) > 1) else ("V2+FEC" if is_fec else "V1+CRC8"))
        )
        ui.sent_log.appendleft(
            (
                datetime.now().strftime("%H:%M:%S"),
                mode.name.upper(),
                proto_tag,
                total_dur,
                text,
            )
        )
        ui.last_notice = f"Completed {len(specs)} chunk(s) in {total_dur:.2f}s" if len(specs) > 1 else ""
        if live_console is not None:
            live_console.draw(ui)
    return len(specs)


def parse_args(argv: list[str] | None = None, *, cfg: SonicShieldConfig | None = None) -> argparse.Namespace:
    """Parse CLI options for the offline FSK transmitter."""
    known, resolved_cfg = preparse_config(argv, cfg=cfg)
    default_backend = (
        resolved_cfg.tx.playback_backend
        if resolved_cfg.tx.playback_backend in ("auto", "pw-play", "paplay", "aplay", "sounddevice")
        else "auto"
    )

    parser = argparse.ArgumentParser(
        description="SonicShield Lab — Offline Educational Audio FSK Transmitter"
    )
    parser.add_argument("--config", type=Path, default=known.config, help="Path to TOML configuration file")
    parser.add_argument("--verbose", action="store_true", help="Enable structured debug logging to stderr")
    parser.add_argument(
        "message",
        nargs="?",
        default=None,
        help="Word or sentence to transmit (omit to enter live interactive typing mode)",
    )
    add_band_args(parser, allow_auto=False)
    parser.add_argument(
        "--sample-rate",
        type=bounded_arg(int, 8000, 192000, "--sample-rate"),
        default=resolved_cfg.modem.sample_rate,
        help="Sample rate in Hz (default: 48000)",
    )
    add_profile_arg(parser, resolved_cfg)
    add_auth_args(parser, for_tx=True)
    parser.add_argument(
        "--bit-ms",
        type=bounded_arg(int, 20, 500, "--bit-ms"),
        default=None,
        help="Bit duration in ms, 20..500 (default: 50 or --profile default). Use 100 in echoey halls.",
    )
    parser.add_argument(
        "--volume",
        type=bounded_arg(float, 0.01, 1.0, "--volume"),
        default=resolved_cfg.tx.volume,
        help="Output amplitude 0.01..1.0 (default: 0.85)",
    )
    parser.add_argument(
        "--fec",
        action="store_true",
        default=None,
        help="Send error-corrected v2/v2-MF frames (Reed-Solomon + CRC-16) for drop/burst resilience",
    )
    parser.add_argument(
        "--delay",
        type=bounded_arg(int, 0, 3600, "--delay"),
        default=resolved_cfg.tx.delay,
        help="Countdown seconds before playing (default: 0)",
    )
    parser.add_argument(
        "--repeat",
        type=bounded_arg(int, 1, 1000, "--repeat"),
        default=1,
        help="Number of transmissions (default: 1)",
    )
    parser.add_argument(
        "--gap",
        type=bounded_arg(float, 0.0, 3600.0, "--gap"),
        default=resolved_cfg.tx.gap,
        help="Seconds between repeated transmissions (default: 1.5)",
    )
    parser.add_argument("--calibrate", action="store_true", help="Transmit two calibration test tones (f0 then f1)")
    parser.add_argument(
        "--save-wav",
        type=Path,
        default=None,
        help="Write generated audio to a WAV file (numbered name_001.wav when several bursts are sent)",
    )
    parser.add_argument("--no-play", action="store_true", help="Do not play audio (use with --save-wav)")
    parser.add_argument(
        "--backend",
        choices=["auto", "pw-play", "paplay", "aplay", "sounddevice"],
        default=default_backend,
        help="Audio playback backend (default: auto)",
    )
    parser.add_argument("--interactive", action="store_true", help="Interactive typing prompt for live messages")
    parser.add_argument(
        "--no-color",
        action="store_true",
        default=resolved_cfg.ui.no_color,
        help="Disable ANSI color output",
    )
    args = parser.parse_args(argv)
    resolve_profile_args(args, resolved_cfg, include_fec=True)
    bands, legacy_high = resolve_cli_bands(args, resolved_cfg, allow_auto=False, emit_warnings=False)
    resolved_band = bands[0]
    args._resolved_band = resolved_band
    args._legacy_high = legacy_high
    args._band_warnings = collect_band_warnings(resolved_band, sample_rate=args.sample_rate)
    if resolved_band.name == "custom":
        args.band = "custom"
        args.mode = "custom"
        args.f0 = resolved_band.f0
        args.f1 = resolved_band.f1
    else:
        args.band = resolved_band.name
        args.mode = "high" if (legacy_high and resolved_band.name == "ultrasonic") else resolved_band.name
    args._wav_seq = 0
    args._wav_multi = False
    args._tx_counter = int(args.counter)
    args._resolved_auth_key = resolve_auth_key(args)
    return args


def _format_prompt(mode: FrequencyMode, args: argparse.Namespace, *, use_color: bool) -> str:
    if not (use_color and sys.stdin.isatty() and sys.stdout.isatty()):
        return "TX> "
    tag = f"{mode.name.upper()} {mode.f0 / 1000:.1f}/{mode.f1 / 1000:.1f}k | {1000.0 / args.bit_ms:.1f}bps"
    fec_tag = " | FEC" if args.fec else ""
    top = (
        f"{paint('┌─[', FG_SLATE, use_color=True)}"
        f"{paint('LAB@SONICSHIELD', BOLD, FG_MATRIX, use_color=True)}"
        f"{paint(']─[', FG_SLATE, use_color=True)}"
        f"{paint(tag + fec_tag, FG_CYAN, use_color=True)}"
        f"{paint(']', FG_SLATE, use_color=True)}"
    )
    bot = paint("└─▶ ", BOLD, FG_MATRIX, use_color=True)
    return f"{top}\n{bot}"


def _print_help(use_color: bool) -> None:
    commands = [
        (":band <name>", "Switch carrier band (audible|normal|mid|ultrasonic|high) & clear --f0/--f1"),
        (":audible / :mid", "Switch to Audible (1.8/2.6 kHz) or Mid (7.2/8.1 kHz) band"),
        (":ultrasonic / :high", "Switch to Ultrasonic stage (16.2 / 17.2 kHz)"),
        (":fec [on|off]", "Toggle or set Reed-Solomon v2 FEC + CRC-16 mode"),
        (":cal", "Transmit 2-tone f0/f1 calibration sweep for mic check"),
        (":status", "Show mode, bit rate, FEC state, volume, backend, and last duration"),
        (":clear", "Clear recent transmitted log and redraw dashboard"),
        (":quit", "Exit SonicShield Lab transmitter session"),
    ]
    print(paint("┌─[OPERATOR COMMAND MATRIX]", BOLD, FG_CYAN, use_color=use_color))
    for cmd, desc in commands:
        print(
            f"{paint('│', FG_SLATE, use_color=use_color)} "
            f"{paint(f'{cmd:<15}', BOLD, FG_AMBER, use_color=use_color)} "
            f"{paint(desc, FG_MID, use_color=use_color)}"
        )
    print(paint("└─ Any other text is framed cleanly and transmitted over sound.", FG_SLATE, use_color=use_color))


def run_interactive_loop(
    mode: FrequencyMode,
    args: argparse.Namespace,
    player: list[str] | PlaybackBackend | None,
    *,
    use_color: bool,
) -> int:
    """Prompt operator to type messages and transmit each over FSK without session crashes."""
    args._wav_multi = True
    backend_label = (
        player.display_label
        if (player is not None and not isinstance(player, list))
        else (Path(player[0]).name if isinstance(player, list) and player else "OFFLINE-WAV")
    )
    ui = TxUiState(
        mode=mode,
        bit_ms=args.bit_ms,
        sample_rate=args.sample_rate,
        volume=args.volume,
        fec=bool(args.fec),
        backend_label=backend_label,
        auth_enabled=getattr(args, "_resolved_auth_key", None) is not None,
        next_counter=int(getattr(args, "_tx_counter", 1)),
    )
    interactive_tty = sys.stdout.isatty() and sys.stdin.isatty()
    live_console = _TxLiveConsole(use_color, interactive_tty=interactive_tty)

    if interactive_tty:
        sys.stdout.write("\x1b[2J\x1b[H")
        sys.stdout.flush()
        live_console.draw(ui)
    else:
        print(render_tx_banner(mode, args, player if isinstance(player, list) else None, use_color=use_color))

    while True:
        try:
            line = input(_format_prompt(mode, args, use_color=use_color)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            print(paint(f"[SESSION CLOSED] Frames dispatched: {ui.sent_count}", FG_SLATE, use_color=use_color))
            return 0
        if not line:
            continue
        if line in (":quit", ":q", ":exit"):
            print(paint(f"[SESSION CLOSED] Frames dispatched: {ui.sent_count}", FG_SLATE, use_color=use_color))
            return 0
        if line == ":help":
            if interactive_tty:
                ui.last_notice = "CMDS: :audible | :high | :profile <name> | :fec [on|off] | :cal | :status | :clear | :quit"
                live_console.draw(ui)
            else:
                _print_help(use_color)
            continue
        if line == ":clear":
            ui.sent_log.clear()
            ui.last_error = ""
            ui.last_notice = "Session log cleared."
            ui.status_state = "ready"
            if interactive_tty:
                sys.stdout.write("\x1b[2J\x1b[H")
                sys.stdout.flush()
                live_console.draw(ui)
            else:
                print("\n".join(render_tx_panel_lines(ui, cols=84, rows=24, use_color=use_color)))
            continue
        if line == ":status":
            est_txt = f"{ui.last_est_sec:.2f}s" if ui.last_est_sec is not None else "n/a"
            status_line = (
                f"{mode.label} | {1000.0 / args.bit_ms:.1f} bps | "
                f"FEC={'ON' if args.fec else 'OFF'} | PSK={'ON' if ui.auth_enabled else 'OFF'} | "
                f"vol={args.volume:.2f} | backend={backend_label} | last_dur={est_txt} | sent={ui.sent_count}"
            )
            if interactive_tty:
                ui.last_notice = status_line
                live_console.draw(ui)
            else:
                print(f"{paint('[STATUS]', BOLD, FG_CYAN, use_color=use_color)} {status_line}")
            continue
        try:
            if line in (":audible", ":normal", ":mid", ":ultrasonic", ":high") or line == ":band" or line.startswith(":band "):
                if line.startswith(":band"):
                    req = line[5:].strip().lower()
                    if not req or req == "auto":
                        raise ValueError("Usage: :band <audible|normal|mid|ultrasonic|high>")
                    args.band = req
                    args.mode = None
                    legacy_flag = False
                elif line == ":high":
                    args.band = None
                    args.mode = "high"
                    legacy_flag = True
                else:
                    args.band = line[1:]
                    args.mode = None
                    legacy_flag = False
                cleared = args.f0 is not None or args.f1 is not None
                if cleared:
                    args.f0 = args.f1 = None
                args._resolved_band = None
                args._legacy_high = legacy_flag
                mode = build_mode(args)
                sw_band = band_from_frequency_mode(mode)
                args.band = sw_band.name
                args.mode = "high" if (legacy_flag and sw_band.name == "ultrasonic") else sw_band.name
                args._resolved_band = sw_band
                ui.mode = mode
                ui.status_state = "ready"
                ui.last_error = ""
                ui.last_notice = (
                    f"Switched to {mode.label}" + (" (custom --f0/--f1 cleared)" if cleared else "")
                )
                if interactive_tty:
                    live_console.draw(ui)
                else:
                    is_aud = sw_band.audible
                    mode_badge = badge("BAND", FG_MATRIX if is_aud else FG_CYAN, BG_BADGE_OK if is_aud else BG_BADGE_LOCK, use_color=use_color)
                    print(f"{mode_badge} {paint(ui.last_notice, BOLD, FG_AMBER, use_color=use_color)}")
                continue

            if line == ":profile" or line.startswith(":profile "):
                pname = line[8:].strip().lower()
                if pname not in PROFILE_PRESETS:
                    raise ValueError(f"Usage: :profile <{'|'.join(sorted(PROFILE_PRESETS))}>")
                preset = PROFILE_PRESETS[pname]
                args.profile = pname
                args.bit_ms = preset.bit_ms
                args.fec = preset.fec
                ui.bit_ms = preset.bit_ms
                ui.fec = preset.fec
                ui.last_error = ""
                ui.last_notice = f"Profile '{pname}': {preset.bit_ms}ms/bit, FEC={'ON' if preset.fec else 'OFF'}"
                if interactive_tty:
                    live_console.draw(ui)
                else:
                    print(paint(f"[PROFILE] {ui.last_notice}", BOLD, FG_CYAN, use_color=use_color))
                continue

            if line == ":fec" or line.startswith(":fec "):
                arg = line[4:].strip().lower()
                if not arg:
                    args.fec = not args.fec
                elif arg in ("on", "1", "yes", "true"):
                    args.fec = True
                elif arg in ("off", "0", "no", "false"):
                    args.fec = False
                else:
                    raise ValueError(f"Usage: :fec [on|off] (got {arg!r})")
                ui.fec = args.fec
                ui.last_error = ""
                ui.last_notice = f"FEC {'ON (RS + CRC-16)' if args.fec else 'OFF (CRC-8)'}"
                if interactive_tty:
                    live_console.draw(ui)
                else:
                    print(paint(f"[FEC] {ui.last_notice}", BOLD, FG_AMBER, use_color=use_color))
                continue

            if line == ":cal":
                transmit_once(
                    None,
                    mode,
                    args,
                    player,
                    use_color=use_color,
                    delay_sec=0,
                    ui=ui if interactive_tty else None,
                    live_console=live_console if interactive_tty else None,
                )
                if interactive_tty:
                    ui.status_state = "ready"
                    live_console.draw(ui)
                continue

            auth_key = getattr(args, "_resolved_auth_key", None)
            if not interactive_tty:
                est = estimate_message_airtime_sec(
                    line, bit_ms=args.bit_ms, sample_rate=args.sample_rate, fec=args.fec, auth_key=auth_key
                )
                warn_msg = large_message_warning(est, bit_ms=args.bit_ms)
                if warn_msg:
                    print(paint(f"[WARN] {warn_msg}", BOLD, FG_AMBER, use_color=use_color))

            n_sent = transmit_text(
                line,
                mode,
                args,
                player,
                use_color=use_color,
                delay_sec=args.delay,
                ui=ui if interactive_tty else None,
                live_console=live_console if interactive_tty else None,
            )
            if not interactive_tty:
                ui.sent_count += n_sent
                ui.last_est_sec = est
            else:
                ui.status_state = "done"
                live_console.draw(ui)
        except (ValueError, AudioBackendError, RuntimeError, OSError) as exc:
            # Never crash a live classroom/stage session on one bad input or audio hiccup.
            if interactive_tty:
                ui.status_state = "err"
                ui.last_error = str(exc)
                live_console.draw(ui)
            else:
                print(paint(f"error: {exc}", BOLD, FG_CRIMSON, use_color=use_color))


def _run(args: argparse.Namespace, use_color: bool) -> int:
    for warn_msg in getattr(args, "_band_warnings", ()):
        print(paint(f"[WARN] {warn_msg}", BOLD, FG_AMBER, use_color=use_color), file=sys.stderr)
    mode = build_mode(args)
    player: PlaybackBackend | None = None if args.no_play else resolve_playback_backend(args.backend)

    if args.calibrate:
        transmit_once(None, mode, args, player, use_color=use_color)
        return 0

    if args.interactive or (args.message is None and sys.stdin.isatty()):
        return run_interactive_loop(mode, args, player, use_color=use_color)

    if args.message is None:
        args._wav_multi = True
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if line:
                transmit_text(line, mode, args, player, use_color=use_color, delay_sec=args.delay)
                time.sleep(0.35)
        return 0

    args._wav_multi = args.repeat > 1
    for idx in range(args.repeat):
        if idx > 0 and args.gap > 0:
            time.sleep(args.gap)
        transmit_text(args.message, mode, args, player, use_color=use_color, delay_sec=args.delay)
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass
    try:
        args = parse_args(argv)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(verbose=args.verbose)
    use_color = (not args.no_color) and sys.stdout.isatty()
    try:
        return _run(args, use_color)
    except KeyboardInterrupt:
        print()
        return 130
    except (ValueError, AudioBackendError, RuntimeError, OSError) as exc:
        print(paint(f"error: {exc}", BOLD, FG_CRIMSON, use_color=use_color), file=sys.stderr)
        return 2
