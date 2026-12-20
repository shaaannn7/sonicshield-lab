#!/usr/bin/env python3
"""SonicShield Lab — Defensive acoustic FSK anomaly detector, JSONL logger, and alert HUD."""

from __future__ import annotations

import argparse
import http.client
import json
import logging
import shutil
import sys
import time
import urllib.parse
from collections import deque
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

import numpy as np

from sonicshield_lab.audio.backends import (
    AudioBackendError,
    CaptureStream,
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
from sonicshield_lab.cli.rx import LiveCapture
from sonicshield_lab.config import SonicShieldConfig
from sonicshield_lab.core.bands import (
    BAND_PRESETS,
    Band,
    collect_band_warnings,
    resolve_band,
    resolve_rx_bands,
)
from sonicshield_lab.core.detector import (
    DEFAULT_SCAN_BANDS,
    AcousticMonitor,
    BandScanSpec,
    BandScanStatus,
    MonitorAlert,
)
from sonicshield_lab.core.modem import read_wav
from sonicshield_lab.logging_config import configure_logging
from sonicshield_lab.tui.ui_kit import (
    BG_BADGE_ERR,
    BG_BADGE_IDLE,
    BG_BADGE_LOCK,
    BG_BADGE_OK,
    BG_BADGE_WARN,
    BG_BANNER_ERR,
    BG_BANNER_IDLE,
    BG_VOID,
    BOLD,
    FG_AMBER,
    FG_CRIMSON,
    FG_CYAN,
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
    box_top,
    clip_ansi,
    display_width,
    format_color_spectrum,
    format_uptime,
    paint,
    printable_text,
    tone_marker_columns,
)

logger = logging.getLogger(__name__)

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
ALERT_HOLD_SEC = 8.0


def validate_webhook_url(url: str, *, allow_remote: bool = False) -> urllib.parse.SplitResult:
    """Validate optional webhook URL, restricting to local loopback unless opted in."""
    parsed = urllib.parse.urlsplit(url.strip())
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(f"Webhook URL scheme must be http or https (got {parsed.scheme!r})")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("Webhook URL must include a host")
    is_local = host in _LOOPBACK_HOSTS or host.endswith(".localhost")
    if not allow_remote and not is_local:
        raise ValueError(
            f"Refusing non-local webhook host {host!r} without --allow-remote-webhook "
            "(local-only by default)"
        )
    return parsed


def post_webhook_alert(
    parsed: urllib.parse.SplitResult,
    alert: MonitorAlert,
    *,
    timeout_sec: float = 1.5,
) -> bool:
    """POST one JSON alert payload synchronously to the validated HTTP(S) endpoint."""
    body = (json.dumps(alert.to_dict(), ensure_ascii=False) + "\n").encode("utf-8")
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}

    conn: http.client.HTTPConnection | None = None
    try:
        if parsed.scheme.lower() == "https":
            conn = http.client.HTTPSConnection(host, port=port, timeout=timeout_sec)
        else:
            conn = http.client.HTTPConnection(host, port=port, timeout=timeout_sec)
        conn.request("POST", path, body=body, headers=headers)
        resp = conn.getresponse()
        resp.read()
        return 200 <= resp.status < 300
    except OSError as exc:
        logger.warning("Webhook delivery to %s failed: %s", parsed.geturl(), exc)
        return False
    finally:
        if conn is not None:
            conn.close()


@dataclass
class MonitorUiState:
    """Mutable defensive monitor state rendered by the live terminal HUD."""

    scan_label: str = "AUDIBLE + MID + ULTRASONIC"
    focus_band: str = "all"
    band_header_label: str = "AUTO [AUD/MID/ULT]"
    focus_tones: tuple[float, float] | None = None
    custom_band: Band | None = None
    decode_enabled: bool = True
    auth_enabled: bool = False
    log_path_label: str = ""
    webhook_label: str = "OFF"
    alert_count: int = 0
    webhook_errors: int = 0
    frame_tick: int = 0
    started_at: float = field(default_factory=time.monotonic)
    last_alert: MonitorAlert | None = None
    alert_hold_until: float = 0.0
    history: deque[MonitorAlert] = field(default_factory=lambda: deque(maxlen=6))


MONITOR_CYCLE_ORDER: tuple[str, ...] = ("all", "audible", "mid", "ultrasonic")


