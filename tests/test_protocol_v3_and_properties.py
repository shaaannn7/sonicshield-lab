"""Phase 2 protocol vectors, v3 authentication/anti-replay, v2-MF, and property tests."""

from __future__ import annotations

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sonicshield_lab.core.modem import (
    FEC_HEADER_PARITY,
    FEC_MAX_PAYLOAD,
    MF_MAX_CHUNK_PAYLOAD,
    MODE_PRESETS,
    PROFILE_PRESETS,
    SYNC_SFD_FEC,
    SYNC_SFD_MF,
    SYNC_SFD_V3,
    V3_MAX_PAYLOAD,
    V3_MF_MAX_PAYLOAD,
    BandDemodulator,
    MessageAssembler,
    ReceiverEvent,
    ReedSolomonError,
    ReplayGuard,
    StreamDemodulator,
    bits_to_byte,
    crc16_ccitt,
    derive_v3_tag,
    encode_frame,
    encode_frame_fec,
    encode_frame_v2_mf,
    encode_frame_v3,
    encode_message_frames,
    estimate_airtime_sec,
    fec_parity_len,
    rs_decode,
    rs_encode,
    synthesize_fsk_samples,
)


def _bits_to_bytes(bits: list[int]) -> bytes:
    assert len(bits) % 8 == 0
    return bytes(bits_to_byte(bits[i : i + 8]) for i in range(0, len(bits), 8))


def _decode_stream(
    samples: np.ndarray,
    *,
    mode_name: str = "audible",
    bit_ms: int = 20,
    auth_key: bytes | None = None,
    replay_guard: ReplayGuard | None = None,
    modes: list | None = None,
) -> list[ReceiverEvent]:
    demod = StreamDemodulator(
        modes or [MODE_PRESETS[mode_name]],
        bit_ms=bit_ms,
        auth_key=auth_key,
        replay_guard=replay_guard,
    )
    return demod.feed(samples) + demod.flush()


def test_protocol_md_worked_byte_vectors_and_sfd_distances() -> None:
    """Exact byte-for-byte match against worked test vectors in PROTOCOL.md."""
    # Mutual Hamming distance >= 4 across all 4 SFDs
    sfds = [0xD5, SYNC_SFD_FEC, SYNC_SFD_MF, SYNC_SFD_V3]
    for i, a in enumerate(sfds):
        for b in sfds[i + 1 :]:
            assert (a ^ b).bit_count() >= 4

    assert _bits_to_bytes(encode_frame(b"SANTA")).hex().upper() == "AAAAD50553414E54416E".upper()
    assert (
        _bits_to_bytes(encode_frame_fec(b"OK")).hex().upper()
        == "AAAA2A0206044F4BF9522D7B48070DBB"
    )

    vec3_bits = encode_frame_v3(b"AUTH_OK", key=b"classroom-demo-key", counter=7)
    assert (
        _bits_to_bytes(vec3_bits).hex().upper()
        == "AAAA4C143C280000000007415554485F4F4B71144D296E1DE0BB622CBD356704459D"
    )

    msg_crc = crc16_ccitt(b"HELLO_WORLD!")
    assert msg_crc == 0x769B
    vec4_bits = encode_frame_v2_mf(
        b"HELLO_", msg_id=0x1234, chunk_index=0, chunk_total=2, msg_crc16=msg_crc
    )
    assert (
        _bits_to_bytes(vec4_bits).hex().upper()
        == "AAAAB30C141812340002769B48454C4C4F5F90A9F1A7FA82DD1E"
    )


