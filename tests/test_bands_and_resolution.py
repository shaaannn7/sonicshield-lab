"""Tests for canonical frequency band registry, validation, roundtrips, and property invariants."""

from __future__ import annotations

import hashlib
import math
import warnings

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from sonicshield_lab.core.bands import (
    BAND_ALIASES,
    BAND_PRESETS,
    Band,
    band_from_frequency_mode,
    band_name_for_tones,
    band_to_frequency_mode,
    min_tone_separation_hz,
    resolve_band,
    resolve_rx_bands,
)
from sonicshield_lab.core.detector import AcousticMonitor
from sonicshield_lab.core.modem import (
    MODE_PRESETS,
    ReplayGuard,
    StreamDemodulator,
    encode_frame_v3,
    float_to_pcm16,
    synthesize_fsk_samples,
)


def _decode_stream(
    samples: np.ndarray,
    modes: list,
    *,
    sample_rate: int,
    bit_ms: int,
    auth_key: bytes | None = None,
) -> list:
    demod = StreamDemodulator(
        modes,
        sample_rate=sample_rate,
        bit_ms=bit_ms,
        auth_key=auth_key,
        replay_guard=ReplayGuard() if auth_key is not None else None,
    )
    lead = np.zeros(int(sample_rate * 0.1), dtype=np.float64)
    tail = np.zeros(int(sample_rate * 0.2), dtype=np.float64)
    events = demod.feed(np.concatenate([lead, samples, tail])) + demod.flush()
    return [ev for ev in events if ev.kind == "frame_ok"]


def test_band_presets_aliases_and_precedence() -> None:
    assert set(BAND_PRESETS.keys()) == {"audible", "mid", "ultrasonic"}
    assert BAND_PRESETS["audible"] == Band("audible", 1800.0, 2600.0, "Audible Modem (1.8 / 2.6 kHz)", True)
    assert BAND_PRESETS["mid"] == Band("mid", 7200.0, 8100.0, "Mid-Freq Band (7.2 / 8.1 kHz)", True)
    assert BAND_PRESETS["ultrasonic"] == Band(
        "ultrasonic", 16200.0, 17200.0, "Ultrasonic Stage (16.2 / 17.2 kHz)", False
    )
    assert BAND_ALIASES == {"normal": "audible", "high": "ultrasonic"}

    assert resolve_band() == BAND_PRESETS["audible"]
    assert resolve_band("normal") == BAND_PRESETS["audible"]
    assert resolve_band("high") == BAND_PRESETS["ultrasonic"]
    assert resolve_band("MID") == BAND_PRESETS["mid"]

    custom = resolve_band(f0=4200, f1=5100, sample_rate=48000)
    assert custom.name == "custom"
    assert custom.f0 == 4200.0
    assert custom.f1 == 5100.0
    assert custom.audible is True

    custom_ultra = resolve_band(f0=14500, f1=15500, sample_rate=48000)
    assert custom_ultra.audible is False
    assert band_name_for_tones(7200.0, 8100.0) == "mid"
    assert band_name_for_tones(4200.0, 5100.0) == "custom"
    assert band_from_frequency_mode(MODE_PRESETS["high"]) == BAND_PRESETS["ultrasonic"]


