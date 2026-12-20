"""Adversarial fuzzing, resource-bound, and security hardening regression tests (Phase 5)."""

from __future__ import annotations

import logging
import os
import stat
import sys
import tracemalloc
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from sonicshield_lab.cli.common import resolve_auth_key
from sonicshield_lab.config import SonicShieldConfig, save_config
from sonicshield_lab.core.detector import AcousticMonitor
from sonicshield_lab.core.modem import (
    FEC_HEADER_PARITY,
    MODE_PRESETS,
    BandDemodulator,
    MessageAssembler,
    ReceiverEvent,
    StreamDemodulator,
    crc16_ccitt,
    fec_parity_len,
    read_wav,
    rs_decode,
    rs_encode,
)
from sonicshield_lab.tui.ui_kit import printable_text
from sonicshield_lab.web.service import DashboardEngine


def test_demodulator_and_monitor_survive_nan_inf_clipped_and_random_noise() -> None:
    modes = [MODE_PRESETS["high"], MODE_PRESETS["audible"]]
    demod = StreamDemodulator(modes, sample_rate=48000, bit_ms=50, auth_key=b"test-secret")
    mon = AcousticMonitor(sample_rate=48000, decode_protocol=True, auth_key=b"test-secret")
    dash = DashboardEngine(auth_key=b"test-secret")

    rng = np.random.default_rng(1337)
    hostile_chunks = [
        np.zeros(2400, dtype=np.float64),
        np.full(2400, np.nan, dtype=np.float64),
        np.full(2400, np.inf, dtype=np.float64),
        np.full(2400, -np.inf, dtype=np.float64),
        np.where(np.arange(4800) % 2 == 0, 1.0, -1.0),
        np.clip(rng.normal(0.0, 2.5, size=9600), -5.0, 5.0),
    ]
    for chunk in hostile_chunks:
        evs = demod.feed(chunk)
        alts = mon.feed(chunk)
        res = dash.process_pcm(chunk, broadcast=False)
        assert isinstance(evs, list)
        assert isinstance(alts, list)
        assert isinstance(res["messages"], list)

    demod.flush()
    mon.flush()


def test_rs_decode_and_v2_v3_parsers_reject_hostile_crafted_blocks() -> None:
    # Unbounded / malformed RS inputs
    for bad_cw in (b"", b"abc", b"a" * 260):
        with pytest.raises(ValueError):
            rs_decode(bad_cw, 4)

    # Corrupt more than nsym // 2 bytes must fail safely cleanly without crash
    enc = bytearray(rs_encode(b"SECRET_PAYLOAD_01", 8))
    for i in range(6):
        enc[i] ^= 0x55
    with pytest.raises(ValueError):
        rs_decode(bytes(enc), 8)

    band = BandDemodulator(MODE_PRESETS["audible"], auth_key=b"key-123")
    band._parity_len = fec_parity_len(12)

    # Craft bogus CRC-16 body across v2, v2-MF, v3
    for sync_kind, ver in ((2, 2), (4, 2), (3, 3)):
        band._sync_kind = sync_kind
        band._frame_version = ver
        body = bytes(range(12 + 2 + band._parity_len))
        ev = band._decode_rs_body(body, 12, snr=4.0)
        assert ev.kind == "frame_crc_err"

    # Craft valid CRC-16 but malformed short/bogus v2-MF header
    band._sync_kind = 4
    bad_mf = b"\x00\x01\x05\x02\x00\x00PAYLOAD"  # chunk_idx=5 >= chunk_total=2
    crc = crc16_ccitt(bad_mf)
    ev_mf = band._build_v2_mf_event(bad_mf, crc, crc, 0, snr=5.0)
    assert ev_mf.kind == "frame_crc_err"
    assert "metadata" in ev_mf.note

    # Craft valid CRC-16 but reserved flags set on v3 frame
    band._sync_kind = 3
    bad_v3 = b"\x80\x00\x00\x00\x01PAYLOAD_DATA_TAG1"
    crc_v3 = crc16_ccitt(bad_v3)
    ev_v3 = band._build_v3_event(bad_v3, crc_v3, crc_v3, 0, snr=5.0)
    assert ev_v3.kind == "frame_crc_err"
    assert ev_v3.auth_status == "UNVERIFIED"
    assert "reserved flags" in ev_v3.note


def test_fuzz_demodulator_bit_level_and_bounded_memory() -> None:
    """Bombard locked demodulator with crafted extreme bitstreams & verify bounded memory."""
    band = BandDemodulator(MODE_PRESETS["audible"])
    rng = np.random.default_rng(999)

    tracemalloc.start()
    snap_before = tracemalloc.take_snapshot()
    try:
        for _trial in range(120):
            band.reset_to_search()
            band._state = "LOCKED"
            band._sync_kind = int(rng.choice([1, 2, 3, 4]))
            band._frame_version = 3 if band._sync_kind == 3 else (1 if band._sync_kind == 1 else 2)
            # Force random bit sequences including extreme lengths (LEN=255/0)
            bits = rng.integers(0, 2, size=512).tolist()
            for bit in bits:
                band._consume_locked_bit(int(bit), snr=5.0)
                assert len(band._frame_bits) <= 4096
        snap_after = tracemalloc.take_snapshot()
    finally:
        tracemalloc.stop()

    delta_bytes = sum(stat.size_diff for stat in snap_after.compare_to(snap_before, "lineno") if stat.size_diff > 0)
    assert delta_bytes < 5 * 1024 * 1024