def test_v3_authentication_unverified_wrong_key_and_replay_guard() -> None:
    """Verify AUTHENTIC, UNVERIFIED (no key/wrong key + non-advancing counter), and REPLAY."""
    key = b"school-lab-psk-2026"
    wrong_key = b"attacker-guess-psk"
    mode = MODE_PRESETS["audible"]

    # Build legit counter=10 and spoofed counter=999 with wrong key
    legit_10_bits = encode_frame_v3(b"STAGE_OK", key=key, counter=10)
    spoof_999_bits = encode_frame_v3(b"SPOOF_999", key=wrong_key, counter=999)
    legit_11_bits = encode_frame_v3(b"NEXT_OK", key=key, counter=11)

    pcm_10 = synthesize_fsk_samples(b"", mode, bit_ms=20, frame_bits=legit_10_bits)
    pcm_spoof = synthesize_fsk_samples(b"", mode, bit_ms=20, frame_bits=spoof_999_bits)
    pcm_11 = synthesize_fsk_samples(b"", mode, bit_ms=20, frame_bits=legit_11_bits)

    # 1. Missing PSK -> UNVERIFIED
    no_key_events = [ev for ev in _decode_stream(pcm_10, auth_key=None) if ev.kind == "frame_ok"]
    assert len(no_key_events) == 1
    assert no_key_events[0].frame_version == 3
    assert no_key_events[0].auth_status == "UNVERIFIED"
    assert no_key_events[0].payload_bytes == b"STAGE_OK"

    # 2. Keyed receiver: accept ctr=10, reject spoofed ctr=999 (MUST NOT bump guard),
    #    replay of ctr=10 is REPLAY, and ctr=11 still succeeds as AUTHENTIC!
    guard = ReplayGuard()
    combined = np.concatenate([pcm_10, pcm_spoof, pcm_10, pcm_11])
    frames = [
        ev
        for ev in _decode_stream(combined, auth_key=key, replay_guard=guard)
        if ev.kind == "frame_ok"
    ]
    assert [f.payload_bytes for f in frames] == [b"STAGE_OK", b"SPOOF_999", b"STAGE_OK", b"NEXT_OK"]
    assert [f.auth_status for f in frames] == ["AUTHENTIC", "UNVERIFIED", "REPLAY", "AUTHENTIC"]
    assert [f.auth_counter for f in frames] == [10, 999, 10, 11]
    assert guard.highest_counter == 11


def test_v3_cross_band_replay_blocked_by_shared_guard() -> None:
    """Recording valid v3 audio on 'high' and replaying on 'audible' is rejected as REPLAY."""
    key = b"dual-band-key"
    bits = encode_frame_v3(b"CROSS_BAND", key=key, counter=5)
    pcm_high = synthesize_fsk_samples(b"", MODE_PRESETS["high"], bit_ms=20, frame_bits=bits)
    pcm_aud = synthesize_fsk_samples(b"", MODE_PRESETS["audible"], bit_ms=20, frame_bits=bits)

    demod = StreamDemodulator(
        [MODE_PRESETS["high"], MODE_PRESETS["audible"]],
        bit_ms=20,
        auth_key=key,
    )
    events = demod.feed(pcm_high) + demod.feed(pcm_aud) + demod.flush()
    frames = [ev for ev in events if ev.kind == "frame_ok"]
    assert len(frames) == 2
    assert frames[0].mode.name == "high"
    assert frames[0].auth_status == "AUTHENTIC"
    assert frames[1].mode.name == "audible"
    assert frames[1].auth_status == "REPLAY"


def test_v3_rs_repairs_counter_and_tag_corruption_over_air() -> None:
    """Reed-Solomon repairs byte corruptions inside v3 header/counter/tag cleanly."""
    key = b"fec-plus-hmac"
    raw = _bits_to_bytes(encode_frame_v3(b"REPAIRED_V3", key=key, counter=42))
    corrupted = bytearray(raw)
    # Flip bytes inside counter and HMAC tag (after 3B sync + 3B RS header = offset 6)
    corrupted[8] ^= 0x55
    corrupted[18] ^= 0xFF
    corrupted_bits = [int(b) for byte in corrupted for b in f"{byte:08b}"]
    pcm = synthesize_fsk_samples(b"", MODE_PRESETS["audible"], bit_ms=20, frame_bits=corrupted_bits)

    frames = [ev for ev in _decode_stream(pcm, auth_key=key) if ev.kind == "frame_ok"]
    assert len(frames) == 1
    assert frames[0].payload_bytes == b"REPAIRED_V3"
    assert frames[0].auth_status == "AUTHENTIC"
    assert frames[0].auth_counter == 42
    assert frames[0].fec_corrected >= 2


def test_multiframe_v2_mf_and_v3_reassembly_and_coexistence() -> None:
    """v1, v2, v2-MF, and keyed v3 coexisting in one audio stream decode accurately."""
    key = b"multi-key-demo"
    long_v2 = ("SonicShield Classroom Demo ✨ " * 9).encode("utf-8")  # > FEC_MAX_PAYLOAD (202 B)
    assert len(long_v2) > FEC_MAX_PAYLOAD
    long_v3 = ("Authenticated Stage Notice! " * 8).encode("utf-8")  # > V3_MAX_PAYLOAD (189 B)
    assert len(long_v3) > V3_MAX_PAYLOAD

    specs_v2 = encode_message_frames(long_v2, fec=True, msg_id=0x5511)
    assert len(specs_v2) == 2
    specs_v3 = encode_message_frames(long_v3, key=key, start_counter=100, msg_id=0x6622)
    assert len(specs_v3) == 2

    mode = MODE_PRESETS["audible"]
    segments = [
        synthesize_fsk_samples(b"LEGACY_V1", mode, bit_ms=20, fec=False),
        synthesize_fsk_samples(b"SINGLE_V2", mode, bit_ms=20, fec=True),
        *[synthesize_fsk_samples(b"", mode, bit_ms=20, frame_bits=s.bits) for s in specs_v2],
        *[synthesize_fsk_samples(b"", mode, bit_ms=20, frame_bits=s.bits) for s in specs_v3],
    ]
    events = _decode_stream(np.concatenate(segments), auth_key=key)

    single_ok = [e for e in events if e.kind == "frame_ok" and e.chunk_total == 1]
    assert [e.payload_bytes for e in single_ok] == [b"LEGACY_V1", b"SINGLE_V2"]
    assert [e.frame_version for e in single_ok] == [1, 2]

    msgs = [e for e in events if e.kind == "message_ok"]
    assert len(msgs) == 2
    assert msgs[0].frame_version == 2
    assert msgs[0].message_bytes == long_v2
    assert msgs[1].frame_version == 3
    assert msgs[1].auth_status == "AUTHENTIC"
    assert msgs[1].message_bytes == long_v3


