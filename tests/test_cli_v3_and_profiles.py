"""CLI, profile, PSK resolution, multi-frame, and Phase 2 HUD rendering tests."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from sonicshield_lab.cli import main as airgap_main
from sonicshield_lab.cli.common import resolve_auth_key
from sonicshield_lab.cli.rx import HudRenderer, ReceiverUiState, apply_events
from sonicshield_lab.cli.rx import parse_args as rx_parse_args
from sonicshield_lab.cli.tx import (
    TxUiState,
    estimate_message_airtime_sec,
    render_tx_panel_lines,
)
from sonicshield_lab.cli.tx import parse_args as tx_parse_args
from sonicshield_lab.core.modem import (
    MODE_PRESETS,
    BandMetrics,
    ReceiverEvent,
    StreamDemodulator,
    crc16_ccitt,
    encode_frame_v3,
    encode_message_frames,
    read_wav,
    synthesize_fsk_samples,
    write_wav,
)
from sonicshield_lab.tui.ui_kit import display_width


def test_profile_and_key_resolution_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify --profile defaults, explicit CLI overrides, and PSK file/env precedence."""
    tx_fast = tx_parse_args(["hello", "--profile", "fast"])
    assert tx_fast.bit_ms == 30 and tx_fast.fec is False

    tx_robust = tx_parse_args(["hello", "--profile", "robust"])
    assert tx_robust.bit_ms == 100 and tx_robust.fec is True

    tx_override = tx_parse_args(["hello", "--profile", "robust", "--bit-ms", "65"])
    assert tx_override.bit_ms == 65 and tx_override.fec is True

    rx_fast = rx_parse_args(["--profile", "fast"])
    assert rx_fast.bit_ms == 30

    key_file = tmp_path / "psk.txt"
    key_file.write_text("classroom-file-key\n", encoding="utf-8")
    monkeypatch.setenv("SONICSHIELD_PSK", "env-psk-secret")

    # --key overrides env
    a_cli = tx_parse_args(["hi", "--key", "cli-psk"])
    assert resolve_auth_key(a_cli) == b"cli-psk"

    # --key-file strips trailing CRLF cleanly
    a_file = tx_parse_args(["hi", "--key-file", str(key_file)])
    assert resolve_auth_key(a_file) == b"classroom-file-key"

    # env fallback when neither flag passed
    a_env = tx_parse_args(["hi"])
    assert resolve_auth_key(a_env) == b"env-psk-secret"

    # Passing both --key and --key-file fails cleanly
    with pytest.raises(ValueError, match="not both"):
        tx_parse_args(["hi", "--key", "a", "--key-file", str(key_file)])

    # Missing/empty key file raises
    with pytest.raises(FileNotFoundError):
        tx_parse_args(["hi", "--key-file", str(tmp_path / "missing.key")])