def test_multiframe_assembler_bounds_partial_floods_and_sanitizes_ansi() -> None:
    assembler = MessageAssembler(max_active=8)
    mode = MODE_PRESETS["audible"]
    for flood_id in range(200):
        ev = ReceiverEvent(
            kind="frame_ok",
            mode=mode,
            payload_bytes=b"\x1b[31mFAKE\x07\x00PAYLOAD",
            crc_actual=0x1234,
            crc_expected=0x1234,
            frame_version=2,
            msg_id=flood_id,
            chunk_index=0,
            chunk_total=255,
            msg_crc16=0xABCD,
        )
        assembler.ingest(ev)
    assert len(assembler._active) == 8

    # ANSI/control bytes must be stripped cleanly by printable_text
    cleaned = printable_text("\x1b[2J\x1b[31mATTACK\r\n\x07PAYLOAD\x7fOK")
    assert "\x1b" not in cleaned
    assert "\x07" not in cleaned
    assert "\r" not in cleaned
    assert "\n" not in cleaned
    assert "PAYLOAD" in cleaned


def test_read_wav_rejects_crafted_oversized_or_malformed_headers(tmp_path: Path) -> None:
    valid = tmp_path / "ok.wav"
    with wave.open(str(valid), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(48000)
        wf.writeframes(b"\x00\x00" * 100)
    raw = bytearray(valid.read_bytes())

    # Craft nframes / data chunk size = 0x7FFFFFF0 (~2.14B frames -> would OOM without guard)
    crafted = tmp_path / "bomb.wav"
    raw_bomb = bytearray(raw)
    raw_bomb[40:44] = (0x7FFFFFF0).to_bytes(4, "little")
    crafted.write_bytes(bytes(raw_bomb))
    with pytest.raises(ValueError, match="frame limit"):
        read_wav(crafted)

    # Craft invalid channel count (e.g. 24 channels)
    raw_ch = bytearray(raw)
    raw_ch[22:24] = (24).to_bytes(2, "little")
    bad_ch = tmp_path / "bad_ch.wav"
    bad_ch.write_bytes(bytes(raw_ch))
    with pytest.raises(ValueError, match="channel"):
        read_wav(bad_ch)

    # Craft invalid tiny header
    tiny = tmp_path / "tiny.wav"
    tiny.write_bytes(b"RIFF1234")
    with pytest.raises((wave.Error, ValueError)):
        read_wav(tiny)


def test_config_file_permissions_and_key_exposure_warnings(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    cfg_path = tmp_path / "secret_cfg.toml"
    save_config(SonicShieldConfig(), cfg_path)
    if sys.platform != "win32":
        mode = stat.S_IMODE(os.stat(cfg_path).st_mode)
        assert (mode & 0o077) == 0

    key_path = tmp_path / "weak.psk"
    key_path.write_bytes(b"supersecret\n")
    if sys.platform != "win32":
        os.chmod(key_path, 0o644)

    with caplog.at_level(logging.WARNING):
        ns_cli = SimpleNamespace(key="inline-psk", key_file=None)
        assert resolve_auth_key(ns_cli) == b"inline-psk"  # type: ignore[arg-type]
        assert any("process list" in rec.message for rec in caplog.records)

        caplog.clear()
        ns_file = SimpleNamespace(key=None, key_file=key_path)
        assert resolve_auth_key(ns_file) == b"supersecret"  # type: ignore[arg-type]
        if sys.platform != "win32":
            assert any("chmod 600" in rec.message for rec in caplog.records)


def test_rs_header_parity_constant_remains_intact() -> None:
    assert FEC_HEADER_PARITY == 2


def test_source_ast_security_invariants() -> None:
    """Enforce zero shell=True, eval/exec, pickle/marshal, or tempfile.mktemp across src/."""
    import ast

    src_root = Path(__file__).resolve().parent.parent / "src" / "sonicshield_lab"
    forbidden_funcs = {"eval", "exec"}
    forbidden_attrs = {("os", "system"), ("os", "popen"), ("pickle", "load"), ("pickle", "loads"), ("marshal", "loads"), ("tempfile", "mktemp")}

    for py_path in sorted(src_root.rglob("*.py")):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in forbidden_funcs:
                    raise AssertionError(f"Forbidden call {node.func.id}() in {py_path}:{node.lineno}")
                if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    pair = (node.func.value.id, node.func.attr)
                    assert pair not in forbidden_attrs, f"Forbidden call {pair} in {py_path}:{node.lineno}"
                    if node.func.value.id == "subprocess" and node.func.attr in ("run", "Popen", "call", "check_output"):
                        for kw in node.keywords:
                            if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                                raise AssertionError(f"shell=True forbidden in {py_path}:{node.lineno}")