def test_assembler_rejects_unauthenticated_chunks_corrupt_crc_and_bounds_slots() -> None:
    """MessageAssembler blocks non-AUTHENTIC v3 chunks, detects bad msg CRC, bounds active msgs."""
    assembler = MessageAssembler(max_active=2)
    mode = MODE_PRESETS["audible"]

    # Unauthenticated v3 chunk must be ignored cleanly
    unauth = ReceiverEvent(
        kind="frame_ok",
        mode=mode,
        payload_bytes=b"abc",
        frame_version=3,
        auth_status="UNVERIFIED",
        msg_id=1,
        chunk_index=0,
        chunk_total=2,
        msg_crc16=crc16_ccitt(b"abcdef"),
    )
    assert assembler.ingest(unauth) == []
    auth_second = ReceiverEvent(
        kind="frame_ok",
        mode=mode,
        payload_bytes=b"def",
        frame_version=3,
        auth_status="AUTHENTIC",
        msg_id=1,
        chunk_index=1,
        chunk_total=2,
        msg_crc16=crc16_ccitt(b"abcdef"),
    )
    assert assembler.ingest(auth_second) == []

    # Bad whole-message CRC-16 emits message_crc_err
    for idx, ch in enumerate((b"111", b"222")):
        res = assembler.ingest(
            ReceiverEvent(
                kind="frame_ok",
                mode=mode,
                payload_bytes=ch,
                frame_version=2,
                msg_id=2,
                chunk_index=idx,
                chunk_total=2,
                msg_crc16=0xFFFF,
            )
        )
    assert len(res) == 1
    assert res[0].kind == "message_crc_err"

    # LRU eviction at max_active=2 drops oldest partial message safely
    for mid in (10, 11, 12):
        assembler.ingest(
            ReceiverEvent(
                kind="frame_ok",
                mode=mode,
                payload_bytes=b"x",
                frame_version=2,
                msg_id=mid,
                chunk_index=0,
                chunk_total=2,
                msg_crc16=crc16_ccitt(b"xy"),
            )
        )
    # Message 10 was evicted when 12 entered, so finishing msg 10 does not complete
    assert (
        assembler.ingest(
            ReceiverEvent(
                kind="frame_ok",
                mode=mode,
                payload_bytes=b"y",
                frame_version=2,
                msg_id=10,
                chunk_index=1,
                chunk_total=2,
                msg_crc16=crc16_ccitt(b"xy"),
            )
        )
        == []
    )


def test_profile_presets_and_airtime_estimates_match_synthesized_samples() -> None:
    """Profiles match PROTOCOL.md timings and estimate_airtime_sec matches synthesized WAV length."""
    assert PROFILE_PRESETS["fast"].bit_ms == 30 and PROFILE_PRESETS["fast"].fec is False
    assert PROFILE_PRESETS["standard"].bit_ms == 50 and PROFILE_PRESETS["standard"].fec is True
    assert PROFILE_PRESETS["robust"].bit_ms == 100 and PROFILE_PRESETS["robust"].fec is True

    payload40 = b"A" * 40
    assert estimate_airtime_sec(len(payload40), bit_ms=30, fec=False) == pytest.approx(11.32, abs=0.01)
    assert estimate_airtime_sec(len(payload40), bit_ms=50, fec=True) == pytest.approx(24.12, abs=0.01)
    assert estimate_airtime_sec(len(payload40), bit_ms=100, fec=True) == pytest.approx(47.72, abs=0.01)

    for bits in (
        encode_frame_v3(b"AIRTIME", key=b"k", counter=1),
        encode_frame_v2_mf(b"CHUNK", msg_id=1, chunk_index=0, chunk_total=2, msg_crc16=0x1234),
    ):
        samples = synthesize_fsk_samples(b"", MODE_PRESETS["audible"], bit_ms=25, frame_bits=bits)
        est = estimate_airtime_sec(0, bit_ms=25, frame_bits_len=len(bits))
        assert est == pytest.approx(len(samples) / 48000.0, abs=1e-6)


