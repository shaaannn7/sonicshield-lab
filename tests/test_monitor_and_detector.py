"""Tests for defensive acoustic FSK monitor, CLI, JSONL, local webhook, and HUD rendering."""

from __future__ import annotations

import json
import math
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import numpy as np
import pytest

from sonicshield_lab.cli import main as airgap_main
from sonicshield_lab.cli.monitor import (
    MonitorUiState,
    record_alerts,
    render_monitor_panel_lines,
    validate_webhook_url,
)
from sonicshield_lab.cli.monitor import parse_args as monitor_parse_args
from sonicshield_lab.core.detector import AcousticMonitor, BandScanStatus, MonitorAlert
from sonicshield_lab.core.modem import MODE_PRESETS, synthesize_fsk_samples, write_wav
from sonicshield_lab.tui.ui_kit import display_width


def _raw_unframed_fsk(
    f0: float,
    f1: float,
    *,
    bit_ms: int,
    duration_sec: float = 2.8,
    sample_rate: int = 48000,
    amp: float = 0.45,
    seed: int = 11,
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    bit_samples = max(100, round(sample_rate * bit_ms / 1000.0))
    n_bits = int(math.ceil(duration_sec * sample_rate / bit_samples))
    bits = rng.integers(0, 2, size=n_bits)
    freqs = np.repeat(np.where(bits == 1, f1, f0), bit_samples)[: int(duration_sec * sample_rate)]
    phases = np.cumsum((2.0 * np.pi * freqs) / float(sample_rate))
    return (amp * np.sin(phases)).astype(np.float64)


def test_detector_detects_unknown_fsk_pairs_and_rates_without_protocol() -> None:
    """Generic detector catches arbitrary FSK frequency pairs and baud rates without SonicShield headers."""
    mon_mid = AcousticMonitor(decode_protocol=False)
    alerts_mid = mon_mid.feed(_raw_unframed_fsk(7200.0, 8100.0, bit_ms=33)) + mon_mid.flush()
    assert alerts_mid
    a = alerts_mid[0]
    assert a.band == "mid"
    assert abs(a.f0_hz - 7200.0) <= 150.0
    assert abs(a.f1_hz - 8100.0) <= 150.0
    assert 20.0 <= a.est_baud <= 45.0
    assert a.confidence >= 0.62
    assert a.source == "generic_fsk"

    mon_ultra = AcousticMonitor(decode_protocol=False)
    alerts_ultra = mon_ultra.feed(_raw_unframed_fsk(18500.0, 19400.0, bit_ms=40)) + mon_ultra.flush()
    assert alerts_ultra
    assert alerts_ultra[0].band == "ultrasonic"
    assert abs(alerts_ultra[0].f0_hz - 18500.0) <= 150.0

    mon_slow = AcousticMonitor(decode_protocol=False)
    alerts_slow = mon_slow.feed(_raw_unframed_fsk(2100.0, 2900.0, bit_ms=100, duration_sec=3.6)) + mon_slow.flush()
    assert alerts_slow
    assert alerts_slow[0].band == "audible"


def test_detector_ignores_all_six_benign_classes() -> None:
    """Benign speech, music chords, single/slow alarms, fans, claps, and coil whine produce 0 alerts."""
    sr = 48000
    rng = np.random.default_rng(123)
    t = np.arange(sr * 3) / float(sr)

    speech_f0 = 165.0 + 30.0 * np.sin(2.0 * np.pi * 3.5 * t)
    speech_phase = np.cumsum((2.0 * np.pi * speech_f0) / sr)
    speech = sum((0.28 / k) * np.sin(k * speech_phase) for k in range(1, 7)) * (0.55 + 0.45 * np.sin(2.0 * np.pi * 3.8 * t))

    music_chords = 0.25 * (np.sin(2.0 * np.pi * 1100.0 * t) + np.sin(2.0 * np.pi * 1650.0 * t) + np.sin(2.0 * np.pi * 2200.0 * t))
    pulsed_alarm = np.sin(2.0 * np.pi * 3100.0 * t) * ((t % 0.6) < 0.3) * 0.5
    slow_siren = np.sin(np.cumsum((2.0 * np.pi * np.where((t % 1.0) < 0.5, 1800.0, 2600.0)) / sr)) * 0.5
    fan_noise = rng.normal(0.0, 0.2, size=t.size)
    claps = sum(
        0.9 * np.exp(-np.maximum(0.0, t - c) / 0.008) * rng.normal(size=t.size)
        for c in (0.3, 0.8, 1.4, 2.0, 2.5)
    )
    coil_whine = 0.4 * np.sin(2.0 * np.pi * 17400.0 * t) + 0.015 * rng.normal(size=t.size)

    for label, sig in (
        ("speech", speech),
        ("music", music_chords),
        ("pulsed_alarm", pulsed_alarm),
        ("slow_siren", slow_siren),
        ("fan", fan_noise),
        ("claps", claps),
        ("coil_whine", coil_whine),
    ):
        mon = AcousticMonitor(decode_protocol=False)
        alerts = mon.feed(sig) + mon.flush()
        assert alerts == [], f"Unexpected false positive on benign class {label!r}: {alerts}"


def test_detector_concurrent_speech_does_not_mask_ultrasonic_fsk() -> None:
    """Loud low-band speech harmonics must not prevent ultrasonic FSK detection."""
    sr = 48000
    t = np.arange(sr * 3) / float(sr)
    speech_phase = np.cumsum((2.0 * np.pi * (170.0 + 25.0 * np.sin(2.0 * np.pi * 3.0 * t))) / sr)
    speech = sum((0.30 / k) * np.sin(k * speech_phase) for k in range(1, 6))
    ultra = _raw_unframed_fsk(18500.0, 19300.0, bit_ms=40, duration_sec=3.0, amp=0.22)
    mon = AcousticMonitor(decode_protocol=False)
    alerts = mon.feed(speech + ultra) + mon.flush()
    assert any(a.band == "ultrasonic" for a in alerts)


def test_monitor_cli_wav_jsonl_local_webhook_and_hud(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Verify airgap monitor --wav emits protocol+generic alerts, JSONL logs, local webhook POSTs, and exact HUD."""
    # Webhook safety gate: reject remote hosts without opt-in; accept loopback
    with pytest.raises(ValueError, match="local-only"):
        validate_webhook_url("http://example.com:8080/alerts")
    validate_webhook_url("http://example.com:8080/alerts", allow_remote=True)
    validate_webhook_url("http://127.0.0.1:9999/hook")
    with pytest.raises(ValueError, match="scheme"):
        monitor_parse_args(["--webhook", "file:///etc/passwd"])

    received_posts: list[dict] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            n = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(n).decode("utf-8")
            received_posts.append(json.loads(body))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            return

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        wav_path = tmp_path / "attack_sim.wav"
        jsonl_path = tmp_path / "alerts.jsonl"
        samples = synthesize_fsk_samples(b"BLUE_TEAM_CATCH", MODE_PRESETS["high"], bit_ms=50, fec=True)
        write_wav(wav_path, samples, sample_rate=48000)

        rc = airgap_main(
            [
                "monitor",
                "--wav",
                str(wav_path),
                "--log-jsonl",
                str(jsonl_path),
                "--webhook",
                f"http://127.0.0.1:{port}/alerts",
                "--plain",
            ]
        )
        assert rc == 0
    finally:
        server.shutdown()
        server.server_close()

    stdout = capsys.readouterr().out
    assert "FSK_ALERT band=ultrasonic" in stdout
    assert "BLUE_TEAM_CATCH" in stdout

    assert jsonl_path.exists()
    lines = [json.loads(ln) for ln in jsonl_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) >= 1
    assert any(item["band"] == "ultrasonic" and item["confidence"] >= 0.62 for item in lines)
    assert all(item["band"] == "ultrasonic" for item in lines)
    assert len(received_posts) == len(lines)

    # HUD rendering alignment check at 80x24, 100x30, 120x40
    ui = MonitorUiState(log_path_label="alerts.jsonl", webhook_label="LOCAL")
    sample_alert = MonitorAlert(
        timestamp_iso="2026-12-19T18:20:00+05:30",
        band="ultrasonic",
        f0_hz=16188.0,
        f1_hz=17188.0,
        est_bit_ms=50.0,
        est_baud=20.0,
        confidence=0.96,
        snr_db=18.2,
        switches=16,
        source="protocol+generic",
        decoded_protocol="v2",
        decoded_text="HELLO\x1b[31m!",
    )
    record_alerts(ui, [sample_alert], plain=False, now=100.0)
    statuses = [
        BandScanStatus(band="audible", peak_hz=1200.0, prominence=1.5, snr_db=3.5, spectrum_bins=[0.1] * 18),
        BandScanStatus(band="mid", peak_hz=5400.0, prominence=1.2, snr_db=1.6, spectrum_bins=[0.05] * 18),
        BandScanStatus(
            band="ultrasonic",
            peak_hz=16200.0,
            prominence=22.0,
            snr_db=26.8,
            spectrum_bins=[0.9] * 18,
            active_pair=(16188.0, 17188.0),
            last_confidence=0.96,
        ),
    ]
    for cols, rows in ((80, 24), (100, 30), (120, 40)):
        rendered = render_monitor_panel_lines(
            ui, statuses, backend_label="pw-record", sample_rate=48000, cols=cols, rows=rows, use_color=False, now=101.0
        )
        assert len(rendered) <= rows
        assert all(display_width(ln) <= cols for ln in rendered)
        box_widths = {display_width(ln) for ln in rendered if ln.startswith(("╔", "║", "╠", "╚"))}
        assert box_widths == {cols}
        assert "\x1b" not in "\n".join(rendered)