def next_monitor_band_key(current: str, *, has_custom: bool = False) -> str:
    """Advance live monitor focus band through all/presets (plus custom if active)."""
    order = list(MONITOR_CYCLE_ORDER)
    if has_custom:
        order.append("custom")
    norm = current.strip().lower()
    if norm == "auto":
        norm = "all"
    elif norm == "high":
        norm = "ultrasonic"
    elif norm == "normal":
        norm = "audible"
    if norm not in order:
        return order[0]
    return order[(order.index(norm) + 1) % len(order)]


def format_monitor_band_header(key: str, *, custom_band: Band | None = None) -> str:
    """Return compact header band + tone description for monitor HUD."""
    norm = key.strip().lower()
    if norm in ("all", "auto"):
        return "AUTO [AUD/MID/ULT]"
    if norm == "custom" and custom_band is not None:
        return f"CUSTOM {custom_band.f0:.0f}/{custom_band.f1:.0f}Hz"
    b = BAND_PRESETS.get(norm)
    if b is not None:
        if b.f0 >= 10000.0 or b.f1 >= 10000.0:
            return f"{b.name.upper()} {b.f0 / 1000:.1f}/{b.f1 / 1000:.1f}k"
        return f"{b.name.upper()} {b.f0:.0f}/{b.f1:.0f}Hz"
    return norm.upper()


SCAN_BAND_BY_NAME: dict[str, BandScanSpec] = {spec.name: spec for spec in DEFAULT_SCAN_BANDS}


def _scan_bands_for_tones(f0: float, f1: float) -> tuple[BandScanSpec, ...]:
    lo = min(f0, f1)
    hi = max(f0, f1)
    matched = tuple(
        spec
        for spec in DEFAULT_SCAN_BANDS
        if (spec.low_hz <= lo <= spec.high_hz) or (spec.low_hz <= hi <= spec.high_hz)
    )
    return matched if matched else DEFAULT_SCAN_BANDS


def cycle_monitor_band(ui: MonitorUiState, monitor: AcousticMonitor) -> str:
    """Cycle live monitor band focus ('b' key) cleanly without stopping capture."""
    nxt = next_monitor_band_key(ui.focus_band, has_custom=ui.custom_band is not None)
    bit_ms = monitor.decode_bit_ms
    if nxt == "custom" and ui.custom_band is not None:
        scan_bands = _scan_bands_for_tones(ui.custom_band.f0, ui.custom_band.f1)
        decode_modes = [ui.custom_band.to_frequency_mode()]
        ui.focus_tones = (ui.custom_band.f0, ui.custom_band.f1)
    elif nxt == "all":
        scan_bands = DEFAULT_SCAN_BANDS
        decode_modes = [
            b.to_frequency_mode()
            for b in resolve_rx_bands("auto", sample_rate=monitor.sample_rate, bit_ms=bit_ms, emit_warnings=False)
        ]
        ui.focus_tones = None
    else:
        band = resolve_band(nxt, sample_rate=monitor.sample_rate, bit_ms=bit_ms, emit_warnings=False)
        scan_bands = _resolve_scan_bands(nxt)
        decode_modes = [band.to_frequency_mode()]
        ui.focus_tones = (band.f0, band.f1)
    monitor.reconfigure_bands(scan_bands=scan_bands, decode_modes=decode_modes)
    ui.focus_band = nxt
    ui.scan_label = " + ".join(s.name.upper() for s in scan_bands)
    ui.band_header_label = format_monitor_band_header(nxt, custom_band=ui.custom_band)
    return nxt


def record_alerts(
    ui: MonitorUiState,
    alerts: list[MonitorAlert],
    *,
    plain: bool,
    jsonl_fh: TextIO | None = None,
    webhook_parsed: urllib.parse.SplitResult | None = None,
    now: float | None = None,
) -> None:
    """Deliver alerts to HUD state, plain stdout, JSONL log file, and optional webhook."""
    ts_mono = time.monotonic() if now is None else now
    for alert in alerts:
        ui.alert_count += 1
        ui.last_alert = alert
        ui.alert_hold_until = ts_mono + ALERT_HOLD_SEC
        ui.history.appendleft(alert)

        if jsonl_fh is not None:
            jsonl_fh.write(json.dumps(alert.to_dict(), ensure_ascii=False) + "\n")
            jsonl_fh.flush()

        if webhook_parsed is not None:
            ok = post_webhook_alert(webhook_parsed, alert)
            if not ok:
                ui.webhook_errors += 1

        if plain:
            proto_part = f" proto={alert.decoded_protocol}" if alert.decoded_protocol else ""
            auth_part = f" auth={alert.auth_status}" if alert.auth_status else ""
            text_part = f" text={printable_text(alert.decoded_text)!r}" if alert.decoded_text else ""
            print(
                f"[{alert.timestamp_iso}] FSK_ALERT band={alert.band} "
                f"f0={alert.f0_hz:.0f} f1={alert.f1_hz:.0f} "
                f"baud={alert.est_baud:.1f} conf={alert.confidence:.2f} "
                f"snr_db={alert.snr_db:.1f} switches={alert.switches} "
                f"source={alert.source}{proto_part}{auth_part}{text_part}",
                flush=True,
            )


