"""Shared Audio FSK modulation, framing, and demodulation engine."""

from __future__ import annotations

import hashlib
import hmac
import logging
import math
import wave
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from sonicshield_lab.core.bands import (
    DEFAULT_BIT_MS,
    DEFAULT_SAMPLE_RATE,
    FrequencyMode,
    build_mode_presets,
    spectrum_visual_bounds,
)

logger = logging.getLogger(__name__)


STEPS_PER_BIT = 10

SYNC_PREAMBLE = (0xAA, 0xAA)
SYNC_SFD = 0xD5
PREAMBLE_BITS = [int(b) for byte in SYNC_PREAMBLE for b in f"{byte:08b}"]
SFD_BITS = [int(b) for b in f"{SYNC_SFD:08b}"]
SYNC_TAIL_BITS = PREAMBLE_BITS[8:] + SFD_BITS
SYNC_PATTERN_LEN = len(PREAMBLE_BITS) + len(SFD_BITS)

# Frame SFDs chosen with >= 4-bit mutual Hamming distance across all four delimiters:
# v1=0xD5, v2=0x2A (FEC single), v3=0x4C (authenticated+anti-replay FEC), v2-MF=0xB3 (multi-frame).
SYNC_SFD_FEC = 0x2A
SYNC_SFD_V3 = 0x4C
SYNC_SFD_MF = 0xB3
SFD_BITS_FEC = [int(b) for b in f"{SYNC_SFD_FEC:08b}"]
SFD_BITS_V3 = [int(b) for b in f"{SYNC_SFD_V3:08b}"]
SFD_BITS_MF = [int(b) for b in f"{SYNC_SFD_MF:08b}"]
SYNC_TAIL_BITS_FEC = PREAMBLE_BITS[8:] + SFD_BITS_FEC
SYNC_TAIL_BITS_V3 = PREAMBLE_BITS[8:] + SFD_BITS_V3
SYNC_TAIL_BITS_MF = PREAMBLE_BITS[8:] + SFD_BITS_MF

# Internal sync kind IDs: 1=v1, 2=v2, 3=v3, 4=v2-MF.
SYNC_TAILS: dict[int, list[int]] = {
    1: SYNC_TAIL_BITS,
    2: SYNC_TAIL_BITS_FEC,
    3: SYNC_TAIL_BITS_V3,
    4: SYNC_TAIL_BITS_MF,
}
SYNC_LAST_BIT: dict[int, int] = {
    1: SFD_BITS[-1],
    2: SFD_BITS_FEC[-1],
    3: SFD_BITS_V3[-1],
    4: SFD_BITS_MF[-1],
}

V3_DOMAIN_SEP = b"SONICSHIELD-V3\x00"
V3_FLAG_MULTIFRAME = 0x01
V3_TAG_LEN = 8
MF_HEADER_LEN = 6


@dataclass(frozen=True)
class SignalProfile:
    """Operational reliability profile bundling bit period and FEC defaults."""

    name: str
    label: str
    bit_ms: int
    fec: bool
    description: str


PROFILE_PRESETS: dict[str, SignalProfile] = {
    "fast": SignalProfile(
        name="fast",
        label="Fast (33.3 bps, v1)",
        bit_ms=30,
        fec=False,
        description="Quiet room (<2 m): shortest airtime using lightweight CRC-8 frames.",
    ),
    "standard": SignalProfile(
        name="standard",
        label="Standard (20.0 bps, v2 FEC)",
        bit_ms=50,
        fec=True,
        description="Default stage reliability (1-3 m): balanced speed and RS error repair.",
    ),
    "robust": SignalProfile(
        name="robust",
        label="Robust (10.0 bps, v2 FEC)",
        bit_ms=100,
        fec=True,
        description="Echoey gyms & noisy halls: slower bit period + RS error correction.",
    ),
}


MODE_PRESETS: dict[str, FrequencyMode] = build_mode_presets()


def crc8(data: bytes, poly: int = 0x07, init: int = 0x00) -> int:
    """Compute standard CRC-8 (polynomial 0x07) over raw bytes."""
    crc = init & 0xFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (((crc << 1) ^ poly) & 0xFF) if (crc & 0x80) else ((crc << 1) & 0xFF)
    return crc


def crc16_ccitt(data: bytes, init: int = 0xFFFF) -> int:
    """CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF). check("123456789") == 0x29B1."""
    crc = init & 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            crc = (((crc << 1) ^ 0x1021) & 0xFFFF) if (crc & 0x8000) else ((crc << 1) & 0xFFFF)
    return crc


# --- Reed-Solomon over GF(256) (poly 0x11D, roots alpha^0..alpha^(nsym-1)) -----------------
# Pure Python on purpose: the transmitter laptop is usually offline, so no pip dependency.


class ReedSolomonError(ValueError):
    """Codeword has more errors than the parity bytes can correct."""


_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf_tables() -> None:
    x = 1
    for i in range(255):
        _GF_EXP[i] = x
        _GF_LOG[x] = i
        x <<= 1
        if x & 0x100:
            x ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _gf_div(a: int, b: int) -> int:
    if b == 0:
        raise ZeroDivisionError("GF(256) division by zero")
    if a == 0:
        return 0
    return _GF_EXP[(_GF_LOG[a] - _GF_LOG[b]) % 255]


def _gf_inv(a: int) -> int:
    return _GF_EXP[255 - _GF_LOG[a]]


def _poly_eval_high(poly: list[int], x: int) -> int:
    """Evaluate polynomial given highest-degree-first (Horner)."""
    y = 0
    for coef in poly:
        y = _gf_mul(y, x) ^ coef
    return y


def _poly_eval_low(poly: list[int], x: int) -> int:
    """Evaluate polynomial given lowest-degree-first."""
    y = 0
    for coef in reversed(poly):
        y = _gf_mul(y, x) ^ coef
    return y


_RS_GENERATORS: dict[int, list[int]] = {}


def _rs_generator(nsym: int) -> list[int]:
    gen = _RS_GENERATORS.get(nsym)
    if gen is None:
        gen = [1]
        for i in range(nsym):
            root = _GF_EXP[i]
            nxt = [0] * (len(gen) + 1)
            for j, coef in enumerate(gen):
                nxt[j] ^= coef
                nxt[j + 1] ^= _gf_mul(coef, root)
            gen = nxt
        _RS_GENERATORS[nsym] = gen
    return gen


def rs_encode(data: bytes, nsym: int) -> bytes:
    """Systematic RS encode: returns data followed by nsym parity bytes."""
    if nsym < 1 or len(data) + nsym > 255:
        raise ValueError(f"RS block too large: {len(data)} data + {nsym} parity > 255")
    gen = _rs_generator(nsym)
    rem = [0] * nsym
    for byte in data:
        feedback = byte ^ rem[0]
        rem = rem[1:] + [0]
        if feedback:
            for j in range(nsym):
                rem[j] ^= _gf_mul(gen[j + 1], feedback)
    return bytes(data) + bytes(rem)


def _berlekamp_massey(synd: list[int]) -> tuple[list[int], int]:
    """Return (error locator lowest-degree-first, number of errors L)."""
    c = [1]
    b = [1]
    length = 0
    shift = 1
    last_delta = 1
    for n, s_n in enumerate(synd):
        delta = s_n
        for i in range(1, length + 1):
            if i < len(c):
                delta ^= _gf_mul(c[i], synd[n - i])
        if delta == 0:
            shift += 1
            continue
        prev_c = c[:]
        scale = _gf_div(delta, last_delta)
        term = [0] * shift + [_gf_mul(scale, x) for x in b]
        size = max(len(c), len(term))
        c = [(c[i] if i < len(c) else 0) ^ (term[i] if i < len(term) else 0) for i in range(size)]
        if 2 * length <= n:
            length = n + 1 - length
            b = prev_c
            last_delta = delta
            shift = 1
        else:
            shift += 1
    while len(c) > 1 and c[-1] == 0:
        c.pop()
    if len(c) - 1 != length:
        raise ReedSolomonError("inconsistent error locator")
    return c, length


