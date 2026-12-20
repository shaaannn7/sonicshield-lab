"""Tests for TUI band headers, live 'b' cycling, spectrum/waterfall markers, and --no-color safety."""

from __future__ import annotations

import numpy as np
import pytest

from sonicshield_lab.cli import monitor as monitor_mod
from sonicshield_lab.cli import rx as rx_mod
from sonicshield_lab.cli import tx as tx_mod
from sonicshield_lab.core.bands import BAND_PRESETS, Band, resolve_rx_bands, spectrum_visual_bounds
from sonicshield_lab.core.detector import AcousticMonitor
from sonicshield_lab.core.modem import BandMetrics, StreamDemodulator, synthesize_fsk_samples
from sonicshield_lab.tui.ui_kit import (
    BG_BADGE_LOCK,
    BG_BADGE_OK,
    display_width,
    format_color_spectrum,
    format_waterfall_row,
    tone_marker_columns,
)


def test_spectrum_and_waterfall_tone_markers_respect_color_flag() -> None:
    bins = [0.0] * 24
    vl, vh = spectrum_visual_bounds(7200.0, 8100.0, 48000)
    c0, c1 = tone_marker_columns(7200.0, 8100.0, vis_low=vl, vis_high=vh, width=24)
    assert 0 <= c0 < c1 < 24

    mono_spec = format_color_spectrum(bins, 24, use_color=False, marker_cols=(c0, c1))
    assert "\x1b" not in mono_spec
    assert display_width(mono_spec) == 24
    assert mono_spec[c0] == "╵" and mono_spec[c1] == "╵"

    color_spec = format_color_spectrum(bins, 24, use_color=True, marker_cols=(c0, c1))
    assert display_width(color_spec) == 24
    assert BG_BADGE_OK in color_spec and BG_BADGE_LOCK in color_spec

    mono_wf = format_waterfall_row(bins, 24, use_color=False, marker_cols=(c0, c1))
    assert "\x1b" not in mono_wf
    assert display_width(mono_wf) == 24
    assert mono_wf[c0] == "┆" and mono_wf[c1] == "┆"


def test_rx_hud_displays_band_header_markers_and_fits_all_sizes() -> None:
    bands = resolve_rx_bands("auto", sample_rate=48000)
    metrics = [
        BandMetrics(
            mode=b.to_frequency_mode(),
            e0=12.0,
            e1=4.0,
            noise_floor=2.0,
            snr=6.0,
            snr0=6.0,
            snr1=2.0,
            score=-0.4,
            spectrum_bins=[0.0] * 20,
        )
        for b in bands
    ]
    ui = rx_mod.ReceiverUiState(
        sample_rate=48000,
        band_cycle_key="auto",
        configured_band_label=rx_mod.format_rx_band_header(bands, "auto"),
    )
    for use_color in (False, True):
        hud = rx_mod.HudRenderer("parecord", 48000, 50, use_color=use_color)
        for cols, rows in ((80, 24), (100, 30), (120, 40)):
            lines = hud.render_lines(ui, metrics, cols=cols, rows=rows, now=10.0)
            assert len(lines) <= rows
            widths = {display_width(ln) for ln in lines[:-1]}
            assert len(widths) == 1, f"Border mismatch at {cols}x{rows}"
            joined = "\n".join(lines)
            assert "AUTO" in joined
            assert "[B]" in joined
            assert "╵" in joined  # marked tone columns visible on silent spectrum
            if not use_color:
                assert "\x1b" not in joined


def test_rx_live_band_cycle_and_reconfigure_decodes_mid_frame() -> None:
    bands = resolve_rx_bands("auto", sample_rate=48000)
    demod = StreamDemodulator(
        [b.to_frequency_mode() for b in bands], sample_rate=48000, bit_ms=30
    )
    custom = Band("custom", 4200.0, 5100.0, "Custom (4200 / 5100 Hz)", True)
    ui = rx_mod.ReceiverUiState(
        sample_rate=48000,
        band_cycle_key="auto",
        configured_band_label=rx_mod.format_rx_band_header(bands, "auto"),
        custom_band=custom,
    )

    seen_keys = []
    for _ in range(5):
        cycled = rx_mod.cycle_rx_band(ui, demod)
        seen_keys.append(ui.band_cycle_key)
        assert cycled

    assert seen_keys == ["audible", "mid", "ultrasonic", "custom", "auto"]
    # Cycle cleanly onto "mid" and confirm live reconfigured StreamDemodulator decodes mid frame
    while ui.band_cycle_key != "mid":
        rx_mod.cycle_rx_band(ui, demod)
    assert "MID 7200/8100Hz" in ui.configured_band_label

    mid_sig = synthesize_fsk_samples(
        b"LIVE_CYCLED_MID", BAND_PRESETS["mid"].to_frequency_mode(), sample_rate=48000, bit_ms=30
    )
    lead = np.zeros(4800, dtype=np.float64)
    tail = np.zeros(4800, dtype=np.float64)
    events = demod.feed(np.concatenate([lead, mid_sig, tail])) + demod.flush()
    assert any(ev.kind == "frame_ok" and ev.payload_bytes == b"LIVE_CYCLED_MID" for ev in events)