def test_band_validation_failures_and_warnings() -> None:
    # Name + custom pair together
    for bad_name in ("audible", "mid", "ultrasonic", "normal", "high", "custom"):
        with pytest.raises(ValueError):
            resolve_band(bad_name, f0=4000, f1=5000)

    # Half-specified custom pair
    with pytest.raises(ValueError):
        resolve_band(f0=1800)
    with pytest.raises(ValueError):
        resolve_band(f1=2600)

    # Auto rejected for resolve_band (TX helper)
    with pytest.raises(ValueError, match="auto"):
        resolve_band("auto")

    # Unknown name
    with pytest.raises(ValueError):
        resolve_band("subsonic")

    # Range, finiteness, identity, Nyquist, and separation failures
    bad_pairs = [
        (0.0, 1000.0, 48000, 50),
        (-1800.0, 2600.0, 48000, 50),
        (math.nan, 2600.0, 48000, 50),
        (1800.0, math.inf, 48000, 50),
        (2000.0, 2000.0, 48000, 50),
        (499.0, 2000.0, 48000, 50),
        (2000.0, 22501.0, 96000, 50),
        (1800.0, 21700.0, 48000, 50),   # >= 0.45 * 48000 = 21600
        (1800.0, 19900.0, 44100, 50),   # >= 0.45 * 44100 = 19845
        (1800.0, 1950.0, 48000, 50),    # < min sep 180 Hz at 50 ms
        (1800.0, 2150.0, 48000, 20),    # 350 < 450 Hz at 20 ms
    ]
    for f0, f1, sr, bms in bad_pairs:
        with pytest.raises(ValueError):
            resolve_band(f0=f0, f1=f1, sample_rate=sr, bit_ms=bms)

    # Ultrasonic rejected when below Nyquist safety ratio at low sample rate
    with pytest.raises(ValueError):
        resolve_band("ultrasonic", sample_rate=22050)

    # Non-fatal warning > 18 kHz
    with warnings.catch_warnings(record=True) as rec:
        warnings.simplefilter("always")
        b_hi = resolve_band(f0=18200.0, f1=19100.0, sample_rate=48000)
        assert b_hi.audible is False
        assert any("18000 Hz" in str(w.message) or "18 kHz" in str(w.message) for w in rec)

    # Non-fatal warning when ultrasonic at < 44.1 kHz (while within 0.45 * 40000 = 18000 Hz)
    with warnings.catch_warnings(record=True) as rec2:
        warnings.simplefilter("always")
        b_sr = resolve_band("ultrasonic", sample_rate=40000)
        assert b_sr.name == "ultrasonic"
        assert any("44100 Hz" in str(w.message) for w in rec2)


def test_rx_auto_resolution_filters_by_sample_rate() -> None:
    auto_48 = resolve_rx_bands("auto", sample_rate=48000)
    assert [b.name for b in auto_48] == ["ultrasonic", "mid", "audible"]

    auto_22 = resolve_rx_bands("auto", sample_rate=22050)
    assert [b.name for b in auto_22] == ["mid", "audible"]

    single = resolve_rx_bands("mid", sample_rate=48000)
    assert [b.name for b in single] == ["mid"]


def test_golden_020_tx_pcm_byte_identical() -> None:
    s_aud = float_to_pcm16(synthesize_fsk_samples(b"SONICSHIELD_020_GOLDEN", MODE_PRESETS["audible"]))
    s_high = float_to_pcm16(
        synthesize_fsk_samples(b"SONICSHIELD_020_GOLDEN", MODE_PRESETS["high"], fec=True)
    )
    assert hashlib.sha256(s_aud.tobytes()).hexdigest() == (
        "8d143aed3887e94adf26ce6d22ee60befc56465542de818a56d80001d9a02ed1"
    )
    assert hashlib.sha256(s_high.tobytes()).hexdigest() == (
        "6467d8a9e0673bd4fd0e78e686cad3ad6483ec520eb9579973a962526d03dfdb"
    )


@pytest.mark.parametrize("sample_rate", [44100, 48000])
@pytest.mark.parametrize(
    "band",
    [
        resolve_band("audible"),
        resolve_band("mid"),
        resolve_band("ultrasonic"),
        resolve_band(f0=3400.0, f1=4400.0),
        resolve_band(f0=11000.0, f1=12200.0),
    ],
)
@pytest.mark.parametrize("version", [1, 2, 3])
def test_roundtrip_all_bands_versions_and_sample_rates(
    sample_rate: int,
    band: Band,
    version: int,
) -> None:
    mode = band_to_frequency_mode(band)
    msg = f"B{band.name[:3].upper()}_SR{sample_rate}_V{version}".encode("ascii")
    key = b"roundtrip-band-test-key-030"
    rx_modes = [band_to_frequency_mode(b) for b in resolve_rx_bands("auto", sample_rate=sample_rate)]
    if band.name == "custom":
        rx_modes = [mode]

    if version == 1:
        sig = synthesize_fsk_samples(msg, mode, sample_rate=sample_rate, bit_ms=30, fec=False)
        ok = _decode_stream(sig, rx_modes, sample_rate=sample_rate, bit_ms=30)
    elif version == 2:
        sig = synthesize_fsk_samples(msg, mode, sample_rate=sample_rate, bit_ms=30, fec=True)
        ok = _decode_stream(sig, rx_modes, sample_rate=sample_rate, bit_ms=30)
    else:
        bits = encode_frame_v3(msg, key=key, counter=version + 10)
        sig = synthesize_fsk_samples(b"", mode, sample_rate=sample_rate, bit_ms=30, frame_bits=bits)
        ok = _decode_stream(sig, rx_modes, sample_rate=sample_rate, bit_ms=30, auth_key=key)

    assert len(ok) == 1
    assert ok[0].frame_version == version
    assert ok[0].payload_bytes == msg
    if band.name != "custom":
        assert ok[0].mode.name == band.name


