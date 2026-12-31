#!/usr/bin/env python3
"""Automated verification tests for the Acoustic Air-Gap FSK modem and CLI tools."""

from __future__ import annotations

from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import numpy as np

from fsk_modem import (
    MODE_PRESETS,
    StreamDemodulator,
    crc8,
    encode_frame,
    synthesize_fsk_samples,
)


APP_DIR = Path(__file__).resolve().parent


def resample_linear(samples: np.ndarray, factor: float) -> np.ndarray:
    """Apply small clock-rate drift by linear resampling."""
    out_len = int(round(samples.size * factor))
    x_old = np.arange(samples.size, dtype=np.float64)
    x_new = np.linspace(0.0, samples.size - 1, out_len)
    return np.interp(x_new, x_old, samples)


class FskModemTests(unittest.TestCase):
    """Protocol, DSP, timing-lock, and acoustic channel resilience tests."""

    def test_crc8_detects_single_bit_error(self) -> None:
        msg = b"\x0eSANTA_KEY_2026"
        good = crc8(msg)
        self.assertEqual(good, crc8(msg))
        corrupted = bytearray(msg)
        corrupted[5] ^= 0x04
        self.assertNotEqual(good, crc8(bytes(corrupted)))

    def test_roundtrip_both_modes_and_phase_offsets(self) -> None:
        payload = b"SANTA_KEY_2026"
        for mode_name in ("high", "audible"):
            mode = MODE_PRESETS[mode_name]
            tone = synthesize_fsk_samples(payload, mode, sample_rate=48000, bit_ms=50)
            for offset_ms in (0, 7, 13, 23, 37, 49):
                lead = np.zeros(round(48000 * offset_ms / 1000.0), dtype=np.float64)
                audio = np.concatenate([lead, tone])
                demod = StreamDemodulator([mode], sample_rate=48000, bit_ms=50)
                events = demod.feed(audio) + demod.flush()
                ok_events = [e for e in events if e.kind == "frame_ok"]
                byte_events = [e for e in events if e.kind == "byte"]
                self.assertEqual(
                    len(ok_events),
                    1,
                    f"Expected 1 frame_ok for mode={mode_name} offset={offset_ms}ms, got {events}",
                )
                self.assertEqual(ok_events[0].payload_bytes, payload)
                self.assertEqual("".join(e.char for e in byte_events), "SANTA_KEY_2026")

    def test_44100_sample_rate_alignment(self) -> None:
        payload = b"CYBER_XMAS_44K"
        mode = MODE_PRESETS["high"]
        audio = synthesize_fsk_samples(payload, mode, sample_rate=44100, bit_ms=50)
        demod = StreamDemodulator([mode], sample_rate=44100, bit_ms=50)
        events = demod.feed(audio) + demod.flush()
        ok = [e for e in events if e.kind == "frame_ok"]
        self.assertEqual(len(ok), 1)
        self.assertEqual(ok[0].payload_bytes, payload)

    def test_noisy_echo_and_clock_drift_channel(self) -> None:
        rng = np.random.default_rng(42)
        payload = b"SANTA_KEY_2026"
        for mode_name in ("high", "audible"):
            mode = MODE_PRESETS[mode_name]
            clean = synthesize_fsk_samples(payload, mode, sample_rate=48000, bit_ms=50, volume=0.7)
            # Simulate slight crystal clock drift (+0.12%) and multipath room echoes.
            drifted = resample_linear(clean, 1.0012)
            echo_12ms = int(0.012 * 48000)
            echo_25ms = int(0.025 * 48000)
            room = np.zeros(drifted.size + echo_25ms + 1200, dtype=np.float64)
            room[500 : 500 + drifted.size] += drifted * 0.45
            room[500 + echo_12ms : 500 + echo_12ms + drifted.size] += drifted * 0.16
            room[500 + echo_25ms : 500 + echo_25ms + drifted.size] += drifted * 0.08
            room += rng.normal(0.0, 0.04, size=room.size)

            demod = StreamDemodulator([mode], sample_rate=48000, bit_ms=50)
            events = demod.feed(room) + demod.flush()
            ok = [e for e in events if e.kind == "frame_ok"]
            self.assertEqual(len(ok), 1, f"Failed channel stress test for {mode_name}: {events}")
            self.assertEqual(ok[0].payload_bytes, payload)

    def test_auto_dual_band_back_to_back_without_cross_lock(self) -> None:
        high_audio = synthesize_fsk_samples(b"SILENT_MSG_01", MODE_PRESETS["high"])
        gap = np.zeros(24000, dtype=np.float64)  # 0.5s pause
        audible_audio = synthesize_fsk_samples(b"AUDIBLE_MSG_02", MODE_PRESETS["audible"])
        combined = np.concatenate([high_audio, gap, audible_audio])

        demod = StreamDemodulator(
            [MODE_PRESETS["high"], MODE_PRESETS["audible"]],
            sample_rate=48000,
            bit_ms=50,
            exclusive_lock=True,
        )
        events = demod.feed(combined) + demod.flush()
        ok = [(e.mode.name, e.payload_bytes) for e in events if e.kind == "frame_ok"]
        self.assertEqual(
            ok,
            [("high", b"SILENT_MSG_01"), ("audible", b"AUDIBLE_MSG_02")],
        )

    def test_crc_mismatch_and_carrier_loss_recovery(self) -> None:
        mode = MODE_PRESETS["audible"]
        # 1) Truncated transmission should hit sync_lost and recover for the next frame.
        full = synthesize_fsk_samples(b"SANTA_KEY_2026", mode)
        truncated = full[: len(full) // 2]
        silence = np.zeros(48000, dtype=np.float64)
        valid_next = synthesize_fsk_samples(b"RECOVERED_OK", mode)

        demod = StreamDemodulator([mode], sample_rate=48000, bit_ms=50)
        events = demod.feed(np.concatenate([truncated, silence, valid_next])) + demod.flush()
        kinds = [e.kind for e in events]
        self.assertIn("sync_lost", kinds)
        ok = [e.payload_bytes for e in events if e.kind == "frame_ok"]
        self.assertEqual(ok, [b"RECOVERED_OK"])

        # 2) Corrupted payload bit yields frame_crc_err.
        payload = b"HELLO"
        tone = synthesize_fsk_samples(payload, mode, sample_rate=48000, bit_ms=50, warmup_ms=400)
        bit_samples = 2400
        # Target payload bit 10 (after 400ms warmup + 24 sync bits + 8 len bits = 32 bits).
        target_bit_index = 32 + 10
        start = round(48000 * 0.400) + target_bit_index * bit_samples
        end = start + bit_samples
        frame_bits = encode_frame(payload)
        flipped_freq = mode.f0 if frame_bits[target_bit_index] == 1 else mode.f1
        t_patch = np.arange(bit_samples, dtype=np.float64) / 48000.0
        tone_corrupted = tone.copy()
        tone_corrupted[start:end] = 0.85 * np.sin(2.0 * np.pi * flipped_freq * t_patch)

        demod_err = StreamDemodulator([mode], sample_rate=48000, bit_ms=50)
        err_events = demod_err.feed(tone_corrupted) + demod_err.flush()
        crc_errs = [e for e in err_events if e.kind == "frame_crc_err"]
        self.assertEqual(len(crc_errs), 1)
        self.assertNotEqual(crc_errs[0].crc_actual, crc_errs[0].crc_expected)

    def test_spectral_tilt_rumble_and_no_false_sync(self) -> None:
        rng = np.random.default_rng(7)
        # 1) 4 seconds of loud 450 Hz room rumble + broadband noise must not falsely trigger sync.
        t_idle = np.arange(48000 * 4, dtype=np.float64) / 48000.0
        rumble = (
            0.35 * np.sin(2.0 * np.pi * 450.0 * t_idle)
            + 0.20 * np.sin(2.0 * np.pi * 520.0 * t_idle)
            + rng.normal(0.0, 0.05, size=t_idle.size)
        )
        demod_idle = StreamDemodulator([MODE_PRESETS["high"], MODE_PRESETS["audible"]])
        idle_events = demod_idle.feed(rumble) + demod_idle.flush()
        self.assertEqual(idle_events, [], f"Unexpected false sync on room rumble: {idle_events}")

        # 2) Strong low-freq rumble + -9 dB high-tone attenuation (f1 tilt) still decodes cleanly.
        mode = MODE_PRESETS["audible"]
        payload = b"SANTA_KEY_2026"
        clean = synthesize_fsk_samples(payload, mode, sample_rate=48000, bit_ms=50, volume=0.6)
        # Apply a linear spectral tilt attenuating frequencies above 2 kHz.
        spec = np.fft.rfft(clean)
        freqs = np.fft.rfftfreq(clean.size, 1.0 / 48000.0)
        tilt = np.where(freqs > 2200.0, 0.35, 1.0)
        tilted = np.fft.irfft(spec * tilt, n=clean.size)
        t_sig = np.arange(tilted.size, dtype=np.float64) / 48000.0
        combined = (
            tilted
            + 0.30 * np.sin(2.0 * np.pi * 480.0 * t_sig)
            + rng.normal(0.0, 0.03, size=tilted.size)
        )
        demod = StreamDemodulator([MODE_PRESETS["high"], MODE_PRESETS["audible"]])
        events = demod.feed(combined) + demod.flush()
        ok = [e for e in events if e.kind == "frame_ok"]
        self.assertEqual(len(ok), 1, f"Failed tilted+rumble decode: {events}")
        self.assertEqual(ok[0].payload_bytes, payload)

    def test_crc16_ccitt_check_value(self) -> None:
        from fsk_modem import crc16_ccitt

        self.assertEqual(crc16_ccitt(b"123456789"), 0x29B1)
        self.assertNotEqual(crc16_ccitt(b"123456780"), 0x29B1)

    def test_reed_solomon_corrects_up_to_t_and_rejects_beyond(self) -> None:
        from fsk_modem import FEC_HEADER_PARITY, ReedSolomonError, rs_decode, rs_encode

        data = b"CYBER_SAFETY_CLASS_8"
        nsym = 6  # t = 3
        cw = rs_encode(data, nsym)
        decoded, fixed = rs_decode(cw, nsym)
        self.assertEqual(decoded, data)
        self.assertEqual(fixed, 0)

        # Corrects 1, 2, and 3 corrupted bytes across data and parity positions.
        for positions in ([0], [2, 19], [1, 10, len(cw) - 1]):
            corrupted = bytearray(cw)
            for idx, pos in enumerate(positions):
                corrupted[pos] ^= 0x55 + idx * 17
            repaired, n_err = rs_decode(bytes(corrupted), nsym)
            self.assertEqual(repaired, data)
            self.assertEqual(n_err, len(positions))

        # Rejects t + 1 = 4 corrupted bytes.
        too_bad = bytearray(cw)
        for pos in (0, 4, 12, len(cw) - 2):
            too_bad[pos] ^= 0xA3
        with self.assertRaises(ReedSolomonError):
            rs_decode(bytes(too_bad), nsym)

        # Header RS(3, 1) repairs 1 error and rejects 2.
        hdr = rs_encode(bytes([42]), FEC_HEADER_PARITY)
        for pos in range(len(hdr)):
            bad_hdr = bytearray(hdr)
            bad_hdr[pos] ^= 0x7F
            rep_hdr, hdr_errs = rs_decode(bytes(bad_hdr), FEC_HEADER_PARITY)
            self.assertEqual(rep_hdr, bytes([42]))
            self.assertEqual(hdr_errs, 1)
        bad_hdr2 = bytearray(hdr)
        bad_hdr2[0] ^= 0x11
        bad_hdr2[1] ^= 0x22
        with self.assertRaises(ReedSolomonError):
            rs_decode(bytes(bad_hdr2), FEC_HEADER_PARITY)

    def test_v2_fec_roundtrips_ascii_emoji_and_long_payload(self) -> None:
        from fsk_modem import frame_layout

        pre_v1, pay_v1, tr_v1 = frame_layout(10, fec=False)
        pre_v2, pay_v2, tr_v2 = frame_layout(10, fec=True)
        self.assertEqual((pre_v1, pay_v1, tr_v1), (32, 80, 8))
        self.assertEqual((pre_v2, pay_v2, tr_v2), (48, 80, 64))

        long_msg = ("CyberSafety2026_" * 8)[:112].encode("utf-8")
        payloads = [
            b"SANTA_KEY_2026",
            "🎄🎅🔐 Cyber-Safety!".encode("utf-8"),
            long_msg,
        ]
        for mode_name in ("high", "audible"):
            mode = MODE_PRESETS[mode_name]
            for payload in payloads:
                audio = synthesize_fsk_samples(payload, mode, sample_rate=48000, bit_ms=50, fec=True)
                seen_metrics = []
                demod = StreamDemodulator([mode], sample_rate=48000, bit_ms=50)
                demod.demodulators[0].metrics_sink = seen_metrics.append
                events = demod.feed(audio) + demod.flush()
                ok = [e for e in events if e.kind == "frame_ok"]
                byte_evs = [e for e in events if e.kind == "byte"]
                self.assertEqual(len(ok), 1, f"Failed v2 roundtrip mode={mode_name} len={len(payload)}")
                self.assertEqual(ok[0].payload_bytes, payload)
                self.assertEqual(ok[0].frame_version, 2)
                self.assertEqual(ok[0].crc_bits, 16)
                self.assertEqual(ok[0].fec_corrected, 0)
                self.assertEqual(bytes(e.raw_byte for e in byte_evs), payload)
                self.assertTrue(seen_metrics)
                self.assertGreater(max(m.snr0 for m in seen_metrics), 5.0)
                self.assertGreater(max(m.snr1 for m in seen_metrics), 5.0)

    def test_v2_fec_repairs_dropout(self) -> None:
        mode = MODE_PRESETS["audible"]
        payload = b"SANTA_KEY_2026"
        drop_len = round(48000 * 0.20)  # 200 ms silence dropout at identical payload offset

        rng = np.random.default_rng(7)
        clean_v1 = synthesize_fsk_samples(payload, mode, sample_rate=48000, bit_ms=50, volume=0.7, fec=False)
        bad_v1 = clean_v1.copy()
        v1_start = round(48000 * 4.15)
        bad_v1[v1_start : v1_start + drop_len] = 0.0
        bad_v1 += rng.normal(0.0, 0.06, size=bad_v1.size)
        ev_v1 = StreamDemodulator([mode], sample_rate=48000, bit_ms=50).feed(bad_v1)
        self.assertEqual([e for e in ev_v1 if e.kind == "frame_ok"], [])
        self.assertEqual(len([e for e in ev_v1 if e.kind == "frame_crc_err"]), 1)

        rng = np.random.default_rng(7)
        clean_v2 = synthesize_fsk_samples(payload, mode, sample_rate=48000, bit_ms=50, volume=0.7, fec=True)
        bad_v2 = clean_v2.copy()
        v2_start = round(48000 * 4.95)
        bad_v2[v2_start : v2_start + drop_len] = 0.0
        bad_v2 += rng.normal(0.0, 0.06, size=bad_v2.size)
        demod = StreamDemodulator([mode], sample_rate=48000, bit_ms=50)
        events = demod.feed(bad_v2) + demod.flush()
        ok = [e for e in events if e.kind == "frame_ok"]
        self.assertEqual(len(ok), 1, f"Expected FEC to repair 200 ms dropout, got {events}")
        self.assertEqual(ok[0].payload_bytes, payload)
        self.assertEqual(ok[0].frame_version, 2)
        self.assertEqual(ok[0].crc_bits, 16)
        self.assertGreater(ok[0].fec_corrected, 0)

    def test_v1_and_v2_coexistence_in_one_stream(self) -> None:
        gap = np.zeros(24000, dtype=np.float64)
        f1 = synthesize_fsk_samples(b"PLAIN_V1_HIGH", MODE_PRESETS["high"], fec=False)
        f2 = synthesize_fsk_samples(b"FEC_V2_AUDIBLE", MODE_PRESETS["audible"], fec=True)
        f3 = synthesize_fsk_samples(b"PLAIN_V1_AUD", MODE_PRESETS["audible"], fec=False)
        stream = np.concatenate([f1, gap, f2, gap, f3])

        demod = StreamDemodulator([MODE_PRESETS["high"], MODE_PRESETS["audible"]])
        events = demod.feed(stream) + demod.flush()
        ok = [e for e in events if e.kind == "frame_ok"]
        self.assertEqual(
            [(e.mode.name, e.frame_version, e.crc_bits, e.payload_bytes) for e in ok],
            [
                ("high", 1, 8, b"PLAIN_V1_HIGH"),
                ("audible", 2, 16, b"FEC_V2_AUDIBLE"),
                ("audible", 1, 8, b"PLAIN_V1_AUD"),
            ],
        )


class CliEndToEndTests(unittest.TestCase):
    """End-to-end subprocess verification of airgap_tx.py and airgap_rx.py."""

    def test_cli_tx_to_rx_wav_loopback(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            for mode_name, msg in (("high", "SANTA_KEY_2026"), ("audible", "CYBER_XMAS_2026")):
                wav_path = Path(tmpdir) / f"{mode_name}.wav"
                tx_proc = subprocess.run(
                    [
                        sys.executable,
                        str(APP_DIR / "airgap_tx.py"),
                        msg,
                        "--mode",
                        mode_name,
                        "--save-wav",
                        str(wav_path),
                        "--no-play",
                        "--no-color",
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertIn(msg, tx_proc.stdout)
                self.assertTrue(wav_path.exists())

                rx_proc = subprocess.run(
                    [
                        sys.executable,
                        str(APP_DIR / "airgap_rx.py"),
                        "--mode",
                        "auto",
                        "--wav",
                        str(wav_path),
                        "--plain",
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                self.assertIn(f"SYNC_LOCKED mode={mode_name}", rx_proc.stdout)
                self.assertIn(f"FRAME_OK mode={mode_name}", rx_proc.stdout)
                self.assertIn(f"text='{msg}'", rx_proc.stdout)

    def test_interactive_typing_and_sentence_chunking(self) -> None:
        from airgap_tx import split_text_chunks

        long_sentence = "Sound waves carry this sentence cleanly! " * 8  # > 300 bytes
        chunks = split_text_chunks(long_sentence, max_bytes=100)
        self.assertGreater(len(chunks), 3)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.encode("utf-8")), 100)
        self.assertEqual("".join(chunks), long_sentence)

        # Interactive prompt switches modes and transmits typed sentences cleanly.
        proc = subprocess.run(
            [sys.executable, str(APP_DIR / "airgap_tx.py"), "--interactive", "--no-play", "--no-color"],
            input=":high\nHello stage audience!\n:audible\nSound check 123\n:quit\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        self.assertIn("Switched to High-Freq Stage", proc.stdout)
        self.assertIn("'Hello stage audience!'", proc.stdout)
        self.assertIn("Switched to Audible Modem", proc.stdout)
        self.assertIn("'Sound check 123'", proc.stdout)

        # Full multi-word sentence round-trip via CLI WAV loopback.
        sentence = "Hello! Sending a complete sentence through sound waves 2026."
        with tempfile.TemporaryDirectory() as tmpdir:
            wav_path = Path(tmpdir) / "sentence.wav"
            subprocess.run(
                [
                    sys.executable,
                    str(APP_DIR / "airgap_tx.py"),
                    sentence,
                    "--save-wav",
                    str(wav_path),
                    "--no-play",
                    "--no-color",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            rx_proc = subprocess.run(
                [
                    sys.executable,
                    str(APP_DIR / "airgap_rx.py"),
                    "--wav",
                    str(wav_path),
                    "--plain",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertIn(f"text='{sentence}'", rx_proc.stdout)


class TerminalUiTests(unittest.TestCase):
    """Cybersecurity HUD layout, ANSI clipping, sanitization, and TX console tests."""

    def test_ansi_helpers_and_escape_sanitization(self) -> None:
        from terminal_ui import (
            FG_CYAN,
            FG_MATRIX,
            RESET,
            clip_ansi,
            format_hex_ascii_lines,
            pad_ansi,
            paint,
            sanitize_terminal_text,
            visible_len,
        )

        styled = paint("LOCKED", FG_CYAN, use_color=True) + ":" + paint("OK", FG_MATRIX, use_color=True)
        self.assertEqual(visible_len(styled), 9)
        clipped = clip_ansi(styled, 4)
        self.assertEqual(visible_len(clipped), 4)
        self.assertTrue(clipped.endswith(RESET))
        padded = pad_ansi(styled, 12)
        self.assertEqual(visible_len(padded), 12)

        # Untrusted acoustic payload containing terminal escape injection must be neutralized.
        evil = "OK\x1b[2J\x1b[31mFAKE\r\n"
        safe = sanitize_terminal_text(evil)
        self.assertNotIn("\x1b", safe)
        self.assertNotIn("\n", safe)
        self.assertIn("OK", safe)

        rows = format_hex_ascii_lines(b"ABC", bytes_per_row=8, max_rows=2, expected_len=5)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "0000")
        self.assertTrue(rows[0][1].startswith("41 42 43 .. .."))
        self.assertEqual(rows[0][2], "ABC     ")

    def test_ui_kit_unicode_width_meters_and_boxes(self) -> None:
        from ui_kit import (
            FG_CRIMSON,
            FG_CYAN,
            FG_MATRIX,
            box_bot,
            box_row,
            box_rule,
            box_split_row,
            box_split_rule,
            box_top,
            display_width,
            fit_width,
            paint,
            printable_text,
            wrap_text,
            zoned_meter,
        )

        # Emoji & CJK count as 2 cells; combining accent counts as 0.
        self.assertEqual(display_width("🎄"), 2)
        self.assertEqual(display_width("中文"), 4)
        self.assertEqual(display_width("café"), 4)
        self.assertEqual(display_width("cafe\u0301"), 4)

        # fit_width clips cleanly without splitting wide glyphs or exceeding target width.
        fitted_emoji = fit_width("🎄🎅🔐ABC", 5)
        self.assertEqual(display_width(fitted_emoji), 5)
        self.assertEqual(fitted_emoji, "🎄🎅 ")
        fitted_ell = fit_width("Hello 中文 world", 10, ellipsis="…")
        self.assertEqual(display_width(fitted_ell), 10)
        self.assertEqual(fitted_ell, "Hello 中… ")
        fitted_ell_exact = fit_width("Hello world!!", 10, ellipsis="…")
        self.assertEqual(display_width(fitted_ell_exact), 10)
        self.assertEqual(fitted_ell_exact, "Hello wor…")

        # wrap_text respects display cell width for emoji and CJK.
        wrapped = wrap_text("🎄" * 10 + " 中文测试", 10)
        for line in wrapped:
            self.assertLessEqual(display_width(line), 10)

        # printable_text strips CSI/OSC escapes and replaces control bytes.
        raw = "HI\x1b[2J\x1b]0;bad\x07\x00\x0bEND"
        cleaned = printable_text(raw)
        self.assertNotIn("\x1b", cleaned)
        self.assertNotIn("\x07", cleaned)
        self.assertNotIn("\x00", cleaned)
        self.assertIn("HI", cleaned)
        self.assertIn("END", cleaned)

        # zoned_meter supports both truecolor zones and monochrome fallback.
        mono_m = zoned_meter(0.95, 10, use_color=False)
        self.assertNotIn("\x1b", mono_m)
        self.assertEqual(display_width(mono_m), 10)
        color_m = zoned_meter(0.95, 10, use_color=True)
        self.assertIn(FG_MATRIX, color_m)
        self.assertIn(FG_CRIMSON, color_m)
        self.assertEqual(display_width(color_m), 10)

        # Pure box lines align identically across 80/100/120 with emoji + CJK payloads.
        for width in (80, 100, 120):
            for use_color in (False, True):
                left_w = 44
                right_w = width - 4 - 3 - left_w
                sample_lines = [
                    box_top(width, use_color=use_color),
                    box_row(
                        f"PAYLOAD 🎄 日本語 cafe\u0301 {paint('OK', FG_CYAN, use_color=use_color)}",
                        width,
                        use_color=use_color,
                    ),
                    box_rule("SECTION", width, use_color=use_color),
                    box_split_rule("LEFT", "RIGHT", left_w, right_w, use_color=use_color),
                    box_split_row("🎄 0000: 41 42", "EVENT OK", left_w, right_w, use_color=use_color),
                    box_rule("LOG", width, join_char="╧", join_left_w=left_w, use_color=use_color),
                    box_bot(width, use_color=use_color),
                ]
                for ln in sample_lines:
                    self.assertEqual(display_width(ln), width)
                    if not use_color:
                        self.assertNotIn("\x1b", ln)

    def test_receiver_hud_alignment_and_sanitization(self) -> None:
        from airgap_rx import HudRenderer, ReceiverUiState, apply_events, record_metrics
        from fsk_modem import BandMetrics, ReceiverEvent
        from terminal_ui import visible_len

        ui = ReceiverUiState()
        m_high = BandMetrics(
            mode=MODE_PRESETS["high"],
            e0=10.0,
            e1=90.0,
            noise_floor=4.5,
            snr=20.0,
            score=0.80,
            spectrum_bins=[0.1, 0.3, 0.8, 0.2] * 5,
        )
        m_aud = BandMetrics(
            mode=MODE_PRESETS["audible"],
            e0=2.5,
            e1=2.1,
            noise_floor=2.0,
            snr=1.25,
            score=-0.05,
            spectrum_bins=[0.05] * 20,
        )
        for _ in range(6):
            record_metrics(ui, [m_high, m_aud])

        apply_events(
            ui,
            [
                ReceiverEvent(kind="sync_locked", mode=MODE_PRESETS["high"], snr=20.0),
                ReceiverEvent(
                    kind="frame_ok",
                    mode=MODE_PRESETS["high"],
                    expected_len=11,
                    payload_bytes=b"OK\x1b[2J_HACK",
                    crc_actual=0xAB,
                    crc_expected=0xAB,
                    snr=20.0,
                ),
            ],
            plain=False,
        )

        for cols, rows in ((120, 38), (80, 24), (56, 20)):
            for use_color in (False, True):
                hud = HudRenderer("pw-record", 48000, 50, use_color=use_color)
                frame = hud.render_frame(ui, [m_high, m_aud], cols=cols, rows=rows)
                body = frame.removeprefix("\x1b[H").removesuffix("\x1b[J")
                rendered_lines = body.split("\n")
                self.assertLessEqual(len(rendered_lines), rows)
                box_widths = {
                    visible_len(line.removesuffix("\x1b[K")) for line in rendered_lines[:-1]
                }
                self.assertEqual(len(box_widths), 1)
                self.assertNotIn("\x1b[2J", body)
                if cols >= 94:
                    self.assertIn("PACKET DISSECTOR", body)
                    self.assertIn("SIGINT EVENT LOG", body)

    def test_tx_console_banner_and_commands(self) -> None:
        from airgap_tx import _describe_tx_phase, parse_args, render_tx_banner

        banner = render_tx_banner(
            MODE_PRESETS["high"],
            parse_args([]),
            ["/usr/bin/pw-play"],
            use_color=False,
            cols=84,
        )
        self.assertIn("SONICSHIELD-TX // ACOUSTIC LAB MODULATOR", banner)
        self.assertIn("READY // TX LAB", banner)
        self.assertNotIn("EXFIL", banner)
        self.assertNotIn("COVERT", banner)

        bits = encode_frame(b"HI")
        phase, mod_tag, tail = _describe_tx_phase(
            0.50,
            warmup_sec=0.40,
            bit_sec=0.05,
            mode=MODE_PRESETS["high"],
            payload_text="HI",
            payload_bytes=b"HI",
            frame_bits=bits,
            checksum=0x12,
            total_sec=3.0,
        )
        self.assertTrue(phase.startswith("SYNC"))
        self.assertIn(":", mod_tag)
        self.assertIn("PREAMBLE", tail)

        proc = subprocess.run(
            [sys.executable, str(APP_DIR / "airgap_tx.py"), "--interactive", "--no-play", "--no-color"],
            input=":status\n:help\n:clear\n:quit\n",
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=True,
        )
        self.assertIn("[STATUS]", proc.stdout)
        self.assertIn("OPERATOR COMMAND MATRIX", proc.stdout)
        self.assertIn("[SESSION CLOSED]", proc.stdout)


class ReceiverFeatureTests(unittest.TestCase):
    """Tests for upgraded airgap_rx HUD layouts, link-check, UTF-8 streaming, and fake recorder."""

    def _sample_metrics(self) -> list:
        from fsk_modem import BandMetrics

        m_high = BandMetrics(
            mode=MODE_PRESETS["high"],
            e0=12.0,
            e1=110.0,
            noise_floor=5.0,
            snr=22.0,
            snr0=2.4,
            snr1=22.0,
            score=0.84,
            spectrum_bins=[0.1, 0.25, 0.9, 0.35] * 5,
        )
        m_aud = BandMetrics(
            mode=MODE_PRESETS["audible"],
            e0=3.0,
            e1=2.2,
            noise_floor=2.5,
            snr=1.2,
            snr0=1.2,
            snr1=0.9,
            score=-0.10,
            spectrum_bins=[0.06] * 20,
        )
        return [m_high, m_aud]

    def test_hud_states_sizes_unicode_badges_and_hold_timer(self) -> None:
        from airgap_rx import (
            VERIFIED_HOLD_SEC,
            HudRenderer,
            ReceiverUiState,
            apply_events,
            record_metrics,
            settle_verified_banner,
            update_level,
        )
        from fsk_modem import ReceiverEvent
        from ui_kit import display_width

        metrics = self._sample_metrics()
        sizes = ((80, 24), (100, 30), (120, 40), (56, 20))

        # 1) LISTENING state + clipping warning + 6 history entries with emoji/CJK/accents.
        ui = ReceiverUiState()
        for _ in range(6):
            record_metrics(ui, metrics)
        update_level(ui, np.ones(1024, dtype=np.float64), live=True, now=10.0)
        self.assertIn("CLIPPING", ui.level_warn)

        unicode_payload = "Hi 🎄 日本語 cafe\u0301 \x1b[2J".encode("utf-8")
        for idx in range(6):
            apply_events(
                ui,
                [
                    ReceiverEvent(
                        kind="frame_ok",
                        mode=MODE_PRESETS["high"],
                        expected_len=len(unicode_payload),
                        payload_bytes=unicode_payload,
                        crc_actual=0x1234 if idx % 2 == 0 else 0xAB,
                        crc_expected=0x1234 if idx % 2 == 0 else 0xAB,
                        snr=18.5,
                        fec_corrected=2 if idx % 2 == 0 else 0,
                        crc_bits=16 if idx % 2 == 0 else 8,
                        frame_version=2 if idx % 2 == 0 else 1,
                    )
                ],
                plain=False,
                now=100.0,
            )

        # Hold for VERIFIED_HOLD_SEC (~6 s), then settle back to LISTENING.
        settle_verified_banner(ui, now=100.0 + VERIFIED_HOLD_SEC - 0.5)
        self.assertEqual(ui.status_tone, "ok")
        self.assertIn("DECODED & VERIFIED", ui.status_text)
        settle_verified_banner(ui, now=100.0 + VERIFIED_HOLD_SEC + 0.5)
        self.assertEqual(ui.status_tone, "idle")

        for cols, rows in sizes:
            for use_color in (False, True):
                hud = HudRenderer("parecord", 48000, 50, use_color=use_color)
                frame = hud.render_frame(ui, metrics, cols=cols, rows=rows, now=107.0)
                body = frame.removeprefix("\x1b[H").removesuffix("\x1b[J")
                lines = body.split("\n")
                self.assertLessEqual(len(lines), rows, f"Too many lines at {cols}x{rows}")
                widths = {display_width(ln.removesuffix("\x1b[K")) for ln in lines[:-1]}
                self.assertEqual(len(widths), 1, f"Misaligned border at {cols}x{rows}")
                self.assertLessEqual(display_width(lines[-1].removesuffix("\x1b[K")), cols)
                self.assertNotIn("\x1b[2J", body)
                if not use_color:
                    plain_lines = hud.render_lines(ui, metrics, cols=cols, rows=rows, now=107.0)
                    self.assertNotIn("\x1b", "\n".join(plain_lines))
                    self.assertNotRegex(body, r"\x1b\[[0-9;]*m")
                if cols >= 80:
                    self.assertIn("PK:22.0x", body)
                    self.assertIn("RS+CRC16)", body)
                if rows < 30:
                    self.assertNotIn("PACKET DISSECTOR", body)
                else:
                    self.assertIn("PACKET DISSECTOR", body)

        # 2) SYNC LOCKED on v2 FEC frame: active band LOCK, inactive band DIM.
        apply_events(
            ui,
            [
                ReceiverEvent(kind="sync_locked", mode=MODE_PRESETS["high"], snr=22.0, frame_version=2),
                ReceiverEvent(
                    kind="byte",
                    mode=MODE_PRESETS["high"],
                    char="A",
                    byte_index=1,
                    expected_len=10,
                    bits_snapshot="01000001",
                    raw_byte=0x41,
                    frame_version=2,
                ),
            ],
            plain=False,
            now=110.0,
        )
        hud_plain = HudRenderer("parecord", 48000, 50, use_color=False)
        for cols, rows in sizes:
            lines = hud_plain.render_lines(ui, metrics, cols=cols, rows=rows, now=110.0)
            self.assertLessEqual(len(lines), rows)
            text = "\n".join(lines)
            self.assertIn("SYNC LOCKED", text)
            self.assertIn("[LOCK]", text)
            self.assertIn("[DIM ]", text)
            if rows >= 30:
                self.assertIn("PAR[", text)
                self.assertIn("CRC16[", text)

        # 3) VERIFIED v2 + FEC REPAIRED + VERIFIED v1 (no duplicate CRC-8 PASS).
        apply_events(
            ui,
            [
                ReceiverEvent(
                    kind="frame_ok",
                    mode=MODE_PRESETS["high"],
                    expected_len=len(unicode_payload),
                    payload_bytes=unicode_payload,
                    crc_actual=0xBEEF,
                    crc_expected=0xBEEF,
                    snr=21.0,
                    fec_corrected=2,
                    crc_bits=16,
                    frame_version=2,
                )
            ],
            plain=False,
            now=112.0,
        )
        lines_v2 = hud_plain.render_lines(ui, metrics, cols=100, rows=30, now=112.0)
        text_v2 = "\n".join(lines_v2)
        self.assertIn("CRC-16 PASS", text_v2)
        self.assertIn("FEC REPAIRED 2 BYTES", text_v2)

        apply_events(
            ui,
            [
                ReceiverEvent(
                    kind="frame_ok",
                    mode=MODE_PRESETS["high"],
                    expected_len=4,
                    payload_bytes=b"TEST",
                    crc_actual=0x44,
                    crc_expected=0x44,
                    snr=19.0,
                    crc_bits=8,
                    frame_version=1,
                )
            ],
            plain=False,
            now=113.0,
        )
        lines_v1 = hud_plain.render_lines(ui, metrics, cols=100, rows=30, now=113.0)
        integrity_row = next(ln for ln in lines_v1 if "INTEGRITY:" in ln)
        self.assertEqual(integrity_row.count("CRC-8 PASS"), 1)

        # 4) ERROR with unrecoverable FEC note.
        apply_events(
            ui,
            [
                ReceiverEvent(
                    kind="frame_crc_err",
                    mode=MODE_PRESETS["high"],
                    expected_len=8,
                    payload_bytes=b"BADDATA!",
                    crc_actual=0x1111,
                    crc_expected=0x2222,
                    snr=8.0,
                    crc_bits=16,
                    frame_version=2,
                    note="RS could not repair",
                )
            ],
            plain=False,
            now=114.0,
        )
        err_text = "\n".join(hud_plain.render_lines(ui, metrics, cols=100, rows=30, now=114.0))
        self.assertIn("FEC UNRECOVERABLE", err_text)
        self.assertIn("FEC COULD NOT REPAIR FRAME", err_text)

    def test_incremental_utf8_and_mic_level_warnings(self) -> None:
        from airgap_rx import ReceiverUiState, apply_events, update_level
        from fsk_modem import ReceiverEvent

        ui = ReceiverUiState()
        apply_events(ui, [ReceiverEvent(kind="sync_locked", mode=MODE_PRESETS["audible"], snr=12.0)], plain=False)
        tree = "🎄".encode("utf-8")
        for idx, b in enumerate(tree, start=1):
            apply_events(
                ui,
                [
                    ReceiverEvent(
                        kind="byte",
                        mode=MODE_PRESETS["audible"],
                        char="?",
                        byte_index=idx,
                        expected_len=len(tree),
                        bits_snapshot=f"{b:08b}",
                        raw_byte=b,
                    )
                ],
                plain=False,
            )
            if idx < len(tree):
                self.assertEqual(ui.last_char, "…")
                self.assertEqual(ui.received_chars, [])
        self.assertEqual(ui.received_chars, ["🎄"])
        self.assertEqual(ui.last_char, "🎄")

        # Silence warning triggers only after >3s on live capture, not on WAV replay.
        silent = np.zeros(1024, dtype=np.float64)
        ui_wav = ReceiverUiState()
        update_level(ui_wav, silent, live=False, now=10.0)
        update_level(ui_wav, silent, live=False, now=15.0)
        self.assertEqual(ui_wav.level_warn, "")

        ui_live = ReceiverUiState()
        update_level(ui_live, silent, live=True, now=10.0)
        self.assertEqual(ui_live.level_warn, "")
        update_level(ui_live, silent, live=True, now=13.5)
        self.assertIn("NO AUDIO", ui_live.level_warn)

        update_level(ui_live, np.ones(512, dtype=np.float64), live=True, now=14.0)
        self.assertIn("CLIPPING", ui_live.level_warn)

    def test_link_check_verdicts_and_cli_wav_check(self) -> None:
        from airgap_rx import BandCheck, classify_link, format_check_report, ReceiverUiState
        from fsk_modem import synthesize_calibration_samples, write_wav

        self.assertEqual(classify_link(8.0, 7.0, 1.0), "GOOD")
        self.assertEqual(classify_link(4.0, 7.0, 0.0), "MARGINAL")
        self.assertIn("WEAK", classify_link(10.0, 1.0, None))
        self.assertEqual(classify_link(1.1, 1.0, None), "NO SIGNAL")
        self.assertIn("tilt", classify_link(8.0, 7.0, 12.0))

        b_high = BandCheck(mode=MODE_PRESETS["high"], best0=4.2, best1=3.5, e0_at_best=10.0, e1_at_best=9.0)
        b_aud = BandCheck(mode=MODE_PRESETS["audible"], best0=1.0, best1=1.0)
        report = format_check_report([b_high, b_aud], ReceiverUiState(), 2.2)
        self.assertIn("--bit-ms 100", report)
        self.assertIn("--fec", report)

        with tempfile.TemporaryDirectory() as tmp:
            cal_wav = Path(tmp) / "cal.wav"
            silent_wav = Path(tmp) / "silent.wav"
            sig = synthesize_calibration_samples(MODE_PRESETS["audible"], sample_rate=48000, tone_ms=1000)
            write_wav(cal_wav, sig, 48000)
            write_wav(silent_wav, np.zeros(48000, dtype=np.float64), 48000)

            good_proc = subprocess.run(
                [sys.executable, str(APP_DIR / "airgap_rx.py"), "--check", "--wav", str(cal_wav)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(good_proc.returncode, 0, good_proc.stdout + good_proc.stderr)
            self.assertIn("GOOD", good_proc.stdout)

            bad_proc = subprocess.run(
                [sys.executable, str(APP_DIR / "airgap_rx.py"), "--check", "--wav", str(silent_wav)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(bad_proc.returncode, 1)
            self.assertIn("NO SIGNAL", bad_proc.stdout)

    @unittest.skipIf(sys.platform == "win32", "Uses POSIX shell script fake parecord")
    def test_receiver_validation_errors_and_fake_recorder_subprocess(self) -> None:
        import os
        import stat
        from fsk_modem import write_wav

        # Argument validation bounds & mutually exclusive flags.
        bad_invocations = [
            ["--snr", "0.5"],
            ["--bit-ms", "5"],
            ["--check-seconds", "1"],
            ["--record", "out.wav", "--wav", "in.wav"],
            ["--f0", "1500"],
        ]
        for bad_args in bad_invocations:
            proc = subprocess.run(
                [sys.executable, str(APP_DIR / "airgap_rx.py"), *bad_args],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc.returncode, 0, f"Expected failure for {bad_args}")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_bin = tmp_path / "bin"
            fake_bin.mkdir()
            fake_parecord = fake_bin / "parecord"
            wav_in = tmp_path / "stream.wav"
            wav_rec = tmp_path / "recorded.wav"

            lead = np.zeros(int(48000 * 0.2), dtype=np.float64)
            sig = synthesize_fsk_samples(
                b"LIVE_MIC_FEC_OK",
                MODE_PRESETS["audible"],
                sample_rate=48000,
                bit_ms=40,
                fec=True,
            )
            tail = np.zeros(int(48000 * 0.4), dtype=np.float64)
            write_wav(wav_in, np.concatenate([lead, sig, tail]), 48000)

            fake_parecord.write_text(
                "#!/usr/bin/env python3\n"
                "import os, sys, time, wave\n"
                "mode = os.environ.get('FAKE_MODE', 'ok')\n"
                "if mode == 'fail':\n"
                "    sys.stderr.write('simulated device open failure\\n')\n"
                "    sys.exit(3)\n"
                "if mode == 'chatty':\n"
                "    # Exceed typical 64 KB pipe buffer to prove stderr temp-file never stalls capture.\n"
                "    sys.stderr.write(('ALSA overrun warning\\n' * 16000))\n"
                "    sys.stderr.flush()\n"
                "wav_path = os.environ['FAKE_WAV']\n"
                "with wave.open(wav_path, 'rb') as wf:\n"
                "    while True:\n"
                "        chunk = wf.readframes(1920)\n"
                "        if not chunk:\n"
                "            break\n"
                "        sys.stdout.buffer.write(chunk)\n"
                "        sys.stdout.buffer.flush()\n"
                "        if mode == 'ok':\n"
                "            time.sleep(0.01)\n",
                encoding="utf-8",
            )
            fake_parecord.chmod(fake_parecord.stat().st_mode | stat.S_IXUSR)

            base_env = os.environ.copy()
            base_env["PATH"] = f"{fake_bin}:{base_env.get('PATH', '')}"
            base_env["FAKE_WAV"] = str(wav_in)

            # 1) Live streaming + --record + replay of recorded WAV.
            env_ok = {**base_env, "FAKE_MODE": "ok"}
            proc_live = subprocess.run(
                [
                    sys.executable,
                    str(APP_DIR / "airgap_rx.py"),
                    "--backend",
                    "parecord",
                    "--mode",
                    "audible",
                    "--bit-ms",
                    "40",
                    "--record",
                    str(wav_rec),
                    "--plain",
                ],
                env=env_ok,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(proc_live.returncode, 0, proc_live.stderr)
            self.assertIn("FRAME_OK", proc_live.stdout)
            self.assertIn("text='LIVE_MIC_FEC_OK'", proc_live.stdout)
            self.assertIn("fec_fixed=0", proc_live.stdout)
            self.assertTrue(wav_rec.exists())

            proc_replay = subprocess.run(
                [
                    sys.executable,
                    str(APP_DIR / "airgap_rx.py"),
                    "--wav",
                    str(wav_rec),
                    "--mode",
                    "audible",
                    "--bit-ms",
                    "40",
                    "--plain",
                ],
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(proc_replay.returncode, 0, proc_replay.stderr)
            self.assertIn("text='LIVE_MIC_FEC_OK'", proc_replay.stdout)

            # 2) Failing recorder reports readable stderr error.
            env_fail = {**base_env, "FAKE_MODE": "fail"}
            proc_fail = subprocess.run(
                [
                    sys.executable,
                    str(APP_DIR / "airgap_rx.py"),
                    "--backend",
                    "parecord",
                    "--mode",
                    "audible",
                    "--plain",
                ],
                env=env_fail,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc_fail.returncode, 2)
            self.assertIn("simulated device open failure", proc_fail.stderr)

            # 3) Chatty stderr (>300 KB) does not block or stall capture.
            env_chatty = {**base_env, "FAKE_MODE": "chatty"}
            proc_chatty = subprocess.run(
                [
                    sys.executable,
                    str(APP_DIR / "airgap_rx.py"),
                    "--backend",
                    "parecord",
                    "--mode",
                    "audible",
                    "--bit-ms",
                    "40",
                    "--plain",
                ],
                env=env_chatty,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc_chatty.returncode, 0, proc_chatty.stderr)
            self.assertIn("text='LIVE_MIC_FEC_OK'", proc_chatty.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