def test_monitor_hud_band_header_cycle_and_markers(monkeypatch: pytest.MonkeyPatch) -> None:
    mon = AcousticMonitor(sample_rate=48000, decode_protocol=True, decode_bit_ms=50)
    ui = monitor_mod.MonitorUiState()
    seen: list[str] = []
    for _ in range(4):
        seen.append(monitor_mod.cycle_monitor_band(ui, mon))
    assert seen == ["audible", "mid", "ultrasonic", "all"]

    # Switch monitor to mid and check HUD rendering across target sizes and --no-color
    monitor_mod.cycle_monitor_band(ui, mon)  # -> audible
    monitor_mod.cycle_monitor_band(ui, mon)  # -> mid
    statuses = [d.latest_status for d in mon.detectors]
    for use_color in (False, True):
        for cols, rows in ((80, 24), (100, 30), (120, 40)):
            lines = monitor_mod.render_monitor_panel_lines(
                ui,
                statuses,
                backend_label="parecord",
                sample_rate=48000,
                cols=cols,
                rows=rows,
                use_color=use_color,
                now=1.0,
            )
            assert len(lines) <= rows
            widths = {display_width(ln) for ln in lines[:-1]}
            assert len(widths) == 1
            joined = "\n".join(lines)
            assert "MID 7200/8100Hz" in joined
            assert "╵" in joined
            assert "[B] CYCLE BAND" in joined
            if not use_color:
                assert "\x1b" not in joined

    # Exercise NonBlockingKeyReader keypress 'b' inside _run_monitor_stream without a real TTY
    keys = iter(["b", None, None])

    class FakeReader:
        def __enter__(self) -> FakeReader:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def poll_key(self) -> str | None:
            return next(keys, None)

    class DummyHud:
        def __init__(self) -> None:
            self.draws = 0

        def render(self, *_: object) -> None:
            self.draws += 1

    monkeypatch.setattr(monitor_mod, "NonBlockingKeyReader", FakeReader)
    ui_stream = monitor_mod.MonitorUiState()
    mon_stream = AcousticMonitor(sample_rate=48000, decode_protocol=True)
    hud = DummyHud()
    chunks = [np.zeros(mon_stream.hop_samples * 4, dtype=np.float64) for _ in range(3)]
    monitor_mod._run_monitor_stream(iter(chunks), mon_stream, ui_stream, hud=hud, plain=False, jsonl_fh=None, webhook_parsed=None)  # type: ignore[arg-type]
    assert ui_stream.focus_band == "audible"
    assert hud.draws >= 1


def test_tx_tui_header_band_and_transmitting_banner() -> None:
    mode_ult = BAND_PRESETS["ultrasonic"].to_frequency_mode()
    ui = tx_mod.TxUiState(
        mode=mode_ult,
        bit_ms=50,
        fec=True,
        backend_label="pw-play",
        status_state="tx",
        phase_badge="DATA [010/100]",
        mod_tag="1:17.2k",
        stage_detail="HELLO STAGE",
        progress=0.4,
        elapsed_sec=2.0,
        total_sec=5.0,
    )
    for use_color in (False, True):
        for cols, rows in ((80, 24), (100, 30), (120, 40)):
            lines = tx_mod.render_tx_panel_lines(ui, cols=cols, rows=rows, use_color=use_color)
            assert len(lines) <= rows
            assert len({display_width(ln) for ln in lines}) == 1
            joined = "\n".join(lines)
            assert "ULTRA" in joined
            assert "near-inaudible" in joined
            assert ":mid" in joined
            assert ":band" in joined
            if not use_color:
                assert "\x1b" not in joined