def render_monitor_panel_lines(
    ui: MonitorUiState,
    statuses: list[BandScanStatus],
    *,
    backend_label: str,
    sample_rate: int,
    cols: int,
    rows: int,
    use_color: bool,
    now: float | None = None,
) -> list[str]:
    """Compose fixed-width defensive acoustic monitor HUD lines sized to ``(cols, rows)``."""
    width = max(56, min(132, cols))
    inner_w = width - 4
    compact = width < 68
    cur_ts = time.monotonic() if now is None else now
    alert_active = ui.last_alert is not None and (ui.alert_hold_until == 0.0 or cur_ts <= ui.alert_hold_until)
    border_fg = FG_CRIMSON if alert_active else FG_SLATE

    uptime_str = format_uptime(time.monotonic() - ui.started_at)
    title_l = paint(
        f"◈ MONITOR [{ui.band_header_label}]"
        if compact
        else f"◈ AIRGAP-MONITOR // BAND: {ui.band_header_label}",
        BOLD,
        FG_MATRIX,
        use_color=use_color,
    )
    title_r = paint(f"UP {uptime_str} | ALERTS:{ui.alert_count}", FG_AMBER if ui.alert_count else FG_MID, use_color=use_color)
    gap = max(1, inner_w - display_width(title_l) - display_width(title_r))
    title_row = f"{title_l}{' ' * gap}{title_r}"

    decode_lbl = ("v1+v2+v3[PSK]" if ui.auth_enabled else "v1+v2+v3") if ui.decode_enabled else "GENERIC-ONLY"
    log_lbl = ui.log_path_label or "NONE"
    info_row = (
        f"{paint('MIC:', FG_SLATE, use_color=use_color)} {paint(printable_text(backend_label), FG_CYAN, use_color=use_color)} "
        f"{paint(f'@{sample_rate // 1000}kHz', FG_MID, use_color=use_color)} | "
        f"{paint('MODE:', FG_SLATE, use_color=use_color)} {paint(decode_lbl, FG_PHOSPHOR, use_color=use_color)} | "
        f"{paint('JSONL:', FG_SLATE, use_color=use_color)} {paint(log_lbl, FG_MID, use_color=use_color)} | "
        f"{paint('HOOK:', FG_SLATE, use_color=use_color)} {paint(ui.webhook_label, FG_AMBER if ui.webhook_label != 'OFF' else FG_SLATE, use_color=use_color)}"
    )

    if alert_active and ui.last_alert is not None:
        a = ui.last_alert
        pill = badge("FSK ALERT", FG_CRIMSON, BG_BADGE_ERR, use_color=use_color)
        banner_bg = BG_BANNER_ERR
        head = (
            f"{a.band.upper()} {a.f0_hz:.0f}/{a.f1_hz:.0f}Hz | "
            f"~{a.est_baud:.1f} bps | CONF {a.confidence:.2f} | SNR +{a.snr_db:.1f} dB"
        )
        head_fg = FG_CRIMSON
    else:
        spin = SCAN_FRAMES[ui.frame_tick % len(SCAN_FRAMES)]
        pill = badge(f"{spin} MONITORING", FG_MATRIX, BG_BADGE_OK, use_color=use_color)
        banner_bg = BG_BANNER_IDLE
        head = f"SCANNING {ui.scan_label} FOR NARROWBAND FSK CARRIERS..."
        head_fg = FG_MID

    status_row = f"{pill}  {paint(head, BOLD, head_fg, use_color=use_color)}"
    lines = [
        box_top(width, border_fg=border_fg, use_color=use_color),
        box_row(title_row, width, border_fg=border_fg, use_color=use_color, ellipsis="…"),
        box_row(info_row, width, border_fg=border_fg, use_color=use_color, ellipsis="…"),
        box_rule("", width, border_fg=border_fg, use_color=use_color),
        box_row(status_row, width, border_fg=border_fg, bg=banner_bg, use_color=use_color, ellipsis="…"),
        box_rule("SUB-BAND SPECTRUM SCAN", width, border_fg=border_fg, title_fg=FG_CYAN, use_color=use_color),
    ]

    bar_w = 10 if compact else (22 if inner_w >= 88 else 16)
    for st in statuses:
        b_badge = badge(f"{st.band.upper():<10}", FG_CRIMSON if st.active_pair else FG_CYAN, BG_BADGE_ERR if st.active_pair else BG_BADGE_LOCK if st.snr_db >= 9.0 else BG_BADGE_IDLE, use_color=use_color)
        scan_spec = SCAN_BAND_BY_NAME.get(st.band)
        marker_tones: tuple[float, float] | None = st.active_pair
        if marker_tones is None and ui.focus_tones is not None and scan_spec is not None:
            t0, t1 = ui.focus_tones
            if scan_spec.low_hz <= t0 <= scan_spec.high_hz or scan_spec.low_hz <= t1 <= scan_spec.high_hz:
                marker_tones = (t0, t1)
        if marker_tones is None and st.band in BAND_PRESETS:
            preset_b = BAND_PRESETS[st.band]
            marker_tones = (preset_b.f0, preset_b.f1)
        marker_cols = (
            tone_marker_columns(
                marker_tones[0],
                marker_tones[1],
                vis_low=scan_spec.low_hz,
                vis_high=scan_spec.high_hz,
                width=bar_w,
            )
            if (marker_tones is not None and scan_spec is not None)
            else None
        )
        spec_bar = format_color_spectrum(
            st.spectrum_bins, bar_w, use_color=use_color, marker_cols=marker_cols
        )
        pair_txt = (
            f"FSK {st.active_pair[0]:.0f}/{st.active_pair[1]:.0f}Hz ({st.last_confidence:.2f})"
            if st.active_pair is not None
            else (
                f"MARK {marker_tones[0] / 1000:.1f}/{marker_tones[1] / 1000:.1f}k | PK {st.peak_hz / 1000.0:4.1f}k"
                if (not compact and marker_tones is not None and inner_w >= 72)
                else f"PK {st.peak_hz / 1000.0:4.1f}k"
            )
        )
        pair_fg = FG_CRIMSON if st.active_pair else FG_MID
        row = (
            f"{b_badge} [{spec_bar}] "
            f"{paint(f'+{st.snr_db:4.1f}dB', FG_AMBER if st.snr_db >= 9.0 else FG_SLATE, use_color=use_color)} "
            f"{paint(pair_txt, BOLD if st.active_pair else '', pair_fg, use_color=use_color)}"
        )
        lines.append(box_row(row, width, border_fg=border_fg, bg=BG_VOID, use_color=use_color, ellipsis="…"))

    lines.append(box_rule("DETECTED FSK ALERTS (LAST 6)", width, border_fg=border_fg, title_fg=FG_CYAN, use_color=use_color))
    hist_budget = max(1, min(6, rows - len(lines) - 2))
    if not ui.history:
        lines.append(
            box_row(
                paint("(Clean spectrum — no alternating narrowband FSK detected)", FG_SLATE, use_color=use_color),
                width,
                border_fg=border_fg,
                bg=BG_VOID,
                use_color=use_color,
                ellipsis="…",
            )
        )
    else:
        for alert in list(ui.history)[:hist_budget]:
            src_tag = "PROTO" if alert.decoded_protocol else "FSK"
            tag_bg = BG_BADGE_WARN if alert.auth_status == "REPLAY" else BG_BADGE_ERR
            tag_fg = FG_AMBER if alert.auth_status == "REPLAY" else FG_CRIMSON
            t_badge = badge(alert.auth_status or src_tag, tag_fg, tag_bg, use_color=use_color)
            ts_short = alert.timestamp_iso[11:19] if len(alert.timestamp_iso) >= 19 else alert.timestamp_iso
            dec_part = f" ▸ {printable_text(alert.decoded_text)}" if alert.decoded_text else ""
            row = (
                f"{paint(ts_short, FG_SLATE, use_color=use_color)} "
                f"{t_badge} "
                f"{paint(f'{alert.band:<10}', FG_CYAN, use_color=use_color)} "
                f"{paint(f'{alert.f0_hz:5.0f}/{alert.f1_hz:<5.0f}Hz', FG_PHOSPHOR, use_color=use_color)} "
                f"{paint(f'{alert.est_baud:4.1f}bps c={alert.confidence:.2f}', FG_MID, use_color=use_color)}"
                f"{paint(dec_part, BOLD, FG_AMBER, use_color=use_color)}"
            )
            lines.append(box_row(row, width, border_fg=border_fg, bg=BG_VOID, use_color=use_color, ellipsis="…"))

    lines.append(box_bot(width, border_fg=border_fg, use_color=use_color))
    footer = clip_ansi(
        paint(" [B] CYCLE BAND | [CTRL+C] QUIT | DEFENSIVE MONITOR (LOCAL ONLY) ", FG_SLATE, use_color=use_color),
        max(20, width),
    )
    if len(lines) < rows:
        lines.append(footer)
    return lines[:rows]