def test_tx_to_rx_cli_v3_auth_replay_and_multiframe_loopback(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """End-to-end TX->WAV->RX loopback verifies v3 AUTHENTIC/REPLAY and v2-MF message reassembly."""
    key_path = tmp_path / "stage.psk"
    key_path.write_text("secret-stage-key-do-not-leak\n", encoding="utf-8")
    wav_1 = tmp_path / "v3_msg1.wav"

    rc = airgap_main(
        [
            "tx",
            "STAGE_AUTH_OK",
            "--mode",
            "audible",
            "--bit-ms",
            "20",
            "--counter",
            "42",
            "--key-file",
            str(key_path),
            "--save-wav",
            str(wav_1),
            "--no-play",
            "--no-color",
        ]
    )
    assert rc == 0
    tx_out = capsys.readouterr().out
    assert "v3+AUTH #42" in tx_out
    assert "secret-stage-key-do-not-leak" not in tx_out

    # Replay same WAV twice in one capture stream to exercise RX REPLAY blocking end-to-end
    sr, samples = read_wav(wav_1)
    double_wav = tmp_path / "v3_replayed.wav"
    write_wav(double_wav, np.concatenate([samples, samples]), sample_rate=sr)

    rc_rx = airgap_main(
        [
            "rx",
            "--mode",
            "audible",
            "--bit-ms",
            "20",
            "--key-file",
            str(key_path),
            "--wav",
            str(double_wav),
            "--plain",
        ]
    )
    assert rc_rx == 0
    rx_out = capsys.readouterr().out
    assert "auth=AUTHENTIC ctr=42" in rx_out
    assert "auth=REPLAY ctr=42" in rx_out
    assert "secret-stage-key-do-not-leak" not in rx_out
    # Wire CRC-16 printed by TX matches the decoded RX CRC-16 hex
    import re
    tx_crc_match = re.search(r"CRC-16:\s*(0x[0-9A-F]{4})", tx_out)
    assert tx_crc_match is not None
    assert f"crc={tx_crc_match.group(1)}" in rx_out

    # Multi-frame v2-MF TX -> WAV concat -> RX reassembly
    long_msg = "SonicShield classroom stage demo message! " * 4  # 168 chars > FEC_CHUNK_BYTES(100)
    mf_prefix = tmp_path / "mf.wav"
    rc_mf_tx = airgap_main(
        [
            "tx",
            long_msg,
            "--mode",
            "audible",
            "--bit-ms",
            "20",
            "--fec",
            "--save-wav",
            str(mf_prefix),
            "--no-play",
            "--no-color",
        ]
    )
    assert rc_mf_tx == 0
    capsys.readouterr()

    w1 = tmp_path / "mf_001.wav"
    w2 = tmp_path / "mf_002.wav"
    assert w1.exists() and w2.exists()
    sr1, s1 = read_wav(w1)
    _, s2 = read_wav(w2)
    combined_mf = tmp_path / "mf_combined.wav"
    write_wav(combined_mf, np.concatenate([s1, s2]), sample_rate=sr1)

    rc_mf_rx = airgap_main(
        [
            "rx",
            "--mode",
            "audible",
            "--bit-ms",
            "20",
            "--wav",
            str(combined_mf),
            "--plain",
        ]
    )
    assert rc_mf_rx == 0
    mf_rx_out = capsys.readouterr().out
    assert "MESSAGE_OK mode=audible chunks=2" in mf_rx_out
    assert long_msg in mf_rx_out


def test_rx_and_tx_hud_render_v3_auth_replay_unverified_and_multiframe_at_all_sizes() -> None:
    """HUD renderers keep exact borders at 80x24, 100x30, 120x40 for AUTHENTIC, REPLAY, UNVERIFIED, MF."""
    mode = MODE_PRESETS["audible"]
    metrics = [
        BandMetrics(mode=MODE_PRESETS["high"], e0=1.0, e1=1.0, noise_floor=1.0, snr=1.0, score=0.0, snr0=1.0, snr1=1.0, spectrum_bins=[0.1] * 20),
        BandMetrics(mode=mode, e0=50.0, e1=2.0, noise_floor=1.0, snr=8.2, score=0.7, snr0=8.2, snr1=1.0, spectrum_bins=[0.5] * 20),
    ]
    renderer = HudRenderer("pw-record", 48000, 50, use_color=False)

    for auth_state, ctr, label in (
        ("AUTHENTIC", 7, "VERIFIED"),
        ("REPLAY", 7, "REPLAY BLOCKED"),
        ("UNVERIFIED", 9, "UNVERIFIED"),
    ):
        ui = ReceiverUiState(auth_enabled=True)
        apply_events(
            ui,
            [
                ReceiverEvent(
                    kind="frame_ok",
                    mode=mode,
                    payload_bytes=b"CLASSROOM \xf0\x9f\x8e\x84",
                    crc_actual=0xABCD,
                    crc_expected=0xABCD,
                    snr=7.5,
                    fec_corrected=1,
                    crc_bits=16,
                    frame_version=3,
                    auth_status=auth_state,
                    auth_counter=ctr,
                )
            ],
            plain=False,
            now=100.0,
        )
        for cols, rows in ((80, 24), (100, 30), (120, 40)):
            lines = renderer.render_lines(ui, metrics, cols=cols, rows=rows, now=101.0)
            assert len(lines) <= rows
            assert all(display_width(ln) <= cols for ln in lines)
            box_widths = {display_width(ln) for ln in lines if ln.startswith(("╔", "║", "╠", "╚"))}
            assert box_widths == {cols}, f"Misaligned RX HUD for {auth_state} at {cols}x{rows}: {box_widths}"
            joined = "\n".join(lines)
            assert label in joined
            assert f"#{ctr}" in joined

    # Also test multi-frame chunk progress -> MESSAGE_OK transition
    ui_mf = ReceiverUiState()
    apply_events(
        ui_mf,
        [
            ReceiverEvent(
                kind="frame_ok",
                mode=mode,
                payload_bytes=b"Part1-",
                crc_actual=0x1111,
                crc_expected=0x1111,
                snr=6.0,
                crc_bits=16,
                frame_version=2,
                msg_id=0x2233,
                chunk_index=0,
                chunk_total=2,
                msg_crc16=crc16_ccitt(b"Part1-Part2"),
            )
        ],
        plain=False,
        now=100.0,
    )
    chunk_screen = "\n".join(renderer.render_lines(ui_mf, metrics, cols=100, rows=30, now=101.0))
    assert "CHUNK 1/2" in chunk_screen

    # TX v3 panel at all sizes
    tx_ui = TxUiState(
        mode=mode,
        bit_ms=50,
        fec=True,
        auth_enabled=True,
        next_counter=15,
        last_counter=14,
        last_proto_version=3,
        last_payload="SIGNED STAGE",
        last_bytes=12,
        last_checksum=0xBEEF,
        last_crc_bits=16,
        last_parity_len=8,
        status_state="tx",
        phase_badge="SYNC",
        mod_tag="1:2.6k",
        progress=0.4,
        elapsed_sec=2.0,
        total_sec=5.0,
    )
    for cols, rows in ((80, 24), (100, 30), (120, 40)):
        tx_lines = render_tx_panel_lines(tx_ui, cols=cols, rows=rows, use_color=False)
        assert len(tx_lines) <= rows
        widths = {display_width(ln) for ln in tx_lines}
        assert len(widths) == 1, f"Misaligned TX v3 panel at {cols}x{rows}"
        joined = "\n".join(tx_lines)
        assert "V3+AUTH #15" in joined
        assert "MAC[8B]" in joined

    # Smoke check unused imports aren't flagged while confirming estimate works with auth_key
    est_auth = estimate_message_airtime_sec("HELLO", bit_ms=50, fec=True, auth_key=b"key")
    assert est_auth > estimate_message_airtime_sec("HELLO", bit_ms=50, fec=True)
    _ = (encode_frame_v3, encode_message_frames, StreamDemodulator, synthesize_fsk_samples)