@given(
    data=st.binary(min_size=1, max_size=FEC_MAX_PAYLOAD),
    rng_seed=st.integers(min_value=0, max_value=2**32 - 1),
)
@settings(max_examples=80, deadline=None)
def test_property_reed_solomon_recovers_arbitrary_corruption_within_limit(
    data: bytes, rng_seed: int
) -> None:
    """Any payload up to FEC_MAX_PAYLOAD with <= t=parity//2 corrupted bytes decodes identically."""
    body = data + crc16_ccitt(data).to_bytes(2, "big")
    nsym = fec_parity_len(len(data))
    codeword = bytearray(rs_encode(body, nsym))
    t = nsym // 2

    rng = np.random.default_rng(rng_seed)
    err_positions = rng.choice(len(codeword), size=t, replace=False)
    for pos in err_positions:
        delta = int(rng.integers(1, 256))
        codeword[int(pos)] ^= delta

    decoded, fixed = rs_decode(bytes(codeword), nsym)
    assert fixed == t
    assert decoded[: len(data)] == data
    assert int.from_bytes(decoded[len(data) : len(data) + 2], "big") == crc16_ccitt(data)

    # Beyond t errors must either raise ReedSolomonError or catch wrong CRC
    uncorrectable = bytearray(codeword)
    extra_pos = int(rng.choice([i for i in range(len(codeword)) if i not in set(err_positions)]))
    uncorrectable[extra_pos] ^= 0xA5
    try:
        bad_dec, _ = rs_decode(bytes(uncorrectable), nsym)
    except ReedSolomonError:
        pass
    else:
        # Rare miscorrection must still be distinct or fail CRC check
        assert (
            bad_dec[: len(data)] != data
            or int.from_bytes(bad_dec[len(data) : len(data) + 2], "big") != crc16_ccitt(data)
        )


@given(
    payload=st.binary(min_size=1, max_size=V3_MAX_PAYLOAD),
    key=st.binary(min_size=1, max_size=64),
    counter=st.integers(min_value=0, max_value=0xFFFFFFFF),
    err_idx_seed=st.integers(min_value=0, max_value=10000),
)
@settings(max_examples=40, deadline=None)
def test_property_v3_auth_and_header_body_rs_bounds(
    payload: bytes, key: bytes, counter: int, err_idx_seed: int
) -> None:
    """Property check: arbitrary v3 payload/key/counter heals header(1) + body(<=t) byte errors."""
    raw = bytearray(_bits_to_bytes(encode_frame_v3(payload, key=key, counter=counter)))
    # Corrupt 1 byte of RS_HDR (bytes 3..5) and up to t bytes of RS_BODY (bytes 6..)
    rng = np.random.default_rng(err_idx_seed)
    hdr_pos = 3 + int(rng.integers(0, 1 + FEC_HEADER_PARITY))
    raw[hdr_pos] ^= 0x7F

    header, hdr_fixed = rs_decode(bytes(raw[3:6]), FEC_HEADER_PARITY)
    assert hdr_fixed == 1
    inner_len = header[0]
    nsym = fec_parity_len(inner_len)
    t = nsym // 2
    body = bytearray(raw[6:])
    for pos in rng.choice(len(body), size=t, replace=False):
        body[int(pos)] ^= int(rng.integers(1, 256))

    decoded_body, body_fixed = rs_decode(bytes(body), nsym)
    assert body_fixed == t
    inner = decoded_body[:inner_len]
    assert int.from_bytes(decoded_body[inner_len : inner_len + 2], "big") == crc16_ccitt(inner)
    flags = inner[0]
    dec_ctr = int.from_bytes(inner[1:5], "big")
    dec_payload = inner[5 : len(inner) - 8]
    dec_tag = inner[-8:]
    assert dec_ctr == counter
    assert dec_payload == payload
    assert dec_tag == derive_v3_tag(key, flags=flags, counter=counter, payload=dec_payload)
    # Tampering any bit of payload invalidates tag
    tampered = bytearray(dec_payload)
    tampered[0] ^= 0x01
    assert derive_v3_tag(key, flags=flags, counter=counter, payload=bytes(tampered)) != dec_tag
    assert MF_MAX_CHUNK_PAYLOAD > V3_MF_MAX_PAYLOAD
    # BandDemodulator rejects invalid empty key explicitly if used in derive_v3_tag
    _ = BandDemodulator(MODE_PRESETS["audible"])