class _MonitorHudRenderer:
    """Flicker-free alternate-screen HUD writer for interactive terminal monitoring."""

    def __init__(self, backend_label: str, sample_rate: int, use_color: bool) -> None:
        self.backend_label = backend_label
        self.sample_rate = sample_rate
        self.use_color = use_color
        self._entered = False

    def __enter__(self) -> _MonitorHudRenderer:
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

    def render(self, ui: MonitorUiState, statuses: list[BandScanStatus]) -> None:
        term = shutil.get_terminal_size((100, 30))
        lines = render_monitor_panel_lines(
            ui,
            statuses,
            backend_label=self.backend_label,
            sample_rate=self.sample_rate,
            cols=term.columns,
            rows=term.lines,
            use_color=self.use_color,
        )
        frame = "\x1b[H" + "\n".join(f"{ln}\x1b[K" for ln in lines) + "\x1b[J"
        sys.stdout.write(frame)
        sys.stdout.flush()


def _resolve_scan_bands(scan: str) -> tuple[BandScanSpec, ...]:
    if scan == "audible":
        return tuple(b for b in DEFAULT_SCAN_BANDS if b.name == "audible")
    if scan == "mid":
        return tuple(b for b in DEFAULT_SCAN_BANDS if b.name == "mid")
    if scan == "ultrasonic":
        return tuple(b for b in DEFAULT_SCAN_BANDS if b.name == "ultrasonic")
    return DEFAULT_SCAN_BANDS