def _gf_solve(matrix: list[list[int]]) -> list[int]:
    """Gauss-Jordan elimination on an n x (n+1) augmented matrix over GF(256)."""
    n = len(matrix)
    for col in range(n):
        pivot = next((r for r in range(col, n) if matrix[r][col]), None)
        if pivot is None:
            raise ReedSolomonError("singular system")
        matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        inv = _gf_inv(matrix[col][col])
        matrix[col] = [_gf_mul(v, inv) for v in matrix[col]]
        for r in range(n):
            if r != col and matrix[r][col]:
                factor = matrix[r][col]
                matrix[r] = [v ^ _gf_mul(factor, w) for v, w in zip(matrix[r], matrix[col], strict=True)]
    return [matrix[i][n] for i in range(n)]


def rs_decode(codeword: bytes, nsym: int) -> tuple[bytes, int]:
    """Correct up to nsym//2 byte errors. Returns (data, corrected_byte_count)."""
    n = len(codeword)
    if nsym < 1 or n <= nsym or n > 255:
        raise ValueError(f"Invalid RS codeword length {n} for nsym={nsym}")
    cw = list(codeword)
    synd = [_poly_eval_high(cw, _GF_EXP[j]) for j in range(nsym)]
    if not any(synd):
        return bytes(cw[:-nsym]), 0
    locator, n_err = _berlekamp_massey(synd)
    if n_err == 0 or n_err > nsym // 2:
        raise ReedSolomonError("too many errors")
    powers = [p for p in range(n) if _poly_eval_low(locator, _GF_EXP[(255 - p) % 255]) == 0]
    if len(powers) != n_err:
        raise ReedSolomonError("uncorrectable pattern")
    xs = [_GF_EXP[p] for p in powers]
    matrix = [
        [_GF_EXP[(_GF_LOG[x] * j) % 255] for x in xs] + [synd[j]] for j in range(n_err)
    ]
    magnitudes = _gf_solve(matrix)
    for p, mag in zip(powers, magnitudes, strict=True):
        cw[n - 1 - p] ^= mag
    if any(_poly_eval_high(cw, _GF_EXP[j]) for j in range(nsym)):
        raise ReedSolomonError("verification failed")
    return bytes(cw[:-nsym]), n_err


FEC_HEADER_PARITY = 2  # RS(3,1): the length byte survives any single corrupted byte