@given(
    sample_rate=st.sampled_from([22050, 44100, 48000, 96000]),
    bit_ms=st.sampled_from([25, 30, 50, 100]),
    f0=st.integers(min_value=600, max_value=18000),
    delta=st.integers(min_value=350, max_value=4000),
)
@settings(max_examples=20, deadline=None)
def test_property_valid_frequencies_roundtrip(
    sample_rate: int, bit_ms: int, f0: int, delta: int
) -> None:
    f1 = f0 + delta
    if f1 >= 0.45 * sample_rate or f1 > 22500:
        with pytest.raises(ValueError):
            resolve_band(f0=float(f0), f1=float(f1), sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)
        return
    if delta < min_tone_separation_hz(bit_ms):
        with pytest.raises(ValueError):
            resolve_band(f0=float(f0), f1=float(f1), sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)
        return

    band = resolve_band(
        f0=float(f0),
        f1=float(f1),
        sample_rate=sample_rate,
        bit_ms=bit_ms,
        emit_warnings=False,
    )
    mode = band_to_frequency_mode(band)
    sig = synthesize_fsk_samples(b"HYP", mode, sample_rate=sample_rate, bit_ms=bit_ms, fec=True)
    ok = _decode_stream(sig, [mode], sample_rate=sample_rate, bit_ms=bit_ms)
    assert [ev.payload_bytes for ev in ok] == [b"HYP"]


@given(
    f0=st.one_of(st.floats(allow_nan=True, allow_infinity=True), st.integers(-10000, 30000)),
    f1=st.one_of(st.floats(allow_nan=True, allow_infinity=True), st.integers(-10000, 30000)),
    sample_rate=st.sampled_from([8000, 22050, 44100, 48000]),
    bit_ms=st.sampled_from([20, 30, 50, 100]),
)
@settings(max_examples=80, deadline=None)
def test_property_invalid_frequencies_never_crash(
    f0: float, f1: float, sample_rate: int, bit_ms: int
) -> None:
    is_valid = (
        math.isfinite(f0)
        and math.isfinite(f1)
        and f0 != f1
        and 500.0 <= f0 <= 22500.0
        and 500.0 <= f1 <= 22500.0
        and f0 < 0.45 * sample_rate
        and f1 < 0.45 * sample_rate
        and abs(f1 - f0) >= min_tone_separation_hz(bit_ms)
    )
    if is_valid:
        band = resolve_band(
            f0=f0, f1=f1, sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False
        )
        assert band.name == "custom"
    else:
        with pytest.raises(ValueError):
            resolve_band(f0=f0, f1=f1, sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)


def test_acoustic_monitor_detects_all_three_bands() -> None:
    for band_key in ("audible", "mid", "ultrasonic"):
        band = BAND_PRESETS[band_key]
        sig = synthesize_fsk_samples(
            f"MON_{band_key.upper()}".encode("ascii"),
            band_to_frequency_mode(band),
            sample_rate=48000,
            bit_ms=50,
            fec=True,
        )
        mon = AcousticMonitor(sample_rate=48000, decode_protocol=True, decode_bit_ms=50)
        alerts = mon.feed(sig) + mon.flush()
        assert any(a.band == band_key for a in alerts), f"Monitor missed band {band_key}: {alerts}"
        assert any(a.decoded_text == f"MON_{band_key.upper()}" for a in alerts)