def _run_monitor_stream(
    samples_iter: Iterator[np.ndarray],
    monitor: AcousticMonitor,
    ui: MonitorUiState,
    *,
    hud: _MonitorHudRenderer | None,
    plain: bool,
    jsonl_fh: TextIO | None,
    webhook_parsed: urllib.parse.SplitResult | None,
    chunk_delay_sec: float = 0.0,
) -> None:
    last_draw = 0.0
    with NonBlockingKeyReader() as key_reader:
        for chunk in samples_iter:
            ui.frame_tick += 1
            if hud is not None and key_reader.poll_key() == "b":
                cycle_monitor_band(ui, monitor)
                hud.render(ui, [d.latest_status for d in monitor.detectors])
                last_draw = time.monotonic()
            now = time.monotonic()
            alerts = monitor.feed(chunk)
            record_alerts(
                ui,
                alerts,
                plain=plain,
                jsonl_fh=jsonl_fh,
                webhook_parsed=webhook_parsed,
                now=now,
            )
            if hud is not None and (alerts or (now - last_draw) >= 0.08):
                hud.render(ui, [d.latest_status for d in monitor.detectors])
                last_draw = now
            if chunk_delay_sec > 0.0:
                time.sleep(chunk_delay_sec)

    alerts = monitor.flush()
    record_alerts(ui, alerts, plain=plain, jsonl_fh=jsonl_fh, webhook_parsed=webhook_parsed)
    if hud is not None:
        hud.render(ui, [d.latest_status for d in monitor.detectors])