def fec_parity_len(payload_len: int) -> int:
    """Parity bytes for a v2 frame: ~25% of data, never fewer than 6 (corrects 3 bad bytes)."""
    return max(6, (payload_len + 2 + 3) // 4)


FEC_MAX_PAYLOAD = max(n for n in range(1, 256) if n + 2 + fec_parity_len(n) <= 255)
MF_MAX_CHUNK_PAYLOAD = FEC_MAX_PAYLOAD - MF_HEADER_LEN
V3_MAX_PAYLOAD = FEC_MAX_PAYLOAD - 1 - 4 - V3_TAG_LEN
V3_MF_MAX_PAYLOAD = V3_MAX_PAYLOAD - MF_HEADER_LEN


def derive_v3_tag(
    key: bytes,
    *,
    flags: int,
    counter: int,
    payload: bytes,
    mf_header: bytes = b"",
) -> bytes:
    """Compute domain-separated truncated HMAC-SHA256 authentication tag for v3 frames."""
    if not key:
        raise ValueError("Authentication key must be non-empty bytes")
    if not 0 <= counter <= 0xFFFFFFFF:
        raise ValueError(f"v3 counter must be uint32 (0..4294967295), got {counter}")
    mac_input = (
        V3_DOMAIN_SEP
        + bytes([3, flags & 0xFF])
        + counter.to_bytes(4, "big")
        + mf_header
        + payload
    )
    return hmac.new(key, mac_input, hashlib.sha256).digest()[:V3_TAG_LEN]


class ReplayGuard:
    """Monotonic counter replay protector for v3 authenticated acoustic frames.

    Invariant: ``highest_counter`` is never updated unless HMAC verification succeeded.
    """

    def __init__(self, *, highest_counter: int | None = None) -> None:
        self.highest_counter = highest_counter

    def check_and_accept(self, counter: int, *, mac_valid: bool) -> str:
        """Evaluate ``counter`` and MAC status -> ``'AUTHENTIC'``, ``'UNVERIFIED'``, or ``'REPLAY'``."""
        if not mac_valid:
            return "UNVERIFIED"
        if self.highest_counter is not None and counter <= self.highest_counter:
            return "REPLAY"
        self.highest_counter = counter
        return "AUTHENTIC"


def bytes_to_bits(data: bytes) -> list[int]:
    """Convert bytes into MSB-first bit list."""
    bits: list[int] = []
    for byte in data:
        for shift in range(7, -1, -1):
            bits.append((byte >> shift) & 1)
    return bits


def bits_to_byte(bits: Iterable[int]) -> int:
    """Convert 8 MSB-first bits into an integer byte."""
    val = 0
    for bit in bits:
        val = (val << 1) | (1 if bit else 0)
    return val


def compute_timing(sample_rate: int, bit_ms: int) -> tuple[int, int, int]:
    """Compute exact (bit_samples, step_samples, win_samples) aligned to STEPS_PER_BIT."""
    raw_bit_samples = max(STEPS_PER_BIT * 10, round(sample_rate * bit_ms / 1000.0))
    step_samples = max(10, round(raw_bit_samples / STEPS_PER_BIT))
    bit_samples = step_samples * STEPS_PER_BIT
    win_samples = max(step_samples * 4, int(round(bit_samples * 0.6)))
    return bit_samples, step_samples, win_samples


def compute_spectrum_mag(window: np.ndarray, hann: np.ndarray) -> np.ndarray:
    """Apply DC removal, 1st-order high-pass pre-emphasis, and Hann-windowed FFT magnitude."""
    centered = window - np.mean(window)
    hp = np.empty_like(centered)
    hp[0] = 0.0
    hp[1:] = centered[1:] - 0.94 * centered[:-1]
    return np.abs(np.fft.rfft(hp * hann))


def encode_frame(payload: bytes) -> list[int]:
    """Encode payload into framed FSK bits: preamble + SFD + len + payload + CRC-8."""
    if not 1 <= len(payload) <= 255:
        raise ValueError(f"Payload length must be 1..255 bytes, got {len(payload)}")
    body = bytes([len(payload)]) + payload
    checksum = crc8(body)
    frame_bytes = bytes(SYNC_PREAMBLE) + bytes([SYNC_SFD]) + body + bytes([checksum])
    return bytes_to_bits(frame_bytes)


def encode_frame_fec(payload: bytes) -> list[int]:
    """Encode a v2 frame: preamble + SFD2 + RS(len) + RS(payload + CRC-16)."""
    if not 1 <= len(payload) <= FEC_MAX_PAYLOAD:
        raise ValueError(f"FEC payload length must be 1..{FEC_MAX_PAYLOAD} bytes, got {len(payload)}")
    header = rs_encode(bytes([len(payload)]), FEC_HEADER_PARITY)
    body = rs_encode(payload + crc16_ccitt(payload).to_bytes(2, "big"), fec_parity_len(len(payload)))
    frame_bytes = bytes(SYNC_PREAMBLE) + bytes([SYNC_SFD_FEC]) + header + body
    return bytes_to_bits(frame_bytes)


def _encode_rs_envelope(sfd: int, inner_body: bytes) -> list[int]:
    """Wrap an inner body in RS(len) + RS(inner_body || CRC-16) under ``sfd``."""
    if not 1 <= len(inner_body) <= FEC_MAX_PAYLOAD:
        raise ValueError(f"RS envelope body must be 1..{FEC_MAX_PAYLOAD} bytes, got {len(inner_body)}")
    header = rs_encode(bytes([len(inner_body)]), FEC_HEADER_PARITY)
    body = rs_encode(
        inner_body + crc16_ccitt(inner_body).to_bytes(2, "big"),
        fec_parity_len(len(inner_body)),
    )
    frame_bytes = bytes(SYNC_PREAMBLE) + bytes([sfd]) + header + body
    return bytes_to_bits(frame_bytes)


def encode_frame_v2_mf(
    chunk_payload: bytes,
    *,
    msg_id: int,
    chunk_index: int,
    chunk_total: int,
    msg_crc16: int,
) -> list[int]:
    """Encode one v2-MF chunk (``0xB3``) carrying sequence metadata and final message CRC-16."""
    if not 1 <= len(chunk_payload) <= MF_MAX_CHUNK_PAYLOAD:
        raise ValueError(
            f"Multi-frame chunk payload must be 1..{MF_MAX_CHUNK_PAYLOAD} bytes, got {len(chunk_payload)}"
        )
    if not 2 <= chunk_total <= 255:
        raise ValueError(f"chunk_total must be 2..255, got {chunk_total}")
    if not 0 <= chunk_index < chunk_total:
        raise ValueError(f"chunk_index ({chunk_index}) must be < chunk_total ({chunk_total})")
    mf_hdr = (
        (msg_id & 0xFFFF).to_bytes(2, "big")
        + bytes([chunk_index & 0xFF, chunk_total & 0xFF])
        + (msg_crc16 & 0xFFFF).to_bytes(2, "big")
    )
    return _encode_rs_envelope(SYNC_SFD_MF, mf_hdr + chunk_payload)


def encode_frame_v3(
    payload: bytes,
    *,
    key: bytes,
    counter: int,
    msg_id: int | None = None,
    chunk_index: int = 0,
    chunk_total: int = 1,
    msg_crc16: int = 0,
) -> list[int]:
    """Encode a v3 authenticated & anti-replay FEC frame (``0x4C``)."""
    is_mf = msg_id is not None or chunk_total > 1
    max_len = V3_MF_MAX_PAYLOAD if is_mf else V3_MAX_PAYLOAD
    if not 1 <= len(payload) <= max_len:
        raise ValueError(f"v3 payload length must be 1..{max_len} bytes, got {len(payload)}")
    flags = V3_FLAG_MULTIFRAME if is_mf else 0x00
    mf_hdr = b""
    if is_mf:
        if not 2 <= chunk_total <= 255 or not 0 <= chunk_index < chunk_total:
            raise ValueError(f"Invalid v3 multi-frame bounds ({chunk_index}/{chunk_total})")
        resolved_id = 0 if msg_id is None else msg_id
        mf_hdr = (
            (resolved_id & 0xFFFF).to_bytes(2, "big")
            + bytes([chunk_index & 0xFF, chunk_total & 0xFF])
            + (msg_crc16 & 0xFFFF).to_bytes(2, "big")
        )
    tag = derive_v3_tag(key, flags=flags, counter=counter, payload=payload, mf_header=mf_hdr)
    inner = bytes([flags]) + counter.to_bytes(4, "big") + mf_hdr + payload + tag
    return _encode_rs_envelope(SYNC_SFD_V3, inner)


@dataclass(frozen=True)
class EncodedFrameSpec:
    """Wire-ready encoded frame metadata and FSK bitstream."""

    bits: list[int]
    chunk_payload: bytes
    frame_version: int  # 1, 2, or 3
    is_multiframe: bool = False
    msg_id: int = 0
    chunk_index: int = 0
    chunk_total: int = 1
    msg_crc16: int = 0
    counter: int = 0


def _split_bytes_fixed(data: bytes, chunk_size: int) -> list[bytes]:
    """Split arbitrary bytes into contiguous chunks of at most ``chunk_size`` bytes."""
    return [data[i : i + chunk_size] for i in range(0, len(data), chunk_size)]


def encode_message_frames(
    payload: bytes,
    *,
    fec: bool = False,
    key: bytes | None = None,
    start_counter: int = 1,
    msg_id: int | None = None,
) -> list[EncodedFrameSpec]:
    """Encode an arbitrary-length payload into one or more v1, v2, v2-MF, or v3 frames."""
    if not payload:
        raise ValueError("Payload must not be empty")
    msg_crc = crc16_ccitt(payload)
    resolved_id = (msg_crc ^ (start_counter & 0xFFFF)) if msg_id is None else (msg_id & 0xFFFF)

    if key is not None:
        if not key:
            raise ValueError("Authentication key must not be empty bytes")
        if len(payload) <= V3_MAX_PAYLOAD:
            bits = encode_frame_v3(payload, key=key, counter=start_counter)
            return [
                EncodedFrameSpec(
                    bits=bits,
                    chunk_payload=payload,
                    frame_version=3,
                    counter=start_counter,
                )
            ]
        chunks = _split_bytes_fixed(payload, V3_MF_MAX_PAYLOAD)
        if len(chunks) > 255:
            raise ValueError(f"Message requires {len(chunks)} v3 chunks (max 255)")
        if start_counter + len(chunks) - 1 > 0xFFFFFFFF:
            raise ValueError("v3 monotonic counter overflow for multi-frame sequence")
        specs: list[EncodedFrameSpec] = []
        for idx, chunk in enumerate(chunks):
            ctr = start_counter + idx
            bits = encode_frame_v3(
                chunk,
                key=key,
                counter=ctr,
                msg_id=resolved_id,
                chunk_index=idx,
                chunk_total=len(chunks),
                msg_crc16=msg_crc,
            )
            specs.append(
                EncodedFrameSpec(
                    bits=bits,
                    chunk_payload=chunk,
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
        if len(payload) <= FEC_MAX_PAYLOAD:
            return [
                EncodedFrameSpec(
                    bits=encode_frame_fec(payload),
                    chunk_payload=payload,
                    frame_version=2,
                )
            ]
        chunks = _split_bytes_fixed(payload, MF_MAX_CHUNK_PAYLOAD)
        if len(chunks) > 255:
            raise ValueError(f"Message requires {len(chunks)} v2-MF chunks (max 255)")
        return [
            EncodedFrameSpec(
                bits=encode_frame_v2_mf(
                    chunk,
                    msg_id=resolved_id,
                    chunk_index=idx,
                    chunk_total=len(chunks),
                    msg_crc16=msg_crc,
                ),
                chunk_payload=chunk,
                frame_version=2,
                is_multiframe=True,
                msg_id=resolved_id,
                chunk_index=idx,
                chunk_total=len(chunks),
                msg_crc16=msg_crc,
            )
            for idx, chunk in enumerate(chunks)
        ]

    chunks = _split_bytes_fixed(payload, 255)
    return [
        EncodedFrameSpec(
            bits=encode_frame(chunk),
            chunk_payload=chunk,
            frame_version=1,
            chunk_index=idx,
            chunk_total=len(chunks),
        )
        for idx, chunk in enumerate(chunks)
    ]


def frame_layout(payload_len: int, fec: bool = False) -> tuple[int, int, int]:
    """Return (bits before payload incl. sync, payload bits, trailer bits) for progress displays."""
    if fec:
        return SYNC_PATTERN_LEN + 8 * (1 + FEC_HEADER_PARITY), 8 * payload_len, 8 * (2 + fec_parity_len(payload_len))
    return SYNC_PATTERN_LEN + 8, 8 * payload_len, 8


def estimate_airtime_sec(
    payload_len: int,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    bit_ms: int = DEFAULT_BIT_MS,
    warmup_ms: int = 400,
    tail_ms: int = 120,
    fec: bool = False,
    frame_bits_len: int | None = None,
) -> float:
    """Compute exact sample-accurate duration in seconds matching ``synthesize_fsk_samples``."""
    if frame_bits_len is not None:
        total_bits = frame_bits_len
    else:
        pre_bits, pay_bits, trail_bits = frame_layout(payload_len, fec)
        total_bits = pre_bits + pay_bits + trail_bits
    bit_samples, _, _ = compute_timing(sample_rate, bit_ms)
    warmup_samples = round(sample_rate * warmup_ms / 1000.0)
    tail_samples = round(sample_rate * tail_ms / 1000.0)
    return (warmup_samples + total_bits * bit_samples + tail_samples) / float(sample_rate)


def synthesize_fsk_samples(
    payload: bytes,
    mode: FrequencyMode,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    bit_ms: int = DEFAULT_BIT_MS,
    warmup_ms: int = 400,
    tail_ms: int = 120,
    volume: float = 0.85,
    fec: bool = False,
    frame_bits: list[int] | None = None,
) -> np.ndarray:
    """Synthesize click-free continuous-phase FSK PCM samples (float64 in [-1, 1]).

    ``fec=True`` sends a v2 frame (Reed-Solomon + CRC-16); explicit ``frame_bits``
    supports v2-MF and v3 frames through the identical FSK modulator.
    """
    if not 0.0 < volume <= 1.0:
        raise ValueError(f"Volume must be in (0.0, 1.0], got {volume}")

    bit_samples, _, _ = compute_timing(sample_rate, bit_ms)
    warmup_samples = round(sample_rate * warmup_ms / 1000.0)
    tail_samples = round(sample_rate * tail_ms / 1000.0)
    ramp_samples = min(bit_samples // 4, max(1, round(sample_rate * 0.003)))
    edge_fade_samples = min(warmup_samples, max(1, round(sample_rate * 0.020)))

    if frame_bits is None:
        frame_bits = encode_frame_fec(payload) if fec else encode_frame(payload)
    total_tone_samples = warmup_samples + len(frame_bits) * bit_samples
    freqs = np.empty(total_tone_samples, dtype=np.float64)

    freqs[:warmup_samples] = mode.f0
    prev_freq = mode.f0

    for idx, bit in enumerate(frame_bits):
        target_freq = mode.f1 if bit else mode.f0
        start = warmup_samples + idx * bit_samples
        end = start + bit_samples
        if target_freq == prev_freq or ramp_samples <= 1:
            freqs[start:end] = target_freq
        else:
            t_ramp = np.linspace(0.0, math.pi, ramp_samples, endpoint=True)
            blend = 0.5 * (1.0 - np.cos(t_ramp))
            freqs[start : start + ramp_samples] = prev_freq + (target_freq - prev_freq) * blend
            freqs[start + ramp_samples : end] = target_freq
        prev_freq = target_freq

    phases = np.cumsum((2.0 * math.pi * freqs) / float(sample_rate))
    tone: np.ndarray = np.sin(phases) * float(volume)

    if edge_fade_samples > 1:
        fade_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, edge_fade_samples)))
        fade_out = 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, edge_fade_samples)))
        tone[:edge_fade_samples] *= fade_in
        tone[-edge_fade_samples:] *= fade_out

    if tail_samples > 0:
        combined: np.ndarray = np.concatenate([tone, np.zeros(tail_samples, dtype=np.float64)])
        return combined
    return tone


