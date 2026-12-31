"""Tests for upgraded TX UI/features, preflight, pregen WAV deck, and unified `airgap` CLI."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sonicshield_lab import __version__
from sonicshield_lab.cli import main as airgap_main
from sonicshield_lab.cli.tx import (
    TxUiState,
    estimate_message_airtime_sec,
    large_message_warning,
    next_wav_path,
    render_tx_panel_lines,
    tx_stage_text,
)
from sonicshield_lab.cli.tx import parse_args as tx_parse_args
from sonicshield_lab.core.modem import MODE_PRESETS
from sonicshield_lab.tui.ui_kit import display_width


def test_tx_panel_fixed_widths_and_safe_branding() -> None:
    ui = TxUiState(
        mode=MODE_PRESETS["high"],
        bit_ms=100,
        fec=True,
        backend_label="pw-play",
        status_state="tx",
        phase_badge="DATA [048/240]",
        mod_tag="1:17.2k",
        stage_detail="PASSWORDS 🎄",
        progress=0.50,
        elapsed_sec=11.0,
        total_sec=22.0,
        last_payload="PASSWORDS NEVER OVER AIR 🎄",
        last_bytes=29,
        last_checksum=0xBEEF,
        last_crc_bits=16,
        last_parity_len=8,
        last_est_sec=22.0,
        large_warning=large_message_warning(22.0, bit_ms=100),
        sent_count=2,
    )
    ui.sent_log.appendleft(("16:05:12", "AUDIBLE", "V1+CRC8", 6.10, "SANTA_KEY_2026"))
    ui.sent_log.appendleft(("16:06:01", "HIGH", "V2+FEC", 22.00, "PASSWORDS NEVER OVER AIR 🎄"))

    for cols, rows in ((80, 24), (100, 30), (120, 40), (58, 22)):
        for use_color in (False, True):
            lines = render_tx_panel_lines(ui, cols=cols, rows=rows, use_color=use_color)
            assert len(lines) <= rows
            widths = {display_width(ln) for ln in lines}
            assert len(widths) == 1, f"Misaligned TX panel border at {cols}x{rows}"
            joined = "\n".join(lines)
            assert "EXFIL" not in joined
            assert "COVERT" not in joined
            assert ":fec" in joined
            assert ":quit" in joined
            assert "CRC-16[BEEF]" in joined
            if not use_color:
                assert "\x1b" not in joined

    est = estimate_message_airtime_sec("A" * 60, bit_ms=100, fec=True)
    assert est > 20.0
    warn = large_message_warning(est, bit_ms=100)
    assert ">20s" in warn
    assert "--bit-ms" in warn


def test_tx_stage_text_multibyte_utf8_and_numbered_wavs(tmp_path: Path) -> None:
    msg = "Hi 🎄!"
    # Warmup + sync phase before payload starts.
    assert tx_stage_text(0.10, 5.0, msg, warmup_ms=400, bit_ms=50, fec=False) == "WAKEUP"
    assert tx_stage_text(0.50, 5.0, msg, warmup_ms=400, bit_ms=50, fec=False) == "SYNC 0xAA 0xAA 0xD5"
    assert tx_stage_text(0.50, 5.0, msg, warmup_ms=400, bit_ms=50, fec=True) == "SYNC 0xAA 0xAA 0x2A +LEN"

    # At byte index inside the 4-byte UTF-8 emoji sequence, incomplete bytes must never produce U+FFFD.
    # Preamble + SFD + LEN = 4 bytes = 1.6s, warmup 0.4s -> payload starts at 2.0s; byte duration = 0.4s.
    # At elapsed = 2.5s -> 1.25 bytes into "Hi 🎄!" (just 'H' and 'i')
    mid_utf8 = tx_stage_text(2.50, 6.0, msg, warmup_ms=400, bit_ms=50, fec=False)
    assert "\ufffd" not in mid_utf8
    assert mid_utf8.startswith("TX: Hi")

    # For v2 FEC ("Hi 🎄!" = 8 bytes): pre_bits=48 (2.4s) + warmup 0.4s -> payload ends at 2.8 + 8*0.4 = 6.0s.
    end_txt = tx_stage_text(6.20, 8.0, msg, warmup_ms=400, bit_ms=50, fec=True)
    assert "+FEC parity + CRC-16" in end_txt

    args_single = tx_parse_args(["hello", "--save-wav", str(tmp_path / "clip.wav"), "--no-play"])
    assert next_wav_path(args_single) == tmp_path / "clip.wav"
    assert next_wav_path(args_single, force_numbered=True) == tmp_path / "clip_002.wav"

    args_repeat = tx_parse_args(["hello", "--save-wav", str(tmp_path / "rep.wav"), "--repeat", "2", "--no-play"])
    args_repeat._wav_multi = True
    assert next_wav_path(args_repeat) == tmp_path / "rep_001.wav"
    assert next_wav_path(args_repeat) == tmp_path / "rep_002.wav"


def test_tx_interactive_fec_clear_f0_and_error_resilience(tmp_path: Path) -> None:
    # Interactive: invalid :fec arg prints red/clear error and session continues; :high clears --f0/--f1; :status & :clear work.
    wav_base = tmp_path / "sess.wav"
    root_dir = Path(__file__).resolve().parent.parent
    proc = subprocess.run(
        [
            sys.executable,
            str(root_dir / "airgap_tx.py"),
            "--interactive",
            "--no-play",
            "--no-color",
            "--f0",
            "1500",
            "--f1",
            "2500",
            "--save-wav",
            str(wav_base),
        ],
        input=":fec invalid_val\n:fec on\n:status\nFEC_HI\n:high\n:clear\n:quit\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    assert "Usage: :fec [on|off]" in proc.stdout
    assert "FEC ON (RS + CRC-16)" in proc.stdout
    assert "FEC=ON" in proc.stdout
    assert "custom --f0/--f1 cleared" in proc.stdout
    assert "Switched to High-Freq Stage" in proc.stdout
    assert "Session log cleared." in proc.stdout
    assert "[SESSION CLOSED]" in proc.stdout
    assert (tmp_path / "sess_001.wav").exists()

    # Decode FEC WAV via airgap_rx.py --wav
    rx_proc = subprocess.run(
        [
            sys.executable,
            str(root_dir / "airgap_rx.py"),
            "--wav",
            str(tmp_path / "sess_001.wav"),
            "--f0",
            "1500",
            "--f1",
            "2500",
            "--plain",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "text='FEC_HI'" in rx_proc.stdout
    assert "fec_fixed=0" in rx_proc.stdout


def test_tx_argument_validation_bounds() -> None:
    for bad in (
        ["--volume", "1.5", "--no-play", "hi"],
        ["--bit-ms", "10", "--no-play", "hi"],
        ["--sample-rate", "1000", "--no-play", "hi"],
        ["--delay", "-1", "--no-play", "hi"],
        ["--repeat", "0", "--no-play", "hi"],
        ["--gap", "-0.5", "--no-play", "hi"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            tx_parse_args(bad)
        assert exc_info.value.code != 0


def test_preflight_pregen_and_unified_cli(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # Version & overview
    with pytest.raises(SystemExit) as exc_info:
        airgap_main(["--version"])
    assert exc_info.value.code == 0
    assert __version__ in capsys.readouterr().out

    # Preflight JSON check
    assert airgap_main(["preflight", "--json"]) == 0
    pf = json.loads(capsys.readouterr().out)
    by_name = {c["name"]: c for c in pf["checks"]}
    assert by_name["dsp_loopback"]["status"] == "PASS"

    # Pregen offline WAV deck + RS dropout recovery verification through `airgap rx`!
    deck_dir = tmp_path / "deck"
    assert airgap_main(["pregen", "--out-dir", str(deck_dir), "--bit-ms", "40", "--dropout-ms", "120", "--json"]) == 0
    manifest = json.loads(capsys.readouterr().out)
    assert len(manifest["items"]) == 6
    assert (deck_dir / "DECK.txt").exists()
    assert (deck_dir / "MANIFEST.json").exists()

    rc = airgap_main(
        ["rx", "--wav", str(deck_dir / "04_fec_dropout_recovery.wav"), "--bit-ms", "40", "--plain"]
    )
    assert rc == 0
    rx_out = capsys.readouterr().out
    assert "text='DROPOUT_REPAIRED_BY_FEC'" in rx_out
    assert "fec_fixed=" in rx_out
    assert "fec_fixed=0" not in rx_out