def parse_args(argv: list[str] | None = None, *, cfg: SonicShieldConfig | None = None) -> argparse.Namespace:
    """Parse CLI options for ``airgap monitor``."""
    known, resolved_cfg = preparse_config(argv, cfg=cfg)
    default_backend = (
        resolved_cfg.rx.capture_backend
        if resolved_cfg.rx.capture_backend in ("auto", "parecord", "pw-record", "arecord", "sounddevice")
        else "auto"
    )
    parser = argparse.ArgumentParser(
        description="SonicShield Lab — Defensive Acoustic FSK Anomaly & Covert-Channel Monitor"
    )
    parser.add_argument("--config", type=Path, default=known.config, help="Path to TOML configuration file")
    parser.add_argument("--verbose", action="store_true", help="Enable structured debug logging to stderr")
    parser.add_argument(
        "--scan",
        choices=["all", "audible", "mid", "ultrasonic"],
        default=resolved_cfg.monitor.scan,
        help="Frequency regions to scan (default: all = audible + mid + ultrasonic)",
    )
    add_band_args(parser, allow_auto=True)
    parser.add_argument(
        "--sample-rate",
        type=bounded_arg(int, 8000, 192000, "--sample-rate"),
        default=resolved_cfg.modem.sample_rate,
        help="Sample rate in Hz (default: 48000)",
    )
    parser.add_argument(
        "--confidence",
        type=bounded_arg(float, 0.20, 0.99, "--confidence"),
        default=resolved_cfg.monitor.confidence,
        help="Minimum FSK anomaly confidence score to alert, 0.20..0.99 (default: 0.62)",
    )
    parser.add_argument(
        "--cooldown",
        type=bounded_arg(float, 0.2, 60.0, "--cooldown"),
        default=resolved_cfg.monitor.cooldown,
        help="Minimum seconds between repeat alerts on same tone pair (default: 2.0)",
    )
    add_profile_arg(parser, resolved_cfg)
    add_auth_args(parser, for_tx=False)
    parser.add_argument(
        "--bit-ms",
        type=bounded_arg(int, 20, 500, "--bit-ms"),
        default=None,
        help="Bit period for optional protocol decode (default: 50 or --profile)",
    )
    parser.add_argument(
        "--no-decode",
        action="store_true",
        default=not resolved_cfg.monitor.decode,
        help="Run generic FSK tone-modulation detection only without decoding SonicShield frames",
    )
    parser.add_argument(
        "--backend",
        choices=["auto", "parecord", "pw-record", "arecord", "sounddevice"],
        default=default_backend,
        help="Audio capture backend (default: auto)",
    )
    parser.add_argument("--source", type=str, default=resolved_cfg.rx.source or None, help="Optional input source/device")
    parser.add_argument("--list-devices", action="store_true", help="List audio capture devices and exit")
    parser.add_argument("--wav", type=Path, default=None, help="Scan a WAV file instead of live microphone")
    parser.add_argument("--realtime", action="store_true", help="Pace --wav scanning at wall-clock speed")
    parser.add_argument(
        "--log-jsonl",
        type=Path,
        default=Path(resolved_cfg.monitor.log_jsonl) if resolved_cfg.monitor.log_jsonl else None,
        help="Append structured JSON-Lines alerts to PATH",
    )
    parser.add_argument(
        "--webhook",
        type=str,
        default=None,
        help="Optional local HTTP(S) webhook URL for JSON alert delivery (disabled by default)",
    )
    parser.add_argument(
        "--allow-remote-webhook",
        action="store_true",
        help="Explicitly allow non-loopback hosts for --webhook",
    )
    parser.add_argument("--plain", action="store_true", help="Print one-line text alerts instead of terminal HUD")
    parser.add_argument(
        "--no-color",
        action="store_true",
        default=resolved_cfg.ui.no_color,
        help="Disable ANSI colors in HUD",
    )
    args = parser.parse_args(argv)
    resolve_profile_args(args, resolved_cfg, include_fec=False)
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
    args._webhook_parsed = (
        validate_webhook_url(args.webhook, allow_remote=bool(args.allow_remote_webhook))
        if args.webhook
        else None
    )
    return args


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for ``airgap monitor``."""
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
        print(format_device_report())
        return 0

    for warn_msg in getattr(args, "_band_warnings", ()):
        print(f"warning: {warn_msg}", file=sys.stderr)

    auth_key = resolve_auth_key(args)
    scan_bands = _resolve_scan_bands(args.scan)
    resolved_bands = getattr(args, "_resolved_bands", [])
    legacy_high = bool(getattr(args, "_legacy_high", True))
    decode_modes = (
        [b.to_frequency_mode(legacy_high_name=legacy_high) for b in resolved_bands]
        if resolved_bands
        else None
    )
    monitor = AcousticMonitor(
        sample_rate=args.sample_rate,
        scan_bands=scan_bands,
        confidence_threshold=args.confidence,
        cooldown_sec=args.cooldown,
        decode_protocol=not args.no_decode,
        decode_modes=decode_modes,
        decode_bit_ms=args.bit_ms,
        auth_key=auth_key,
    )
    hook_parsed: urllib.parse.SplitResult | None = getattr(args, "_webhook_parsed", None)
    focus_key = getattr(args, "band", None) or ("all" if args.scan == "all" else args.scan)
    if focus_key == "auto":
        focus_key = "all" if args.scan == "all" else args.scan
    cust_band = resolved_bands[0] if (len(resolved_bands) == 1 and resolved_bands[0].name == "custom") else None
    focus_tones = (
        (resolved_bands[0].f0, resolved_bands[0].f1)
        if len(resolved_bands) == 1
        else None
    )
    ui = MonitorUiState(
        scan_label=" + ".join(b.name.upper() for b in scan_bands),
        focus_band=focus_key,
        band_header_label=format_monitor_band_header(focus_key, custom_band=cust_band),
        focus_tones=focus_tones,
        custom_band=cust_band,
        decode_enabled=not args.no_decode,
        auth_enabled=auth_key is not None,
        log_path_label=args.log_jsonl.name if args.log_jsonl else "",
        webhook_label="LOCAL" if hook_parsed else "OFF",
    )
    use_hud = (not args.plain) and sys.stdout.isatty()
    use_color = (not args.no_color) and sys.stdout.isatty()

    with ExitStack() as stack:
        jsonl_fh: TextIO | None = None
        if args.log_jsonl is not None:
            args.log_jsonl.parent.mkdir(parents=True, exist_ok=True)
            jsonl_fh = stack.enter_context(args.log_jsonl.open("a", encoding="utf-8"))

        if args.wav is not None:
            wav_rate, samples = read_wav(args.wav)
            if wav_rate != args.sample_rate:
                raise ValueError(
                    f"WAV sample rate {wav_rate} Hz does not match monitor --sample-rate {args.sample_rate} Hz"
                )
            chunk_samples = monitor.hop_samples * 5
            delay = (chunk_samples / float(wav_rate)) if args.realtime else 0.0

            def _wav_chunks() -> Iterator[np.ndarray]:
                for off in range(0, samples.size, chunk_samples):
                    yield samples[off : off + chunk_samples]

            if use_hud:
                hud = stack.enter_context(
                    _MonitorHudRenderer(f"WAV:{args.wav.name}", args.sample_rate, use_color)
                )
                _run_monitor_stream(
                    _wav_chunks(),
                    monitor,
                    ui,
                    hud=hud,
                    plain=False,
                    jsonl_fh=jsonl_fh,
                    webhook_parsed=hook_parsed,
                    chunk_delay_sec=delay,
                )
            else:
                _run_monitor_stream(
                    _wav_chunks(),
                    monitor,
                    ui,
                    hud=None,
                    plain=True,
                    jsonl_fh=jsonl_fh,
                    webhook_parsed=hook_parsed,
                    chunk_delay_sec=delay,
                )
            return 0

        capture = resolve_capture_backend(args.backend, args.sample_rate, args.source)
        chunk_samples = monitor.hop_samples * 4
        ctx: AbstractContextManager[CaptureStream | LiveCapture] = (
            LiveCapture(capture, chunk_samples * 2)
            if isinstance(capture, list)
            else capture.open_stream(args.sample_rate, chunk_samples)
        )
        cap = stack.enter_context(ctx)

        def _live_chunks() -> Iterator[np.ndarray]:
            for raw in cap.raw_chunks():
                yield np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0

        if use_hud:
            hud = stack.enter_context(_MonitorHudRenderer(capture.display_label, args.sample_rate, use_color))
            hud.render(ui, [d.latest_status for d in monitor.detectors])
            _run_monitor_stream(
                _live_chunks(),
                monitor,
                ui,
                hud=hud,
                plain=False,
                jsonl_fh=jsonl_fh,
                webhook_parsed=hook_parsed,
            )
        else:
            print(
                f"Monitoring via {capture.display_label} @ {args.sample_rate} Hz | Scan: {ui.scan_label}",
                flush=True,
            )
            _run_monitor_stream(
                _live_chunks(),
                monitor,
                ui,
                hud=None,
                plain=True,
                jsonl_fh=jsonl_fh,
                webhook_parsed=hook_parsed,
            )
        cap.check_exit()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