def synthesize_calibration_samples(
    mode: FrequencyMode,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    tone_ms: int = 1500,
    volume: float = 0.80,
) -> np.ndarray:
    """Synthesize a two-tone calibration sweep (f0 followed by f1) for venue setup."""
    tone_samples = round(sample_rate * tone_ms / 1000.0)
    gap_samples = round(sample_rate * 0.20)
    fade_samples = min(tone_samples // 4, round(sample_rate * 0.025))

    def make_tone(freq: float) -> np.ndarray:
        t = np.arange(tone_samples, dtype=np.float64) / float(sample_rate)
        sig = np.sin(2.0 * math.pi * freq * t) * float(volume)
        if fade_samples > 1:
            fade_in = 0.5 * (1.0 - np.cos(np.linspace(0.0, math.pi, fade_samples)))
            fade_out = 0.5 * (1.0 + np.cos(np.linspace(0.0, math.pi, fade_samples)))
            sig[:fade_samples] *= fade_in
            sig[-fade_samples:] *= fade_out
        return sig

    gap = np.zeros(gap_samples, dtype=np.float64)
    return np.concatenate([make_tone(mode.f0), gap, make_tone(mode.f1), gap])


def float_to_pcm16(samples: np.ndarray) -> np.ndarray:
    """Convert normalized float samples in [-1, 1] to int16 PCM."""
    clipped = np.clip(samples, -1.0, 1.0)
    return np.asarray(clipped * 32767.0, dtype=np.int16)


def write_wav(path: Path, samples: np.ndarray, sample_rate: int = DEFAULT_SAMPLE_RATE) -> None:
    """Write mono 16-bit PCM WAV file."""
    pcm = float_to_pcm16(samples)
    path.parent.mkdir(parents=True, exist_ok=True)
    logger.debug("Writing mono WAV (%d Hz, %d samples) to %s", sample_rate, pcm.size, path)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


MAX_WAV_CHANNELS = 8
MAX_WAV_DURATION_SEC = 600


def read_wav(path: Path) -> tuple[int, np.ndarray]:
    """Read mono or stereo 16-bit PCM WAV file as normalized float64 mono array."""
    logger.debug("Reading WAV from %s", path)
    with wave.open(str(path), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        nframes = wf.getnframes()
        if not 1 <= channels <= MAX_WAV_CHANNELS:
            raise ValueError(f"Unsupported WAV channel count {channels}; expected 1..{MAX_WAV_CHANNELS}")
        if sampwidth != 2:
            raise ValueError(f"Expected 16-bit WAV, got {sampwidth * 8}-bit")
        if not 8000 <= sample_rate <= 192000:
            raise ValueError(f"Unsupported WAV sample rate {sample_rate} Hz (valid: 8000..192000)")
        max_frames = sample_rate * MAX_WAV_DURATION_SEC
        if nframes < 0 or nframes > max_frames:
            raise ValueError(f"WAV exceeds {MAX_WAV_DURATION_SEC}s frame limit ({nframes} frames)")
        raw = wf.readframes(nframes)
    data = np.frombuffer(raw, dtype=np.int16).astype(np.float64) / 32768.0
    if channels > 1 and data.size >= channels:
        usable = data.size - (data.size % channels)
        data = data[:usable].reshape(-1, channels).mean(axis=1)
    return sample_rate, data


@dataclass
class BandMetrics:
    """Instantaneous spectral metrics for one monitored FSK band."""

    mode: FrequencyMode
    e0: float = 0.0
    e1: float = 0.0
    noise_floor: float = 1e-9
    snr: float = 0.0
    score: float = 0.0
    snr0: float = 0.0
    snr1: float = 0.0
    spectrum_bins: list[float] = field(default_factory=list)


@dataclass
class ReceiverEvent:
    """Decoded protocol event emitted by BandDemodulator and MessageAssembler."""

    kind: str  # "sync_locked", "byte", "frame_ok", "frame_crc_err", "sync_lost", "message_ok", "message_crc_err"
    mode: FrequencyMode
    char: str = ""
    byte_index: int = 0
    expected_len: int = 0
    payload_bytes: bytes = b""
    crc_actual: int = 0
    crc_expected: int = 0
    bits_snapshot: str = ""
    snr: float = 0.0
    raw_byte: int = 0
    fec_corrected: int = 0  # byte errors repaired by Reed-Solomon (v2/v3 frames)
    crc_bits: int = 8  # 8 for v1 frames, 16 for v2/v3
    frame_version: int = 1
    note: str = ""
    auth_status: str = ""  # "", "AUTHENTIC", "UNVERIFIED", "REPLAY"
    auth_counter: int = 0
    msg_id: int = 0
    chunk_index: int = 0
    chunk_total: int = 1
    msg_crc16: int = 0
    message_bytes: bytes = b""


class BandDemodulator:
    """Sub-bit oversampled FSK demodulator supporting v1, v2, v2-MF, and v3 frames."""

    def __init__(
        self,
        mode: FrequencyMode,
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        bit_ms: int = DEFAULT_BIT_MS,
        snr_threshold: float = 2.2,
        spectrum_bars: int = 16,
        auth_key: bytes | None = None,
        replay_guard: ReplayGuard | None = None,
    ) -> None:
        self.mode = mode
        self.sample_rate = sample_rate
        self.bit_ms = bit_ms
        self.snr_threshold = snr_threshold
        self.spectrum_bars = spectrum_bars
        self.auth_key = auth_key
        self.replay_guard = replay_guard

        self.bit_samples, self.step_samples, self.win_samples = compute_timing(
            sample_rate, bit_ms
        )
        self._hann = np.hanning(self.win_samples)

        freqs = np.fft.rfftfreq(self.win_samples, d=1.0 / float(sample_rate))
        self._freqs = freqs
        bin_hz = sample_rate / float(self.win_samples)
        tol_hz = max(48.0, bin_hz * 1.45)
        self._f0_mask = np.abs(freqs - mode.f0) <= tol_hz
        self._f1_mask = np.abs(freqs - mode.f1) <= tol_hz

        excl_hz = max(110.0, tol_hz * 1.8)
        local_span = max(380.0, abs(mode.f1 - mode.f0) * 0.45)
        self._noise0_mask = (
            (np.abs(freqs - mode.f0) > excl_hz)
            & (np.abs(freqs - mode.f0) <= local_span)
            & (np.abs(freqs - mode.f1) > excl_hz)
            & (freqs >= 300.0)
        )
        self._noise1_mask = (
            (np.abs(freqs - mode.f1) > excl_hz)
            & (np.abs(freqs - mode.f1) <= local_span)
            & (np.abs(freqs - mode.f0) > excl_hz)
            & (freqs <= sample_rate * 0.48)
        )

        mid_hz = 0.5 * (mode.f0 + mode.f1)
        half_span = max(1200.0, abs(mode.f1 - mode.f0) * 1.3)
        self._noise_mask = (
            (freqs >= max(300.0, mid_hz - half_span))
            & (freqs <= min(sample_rate * 0.48, mid_hz + half_span))
            & (np.abs(freqs - mode.f0) > excl_hz)
            & (np.abs(freqs - mode.f1) > excl_hz)
        )

        vis_low, vis_high = spectrum_visual_bounds(mode.f0, mode.f1, sample_rate)
        edges = np.linspace(vis_low, vis_high, spectrum_bars + 1)
        self._vis_masks = [
            (freqs >= edges[i]) & (freqs <= edges[i + 1]) for i in range(spectrum_bars)
        ]

        self.latest_metrics = BandMetrics(mode=mode, spectrum_bins=[0.0] * spectrum_bars)
        # Optional observer called with every per-step BandMetrics (used by the link-check mode).
        self.metrics_sink: Callable[[BandMetrics], None] | None = None
        self._tick = 0
        # Each phase lane keeps (bit, score, snr, e0, e1)
        self._phase_histories: list[deque[tuple[int, float, float, float, float]]] = [
            deque(maxlen=SYNC_PATTERN_LEN) for _ in range(STEPS_PER_BIT)
        ]
        # Recent ticks keep (tick, e0, e1, snr) for uniform equalized triplet scoring.
        self._recent_energies: deque[tuple[int, float, float, float]] = deque(
            maxlen=STEPS_PER_BIT * 4
        )

        self._state = "SEARCH"  # SEARCH -> PENDING_LOCK -> LOCKED
        self._pending_deadline = 0
        self._pending_candidates: list[tuple[float, int, int, float, float, int]] = []
        self._f1_gain = 1.0
        self._ticks_to_sample = 0
        self._prev_locked_bit: int | None = None
        self._drift = 0.0
        self._frame_bits: list[int] = []
        self._expected_len: int | None = None
        self._emitted_bytes = 0
        self._low_snr_streak = 0
        self._frame_version = 1
        self._sync_kind = 1
        self._parity_len = 0
        self._body_meta_len: int | None = None
        self._body_tag_len = 0

    @property
    def is_locked(self) -> bool:
        """Whether this band currently holds a frame lock."""
        return self._state == "LOCKED"

    def reset_to_search(self) -> None:
        """Reset framing state while keeping continuous tick counter."""
        self._state = "SEARCH"
        self._pending_candidates.clear()
        self._f1_gain = 1.0
        self._ticks_to_sample = 0
        self._prev_locked_bit = None
        self._drift = 0.0
        self._frame_bits.clear()
        self._expected_len = None
        self._emitted_bytes = 0
        self._low_snr_streak = 0
        self._frame_version = 1
        self._sync_kind = 1
        self._parity_len = 0
        self._body_meta_len = None
        self._body_tag_len = 0
        for hist in self._phase_histories:
            hist.clear()

    def measure_window(self, window: np.ndarray, mag: np.ndarray | None = None) -> BandMetrics:
        """Measure f0/f1 energy and per-tone noise-normalized SNR from one window."""
        if mag is None:
            mag = compute_spectrum_mag(window, self._hann)

        e0 = float(np.max(mag[self._f0_mask])) if np.any(self._f0_mask) else 0.0
        e1 = float(np.max(mag[self._f1_mask])) if np.any(self._f1_mask) else 0.0

        noise_broad = (
            float(np.mean(mag[self._noise_mask])) if np.any(self._noise_mask) else 1e-9
        )
        noise_broad = max(noise_broad, 1e-9)
        noise0 = (
            max(float(np.mean(mag[self._noise0_mask])), noise_broad * 0.5)
            if np.any(self._noise0_mask)
            else noise_broad
        )
        noise1 = (
            max(float(np.mean(mag[self._noise1_mask])), noise_broad * 0.5)
            if np.any(self._noise1_mask)
            else noise_broad
        )

        snr0 = e0 / max(noise0, 1e-9)
        snr1 = e1 / max(noise1, 1e-9)
        snr = max(snr0, snr1)

        if self._state == "LOCKED":
            e1_adj = e1 * self._f1_gain
            score = (e1_adj - e0) / (e1_adj + e0 + 1e-9)
        else:
            # During sync search, normalize by local noise floor to cancel speaker/room tilt.
            score = (snr1 - snr0) / (snr1 + snr0 + 1e-9)

        vis_vals: list[float] = []
        for mask in self._vis_masks:
            if np.any(mask):
                val = float(np.max(mag[mask]))
                ratio = max(0.0, val / noise_broad - 1.0)
                vis_vals.append(min(1.0, math.log1p(ratio) / math.log1p(35.0)))
            else:
                vis_vals.append(0.0)

        metrics = BandMetrics(
            mode=self.mode,
            e0=e0,
            e1=e1,
            noise_floor=noise_broad,
            snr=snr,
            score=score,
            snr0=snr0,
            snr1=snr1,
            spectrum_bins=vis_vals,
        )
        self.latest_metrics = metrics
        if self.metrics_sink is not None:
            self.metrics_sink(metrics)
        return metrics

    def _matches_sync(
        self, hist: deque[tuple[int, float, float, float, float]]
    ) -> tuple[bool, float, float, float, int]:
        """Verify 24-bit preamble + SFD (v1 or v2), compute quality and f1/f0 gain equalization."""
        no_match = (False, 0.0, 0.0, 1.0, 0)
        if len(hist) < SYNC_PATTERN_LEN:
            return no_match
        items = list(hist)
        bits = [item[0] for item in items]

        tail_bits = bits[8:]
        version = next((ver for ver, pat in SYNC_TAILS.items() if tail_bits == pat), 0)
        if version == 0:
            return no_match
        expected_tail = SYNC_TAILS[version]

        lead_matches = sum(1 for a, b in zip(bits[:8], PREAMBLE_BITS[:8], strict=True) if a == b)
        if lead_matches < 6:
            return no_match

        tail_snrs = [item[2] for item in items[8:]]
        median_snr = float(np.median(tail_snrs))
        if median_snr < self.snr_threshold:
            return no_match

        mean_conf = float(np.mean([abs(item[1]) for item in items[8:]]))
        if mean_conf < 0.22:
            return no_match

        # Estimate speaker/mic frequency tilt from preamble/SFD bits matching 0 vs 1.
        e0_samples = [item[3] for item, exp in zip(items[8:], expected_tail, strict=True) if exp == 0]
        e1_samples = [item[4] for item, exp in zip(items[8:], expected_tail, strict=True) if exp == 1]
        med_e0 = float(np.median(e0_samples)) if e0_samples else 1.0
        med_e1 = float(np.median(e1_samples)) if e1_samples else 1.0
        f1_gain = max(0.35, min(3.0, med_e0 / max(med_e1, 1e-9)))

        quality = mean_conf * min(median_snr, 25.0)
        return True, quality, median_snr, f1_gain, version

    def _score_energies(self, e0: float, e1: float) -> float:
        """Compute bit score using locked f1_gain equalization."""
        e1_adj = e1 * self._f1_gain
        return (e1_adj - e0) / (e1_adj + e0 + 1e-9)

    def _sample_triplet_and_consume(
        self, scores: tuple[float, float, float], snr: float
    ) -> list[ReceiverEvent]:
        """Integrate 3 centered sub-bit samples, track clock drift, and decode bit."""
        prev_s, mid_s, next_s = scores
        weighted = (0.25 * prev_s) + (0.50 * mid_s) + (0.25 * next_s)
        bit = 1 if weighted >= 0.0 else 0

        nudge = 0
        if self._prev_locked_bit is not None and bit != self._prev_locked_bit:
            self._drift += abs(next_s) - abs(prev_s)
            if self._drift >= 0.85:
                nudge = 1
                self._drift = 0.0
            elif self._drift <= -0.85:
                nudge = -1
                self._drift = 0.0
        self._prev_locked_bit = bit
        self._ticks_to_sample = STEPS_PER_BIT + nudge
        return self._consume_locked_bit(bit, snr)

    def process_step(
        self, window: np.ndarray, mag: np.ndarray | None = None
    ) -> list[ReceiverEvent]:
        """Advance demodulator by one step_samples tick and emit any decoded events."""
        metrics = self.measure_window(window, mag=mag)
        raw_bit = 1 if metrics.score >= 0.0 else 0
        tick = self._tick
        self._tick += 1

        self._recent_energies.append((tick, metrics.e0, metrics.e1, metrics.snr))
        phase = tick % STEPS_PER_BIT
        events: list[ReceiverEvent] = []

        if self._state in ("SEARCH", "PENDING_LOCK"):
            hist = self._phase_histories[phase]
            hist.append((raw_bit, metrics.score, metrics.snr, metrics.e0, metrics.e1))
            matched, quality, med_snr, f1_gain, version = self._matches_sync(hist)
            if matched:
                if self._state == "SEARCH":
                    self._state = "PENDING_LOCK"
                    # Sweep nearly a full bit cycle so all 10 candidate phases compete cleanly.
                    self._pending_deadline = tick + STEPS_PER_BIT - 1
                    self._pending_candidates = [(quality, phase, tick, med_snr, f1_gain, version)]
                else:
                    self._pending_candidates.append((quality, phase, tick, med_snr, f1_gain, version))

            if self._state == "PENDING_LOCK" and tick >= self._pending_deadline:
                _, _, lock_tick, lock_snr, best_gain, best_sync_kind = max(
                    self._pending_candidates, key=lambda item: item[0]
                )
                wire_version = 2 if best_sync_kind == 4 else best_sync_kind
                self._state = "LOCKED"
                self._f1_gain = best_gain
                self._sync_kind = best_sync_kind
                self._frame_version = wire_version
                self._parity_len = 0
                self._body_meta_len = None
                self._body_tag_len = 0
                self._frame_bits = []
                self._expected_len = None
                self._emitted_bytes = 0
                self._low_snr_streak = 0
                self._prev_locked_bit = SYNC_LAST_BIT[best_sync_kind]  # final SFD bit
                self._drift = 0.0
                events.append(
                    ReceiverEvent(
                        kind="sync_locked",
                        mode=self.mode,
                        snr=lock_snr,
                        frame_version=wire_version,
                    )
                )

                recent_list = list(self._recent_energies)
                next_sample_tick = lock_tick + STEPS_PER_BIT + 1
                self._ticks_to_sample = next_sample_tick - tick
                if self._ticks_to_sample <= 0:
                    for idx, (r_tick, _, _, _) in enumerate(recent_list):
                        if r_tick == next_sample_tick and idx >= 2:
                            triplet = (
                                self._score_energies(recent_list[idx - 2][1], recent_list[idx - 2][2]),
                                self._score_energies(recent_list[idx - 1][1], recent_list[idx - 1][2]),
                                self._score_energies(recent_list[idx][1], recent_list[idx][2]),
                            )
                            events.extend(self._sample_triplet_and_consume(triplet, recent_list[idx - 1][3]))
                            next_sample_tick = r_tick + self._ticks_to_sample
                            self._ticks_to_sample = next_sample_tick - tick
                            if self._state != "LOCKED":
                                break
            return events

        # LOCKED state: count down to next center+1 triplet sample.
        self._ticks_to_sample -= 1
        if self._ticks_to_sample <= 0:
            recent = list(self._recent_energies)
            if len(recent) >= 3:
                triplet = (
                    self._score_energies(recent[-3][1], recent[-3][2]),
                    self._score_energies(recent[-2][1], recent[-2][2]),
                    self._score_energies(recent[-1][1], recent[-1][2]),
                )
                center_snr = recent[-2][3]
            else:
                s_now = self._score_energies(metrics.e0, metrics.e1)
                triplet = (s_now, s_now, s_now)
                center_snr = metrics.snr
            events.extend(self._sample_triplet_and_consume(triplet, center_snr))
        return events

    def _consume_locked_bit(self, bit: int, snr: float) -> list[ReceiverEvent]:
        """Accumulate locked bits and decode v1, v2, v2-MF, or v3 frames."""
        events: list[ReceiverEvent] = []
        if snr < max(1.25, self.snr_threshold * 0.60):
            self._low_snr_streak += 1
            if self._low_snr_streak >= 8:
                events.append(
                    ReceiverEvent(
                        kind="sync_lost",
                        mode=self.mode,
                        snr=snr,
                        frame_version=self._frame_version,
                    )
                )
                self.reset_to_search()
                return events
        else:
            self._low_snr_streak = 0

        if len(self._frame_bits) >= 4096:
            self.reset_to_search()
            return events
        self._frame_bits.append(bit)
        if self._sync_kind == 1:
            events.extend(self._consume_v1(snr))
        else:
            events.extend(self._consume_rs_envelope(snr))
        return events

    def _byte_event(
        self, raw_byte: int, snr: float, expected_len: int | None = None
    ) -> ReceiverEvent:
        self._emitted_bytes += 1
        bit_count = len(self._frame_bits)
        ch = chr(raw_byte) if 32 <= raw_byte <= 126 else f"\\x{raw_byte:02x}"
        return ReceiverEvent(
            kind="byte",
            mode=self.mode,
            char=ch,
            raw_byte=raw_byte,
            byte_index=self._emitted_bytes,
            expected_len=(self._expected_len or 0) if expected_len is None else expected_len,
            bits_snapshot="".join(str(b) for b in self._frame_bits[bit_count - 8 : bit_count]),
            snr=snr,
            frame_version=self._frame_version,
        )

    def _consume_v1(self, snr: float) -> list[ReceiverEvent]:
        """v1 frame: LEN + payload + CRC-8."""
        events: list[ReceiverEvent] = []
        bit_count = len(self._frame_bits)

        if self._expected_len is None and bit_count == 8:
            payload_len = bits_to_byte(self._frame_bits[:8])
            if payload_len == 0:
                self.reset_to_search()
                return events
            self._expected_len = payload_len

        if self._expected_len is not None and bit_count >= 16 and (bit_count % 8) == 0:
            byte_num = (bit_count // 8) - 1  # 1-based index into payload + crc
            raw_byte = bits_to_byte(self._frame_bits[bit_count - 8 : bit_count])

            if 1 <= byte_num <= self._expected_len:
                events.append(self._byte_event(raw_byte, snr))
            elif byte_num == self._expected_len + 1:
                body = bytes(
                    bits_to_byte(self._frame_bits[i * 8 : (i + 1) * 8])
                    for i in range(self._expected_len + 1)
                )
                payload_bytes = body[1:]
                expected_crc = crc8(body)
                actual_crc = raw_byte
                kind = "frame_ok" if actual_crc == expected_crc else "frame_crc_err"
                events.append(
                    ReceiverEvent(
                        kind=kind,
                        mode=self.mode,
                        expected_len=self._expected_len,
                        payload_bytes=payload_bytes,
                        crc_actual=actual_crc,
                        crc_expected=expected_crc,
                        snr=snr,
                    )
                )
                self.reset_to_search()

        return events

    def _consume_rs_envelope(self, snr: float) -> list[ReceiverEvent]:
        """Decode RS(3,1) header + RS(body + CRC-16) envelope for v2, v2-MF, and v3."""
        events: list[ReceiverEvent] = []
        bit_count = len(self._frame_bits)
        if bit_count % 8:
            return events
        byte_total = bit_count // 8
        hdr_bytes = 1 + FEC_HEADER_PARITY
        last_byte = bits_to_byte(self._frame_bits[bit_count - 8 : bit_count])

        if self._expected_len is None:
            if byte_total < hdr_bytes:
                return events
            header = bytes(
                bits_to_byte(self._frame_bits[i * 8 : (i + 1) * 8]) for i in range(hdr_bytes)
            )
            try:
                length = rs_decode(header, FEC_HEADER_PARITY)[0][0]
            except ReedSolomonError:
                length = 0
            if not 1 <= length <= FEC_MAX_PAYLOAD:
                events.append(
                    ReceiverEvent(
                        kind="sync_lost",
                        mode=self.mode,
                        snr=snr,
                        frame_version=self._frame_version,
                        note="length header unreadable",
                    )
                )
                self.reset_to_search()
                return events
            self._expected_len = length
            self._parity_len = fec_parity_len(length)
            if self._sync_kind == 2:
                self._body_meta_len = 0
                self._body_tag_len = 0
            elif self._sync_kind == 4:
                self._body_meta_len = MF_HEADER_LEN
                self._body_tag_len = 0
            else:
                self._body_meta_len = None
                self._body_tag_len = V3_TAG_LEN
            return events

        body_idx = byte_total - hdr_bytes
        length = self._expected_len
        if self._sync_kind == 3 and body_idx == 1 and self._body_meta_len is None:
            self._body_meta_len = 1 + 4 + (MF_HEADER_LEN if (last_byte & V3_FLAG_MULTIFRAME) else 0)
        if self._body_meta_len is not None:
            live_end = length - self._body_tag_len
            if self._body_meta_len < body_idx <= live_end:
                live_expected = max(1, live_end - self._body_meta_len)
                events.append(self._byte_event(last_byte, snr, expected_len=live_expected))

        if body_idx == length + 2 + self._parity_len:
            body = bytes(
                bits_to_byte(self._frame_bits[(hdr_bytes + i) * 8 : (hdr_bytes + i + 1) * 8])
                for i in range(body_idx)
            )
            events.append(self._decode_rs_body(body, length, snr))
            self.reset_to_search()
        return events

    def _decode_rs_body(self, body: bytes, length: int, snr: float) -> ReceiverEvent:
        """Apply Reed-Solomon decoding and dispatch to v2, v2-MF, or v3 validators."""
        raw_crc = int.from_bytes(body[length : length + 2], "big")
        try:
            data, fixed = rs_decode(body, self._parity_len)
        except ReedSolomonError:
            raw_inner = body[:length]
            return ReceiverEvent(
                kind="frame_crc_err",
                mode=self.mode,
                expected_len=length,
                payload_bytes=raw_inner if self._sync_kind == 2 else b"",
                crc_actual=raw_crc,
                crc_expected=crc16_ccitt(raw_inner),
                snr=snr,
                fec_corrected=0,
                crc_bits=16,
                frame_version=self._frame_version,
                auth_status="UNVERIFIED" if self._sync_kind == 3 else "",
                note="FEC could not repair this frame",
            )

        inner = data[:length]
        actual_crc = int.from_bytes(data[length : length + 2], "big")
        expected_crc = crc16_ccitt(inner)
        if self._sync_kind == 2:
            return self._build_v2_event(inner, actual_crc, expected_crc, fixed, snr)
        if self._sync_kind == 4:
            return self._build_v2_mf_event(inner, actual_crc, expected_crc, fixed, snr)
        return self._build_v3_event(inner, actual_crc, expected_crc, fixed, snr)

    def _build_v2_event(
        self, payload: bytes, actual_crc: int, expected_crc: int, fixed: int, snr: float
    ) -> ReceiverEvent:
        kind = "frame_ok" if actual_crc == expected_crc else "frame_crc_err"
        return ReceiverEvent(
            kind=kind,
            mode=self.mode,
            expected_len=len(payload),
            payload_bytes=payload,
            crc_actual=actual_crc,
            crc_expected=expected_crc,
            snr=snr,
            fec_corrected=fixed,
            crc_bits=16,
            frame_version=2,
        )

    def _build_v2_mf_event(
        self, inner: bytes, actual_crc: int, expected_crc: int, fixed: int, snr: float
    ) -> ReceiverEvent:
        if actual_crc != expected_crc:
            return ReceiverEvent(
                kind="frame_crc_err",
                mode=self.mode,
                expected_len=len(inner),
                crc_actual=actual_crc,
                crc_expected=expected_crc,
                snr=snr,
                fec_corrected=fixed,
                crc_bits=16,
                frame_version=2,
                note="CRC-16 mismatch in v2-MF chunk",
            )
        if len(inner) < MF_HEADER_LEN + 1:
            return ReceiverEvent(
                kind="frame_crc_err",
                mode=self.mode,
                expected_len=len(inner),
                crc_actual=actual_crc,
                crc_expected=expected_crc,
                snr=snr,
                fec_corrected=fixed,
                crc_bits=16,
                frame_version=2,
                note="Malformed v2-MF header length",
            )
        msg_id = int.from_bytes(inner[0:2], "big")
        chunk_idx = inner[2]
        chunk_total = inner[3]
        msg_crc16 = int.from_bytes(inner[4:6], "big")
        chunk_payload = inner[MF_HEADER_LEN:]
        if not (2 <= chunk_total <= 255 and 0 <= chunk_idx < chunk_total and chunk_payload):
            return ReceiverEvent(
                kind="frame_crc_err",
                mode=self.mode,
                expected_len=len(inner),
                crc_actual=actual_crc,
                crc_expected=expected_crc,
                snr=snr,
                fec_corrected=fixed,
                crc_bits=16,
                frame_version=2,
                note="Malformed v2-MF chunk metadata",
            )
        return ReceiverEvent(
            kind="frame_ok",
            mode=self.mode,
            expected_len=len(chunk_payload),
            payload_bytes=chunk_payload,
            crc_actual=actual_crc,
            crc_expected=expected_crc,
            snr=snr,
            fec_corrected=fixed,
            crc_bits=16,
            frame_version=2,
            msg_id=msg_id,
            chunk_index=chunk_idx,
            chunk_total=chunk_total,
            msg_crc16=msg_crc16,
        )

    def _build_v3_event(
        self, inner: bytes, actual_crc: int, expected_crc: int, fixed: int, snr: float
    ) -> ReceiverEvent:
        def _v3_err(note: str, counter: int = 0) -> ReceiverEvent:
            return ReceiverEvent(
                kind="frame_crc_err",
                mode=self.mode,
                expected_len=len(inner),
                crc_actual=actual_crc,
                crc_expected=expected_crc,
                snr=snr,
                fec_corrected=fixed,
                crc_bits=16,
                frame_version=3,
                auth_status="UNVERIFIED",
                auth_counter=counter,
                note=note,
            )

        if actual_crc != expected_crc:
            return _v3_err("CRC-16 mismatch in v3 frame")
        if len(inner) < 1 + 4 + V3_TAG_LEN + 1:
            return _v3_err("Malformed v3 frame length")

        flags = inner[0]
        counter = int.from_bytes(inner[1:5], "big")
        if flags & ~V3_FLAG_MULTIFRAME:
            return _v3_err("Unsupported v3 reserved flags", counter=counter)

        is_mf = bool(flags & V3_FLAG_MULTIFRAME)
        if is_mf:
            if len(inner) < 1 + 4 + MF_HEADER_LEN + 1 + V3_TAG_LEN:
                return _v3_err("Malformed v3 multi-frame length", counter=counter)
            mf_hdr = inner[5 : 5 + MF_HEADER_LEN]
            msg_id = int.from_bytes(mf_hdr[0:2], "big")
            chunk_idx = mf_hdr[2]
            chunk_total = mf_hdr[3]
            msg_crc16 = int.from_bytes(mf_hdr[4:6], "big")
            if not (2 <= chunk_total <= 255 and 0 <= chunk_idx < chunk_total):
                return _v3_err("Malformed v3 chunk metadata", counter=counter)
            payload_bytes = inner[5 + MF_HEADER_LEN : len(inner) - V3_TAG_LEN]
        else:
            mf_hdr = b""
            msg_id = 0
            chunk_idx = 0
            chunk_total = 1
            msg_crc16 = 0
            payload_bytes = inner[5 : len(inner) - V3_TAG_LEN]

        received_tag = inner[len(inner) - V3_TAG_LEN :]
        note = ""
        if self.auth_key is None:
            auth_status = "UNVERIFIED"
            note = "No PSK configured on receiver"
        else:
            expected_tag = derive_v3_tag(
                self.auth_key,
                flags=flags,
                counter=counter,
                payload=payload_bytes,
                mf_header=mf_hdr,
            )
            mac_valid = hmac.compare_digest(received_tag, expected_tag)
            if self.replay_guard is not None:
                auth_status = self.replay_guard.check_and_accept(counter, mac_valid=mac_valid)
            else:
                auth_status = "AUTHENTIC" if mac_valid else "UNVERIFIED"
            if auth_status == "UNVERIFIED":
                note = "HMAC-SHA256 verification failed"
            elif auth_status == "REPLAY":
                note = f"Replayed counter {counter}"

        return ReceiverEvent(
            kind="frame_ok",
            mode=self.mode,
            expected_len=len(payload_bytes),
            payload_bytes=payload_bytes,
            crc_actual=actual_crc,
            crc_expected=expected_crc,
            snr=snr,
            fec_corrected=fixed,
            crc_bits=16,
            frame_version=3,
            note=note,
            auth_status=auth_status,
            auth_counter=counter,
            msg_id=msg_id,
            chunk_index=chunk_idx,
            chunk_total=chunk_total,
            msg_crc16=msg_crc16,
        )


@dataclass
class _PartialMessage:
    msg_crc16: int
    chunk_total: int
    chunks: dict[int, bytes] = field(default_factory=dict)
    total_fec_corrected: int = 0


class MessageAssembler:
    """Bounded multi-frame chunk reassembler for v2-MF and authenticated v3 messages."""

    def __init__(self, *, max_active: int = 16) -> None:
        if max_active < 1:
            raise ValueError("max_active must be >= 1")
        self.max_active = max_active
        self._active: OrderedDict[tuple[str, int, int, int], _PartialMessage] = OrderedDict()

    def ingest(self, event: ReceiverEvent) -> list[ReceiverEvent]:
        """Accept a decoded chunk event and return ``message_ok``/``message_crc_err`` when complete."""
        if event.kind != "frame_ok" or event.chunk_total <= 1:
            return []
        if event.frame_version == 3 and event.auth_status != "AUTHENTIC":
            return []
        if not 0 <= event.chunk_index < event.chunk_total:
            return []

        key = (event.mode.name, event.frame_version, event.msg_id, event.chunk_total)
        entry = self._active.get(key)
        if entry is None or entry.msg_crc16 != event.msg_crc16:
            entry = _PartialMessage(msg_crc16=event.msg_crc16, chunk_total=event.chunk_total)
            self._active[key] = entry
        self._active.move_to_end(key)
        while len(self._active) > self.max_active:
            self._active.popitem(last=False)

        if event.chunk_index not in entry.chunks:
            entry.total_fec_corrected += event.fec_corrected
        entry.chunks[event.chunk_index] = event.payload_bytes

        if len(entry.chunks) < entry.chunk_total:
            return []

        del self._active[key]
        reassembled = b"".join(entry.chunks[idx] for idx in range(entry.chunk_total))
        actual_crc = crc16_ccitt(reassembled)
        if actual_crc == entry.msg_crc16:
            return [
                ReceiverEvent(
                    kind="message_ok",
                    mode=event.mode,
                    expected_len=len(reassembled),
                    payload_bytes=reassembled,
                    message_bytes=reassembled,
                    crc_actual=actual_crc,
                    crc_expected=entry.msg_crc16,
                    snr=event.snr,
                    fec_corrected=entry.total_fec_corrected,
                    crc_bits=16,
                    frame_version=event.frame_version,
                    auth_status=event.auth_status,
                    auth_counter=event.auth_counter,
                    msg_id=event.msg_id,
                    chunk_index=event.chunk_index,
                    chunk_total=entry.chunk_total,
                    msg_crc16=entry.msg_crc16,
                )
            ]
        return [
            ReceiverEvent(
                kind="message_crc_err",
                mode=event.mode,
                expected_len=len(reassembled),
                payload_bytes=reassembled,
                message_bytes=reassembled,
                crc_actual=actual_crc,
                crc_expected=entry.msg_crc16,
                snr=event.snr,
                fec_corrected=entry.total_fec_corrected,
                crc_bits=16,
                frame_version=event.frame_version,
                auth_status=event.auth_status,
                auth_counter=event.auth_counter,
                msg_id=event.msg_id,
                chunk_index=event.chunk_index,
                chunk_total=entry.chunk_total,
                msg_crc16=entry.msg_crc16,
                note="Multi-frame message CRC-16 mismatch",
            )
        ]


class StreamDemodulator:
    """Buffers PCM chunks and drives one or more BandDemodulators with a shared FFT."""

    def __init__(
        self,
        modes: list[FrequencyMode],
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        bit_ms: int = DEFAULT_BIT_MS,
        snr_threshold: float = 2.2,
        spectrum_bars: int = 16,
        exclusive_lock: bool = True,
        auth_key: bytes | None = None,
        replay_guard: ReplayGuard | None = None,
        assemble_multiframe: bool = True,
    ) -> None:
        if not modes:
            raise ValueError("At least one FrequencyMode is required")
        self.sample_rate = sample_rate
        self.bit_ms = bit_ms
        self.snr_threshold = snr_threshold
        self.spectrum_bars = spectrum_bars
        self.exclusive_lock = exclusive_lock
        self.auth_key = auth_key
        self.replay_guard = ReplayGuard() if replay_guard is None else replay_guard
        self.assembler: MessageAssembler | None = (
            MessageAssembler() if assemble_multiframe else None
        )
        self.bit_samples, self.step_samples, self.win_samples = compute_timing(
            sample_rate, bit_ms
        )
        self._hann = np.hanning(self.win_samples)
        self._buffer = np.zeros(0, dtype=np.float64)
        self._locked_demod: BandDemodulator | None = None
        self.demodulators = self._build_demodulators(modes)

    def _build_demodulators(self, modes: list[FrequencyMode]) -> list[BandDemodulator]:
        return [
            BandDemodulator(
                mode,
                sample_rate=self.sample_rate,
                bit_ms=self.bit_ms,
                snr_threshold=self.snr_threshold,
                spectrum_bars=self.spectrum_bars,
                auth_key=self.auth_key,
                replay_guard=self.replay_guard,
            )
            for mode in modes
        ]

    def reconfigure_modes(self, modes: list[FrequencyMode]) -> None:
        """Replace active band demodulators live while preserving buffer and replay state."""
        if not modes:
            raise ValueError("At least one FrequencyMode is required")
        self._locked_demod = None
        self.demodulators = self._build_demodulators(modes)

    def feed(self, samples: np.ndarray) -> list[ReceiverEvent]:
        """Feed mono float64 samples in [-1, 1] and return all decoded events."""
        if samples.size == 0:
            return []
        clean = samples.astype(np.float64, copy=False)
        if not np.all(np.isfinite(clean)):
            clean = np.nan_to_num(clean, nan=0.0, posinf=1.0, neginf=-1.0)
        self._buffer = np.concatenate([self._buffer, clean])
        events: list[ReceiverEvent] = []
        pos = 0
        limit = self._buffer.size - self.win_samples
        while pos <= limit:
            window = self._buffer[pos : pos + self.win_samples]
            mag = compute_spectrum_mag(window, self._hann)
            step_events: list[ReceiverEvent] = []
            if self.exclusive_lock and self._locked_demod is not None:
                for demod in self.demodulators:
                    if demod is self._locked_demod:
                        step_events.extend(demod.process_step(window, mag=mag))
                    else:
                        demod.measure_window(window, mag=mag)
                if not self._locked_demod.is_locked:
                    self._locked_demod = None
                    for demod in self.demodulators:
                        demod.reset_to_search()
            else:
                per_demod: list[tuple[BandDemodulator, list[ReceiverEvent]]] = []
                for demod in self.demodulators:
                    d_events = demod.process_step(window, mag=mag)
                    per_demod.append((demod, d_events))
                if self.exclusive_lock:
                    locked = [(d, evs) for d, evs in per_demod if d.is_locked]
                    if locked:
                        if len(locked) == 1:
                            winner, win_evs = locked[0]
                        else:
                            def _lock_rank(item: tuple[BandDemodulator, list[ReceiverEvent]]) -> tuple[float, float]:
                                d_obj, evs = item
                                lock_snr = max(
                                    (e.snr for e in evs if e.kind == "sync_locked"),
                                    default=d_obj.latest_metrics.snr,
                                )
                                sig_power = d_obj.latest_metrics.e0 + d_obj.latest_metrics.e1
                                return (sig_power * lock_snr, lock_snr)

                            winner, win_evs = max(locked, key=_lock_rank)
                        self._locked_demod = winner
                        for other in self.demodulators:
                            if other is not winner:
                                other.reset_to_search()
                        step_events.extend(win_evs)
                    else:
                        for _, d_events in per_demod:
                            step_events.extend(d_events)
                else:
                    for _, d_events in per_demod:
                        step_events.extend(d_events)
            for ev in step_events:
                events.append(ev)
                if self.assembler is not None and ev.kind == "frame_ok":
                    events.extend(self.assembler.ingest(ev))
            pos += self.step_samples
        if pos > 0:
            self._buffer = self._buffer[pos:]
        return events

    def flush(self) -> list[ReceiverEvent]:
        """Pad one window of trailing silence so the final bit completes cleanly."""
        return self.feed(np.zeros(self.win_samples, dtype=np.float64))
