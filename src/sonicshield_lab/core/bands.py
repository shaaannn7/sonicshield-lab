"""Canonical frequency band registry, resolution, and DSP validation bounds."""

from __future__ import annotations

import logging
import math
import warnings
from dataclasses import dataclass

logger = logging.getLogger(__name__)

DEFAULT_SAMPLE_RATE = 48000
DEFAULT_BIT_MS = 50
MIN_SAMPLE_RATE = 8000
MAX_SAMPLE_RATE = 192000
MIN_BIT_MS = 20
MAX_BIT_MS = 500

MIN_TONE_HZ = 500.0
MAX_TONE_HZ = 22500.0
WARN_ROLLOFF_HZ = 18000.0
AUDIBLE_MAX_HZ = 14000.0
ULTRASONIC_MIN_SAMPLE_RATE = 44100
NYQUIST_SAFETY_RATIO = 0.45


@dataclass(frozen=True)
class FrequencyMode:
    """Frequency pair and descriptive label for an FSK channel."""

    name: str
    label: str
    f0: float
    f1: float


@dataclass(frozen=True)
class Band:
    """Validated acoustic carrier band specification."""

    name: str
    f0: float
    f1: float
    description: str
    audible: bool

    def to_frequency_mode(self, *, legacy_high_name: bool = False) -> FrequencyMode:
        """Convert this Band to a ``FrequencyMode`` used by the DSP demodulator."""
        return band_to_frequency_mode(self, legacy_high_name=legacy_high_name)


BAND_PRESETS: dict[str, Band] = {
    "audible": Band(
        name="audible",
        f0=1800.0,
        f1=2600.0,
        description="Audible Modem (1.8 / 2.6 kHz)",
        audible=True,
    ),
    "mid": Band(
        name="mid",
        f0=7200.0,
        f1=8100.0,
        description="Mid-Freq Band (7.2 / 8.1 kHz)",
        audible=True,
    ),
    "ultrasonic": Band(
        name="ultrasonic",
        f0=16200.0,
        f1=17200.0,
        description="Ultrasonic Stage (16.2 / 17.2 kHz)",
        audible=False,
    ),
}

BAND_ALIASES: dict[str, str] = {
    "normal": "audible",
    "high": "ultrasonic",
}

RX_AUTO_ORDER: tuple[str, ...] = ("ultrasonic", "mid", "audible")


def _check_finite_number(value: object, field_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field_name} must be a numeric value (got {value!r})")
    num = float(value)
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be finite (got {value!r})")
    return num


def validate_sample_rate(sample_rate: int) -> int:
    """Validate audio sample rate bounds in Hz."""
    num = _check_finite_number(sample_rate, "sample_rate")
    sr = int(round(num))
    if sr != num or sr < MIN_SAMPLE_RATE or sr > MAX_SAMPLE_RATE:
        raise ValueError(
            f"sample_rate must be an integer in {MIN_SAMPLE_RATE}..{MAX_SAMPLE_RATE} Hz (got {sample_rate!r})"
        )
    return sr


def validate_bit_ms(bit_ms: int) -> int:
    """Validate FSK bit duration bounds in milliseconds."""
    num = _check_finite_number(bit_ms, "bit_ms")
    bms = int(round(num))
    if bms != num or bms < MIN_BIT_MS or bms > MAX_BIT_MS:
        raise ValueError(
            f"bit_ms must be an integer in {MIN_BIT_MS}..{MAX_BIT_MS} ms (got {bit_ms!r})"
        )
    return bms


def min_tone_separation_hz(bit_ms: int = DEFAULT_BIT_MS) -> float:
    """Minimum mark/space tone separation (Hz) for Hann FFT demodulator separability.

    Derived from ``compute_timing()`` where ``win_samples = 0.6 * bit_samples`` gives
    FFT bin spacing ``bin_hz ≈ 1666.7 / bit_ms``. Requiring ``ceil(9000 / bit_ms)`` (~5.4 bins)
    with a 160 Hz floor guarantees disjoint Hann main lobes (4 bins) and ``BandDemodulator``
    noise-exclusion windows at every supported bit duration.
    """
    bms = validate_bit_ms(bit_ms)
    return max(160.0, float(math.ceil(9000.0 / float(bms))))


def canonical_band_name(name: str) -> str:
    """Resolve a preset name or alias into its canonical band name."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"Band name must be a non-empty string (got {name!r})")
    cleaned = name.strip().lower()
    if cleaned in BAND_PRESETS:
        return cleaned
    if cleaned in BAND_ALIASES:
        return BAND_ALIASES[cleaned]
    if cleaned == "auto":
        return "auto"
    valid = ", ".join([*BAND_PRESETS.keys(), *BAND_ALIASES.keys(), "auto"])
    raise ValueError(f"Unknown band {name!r}; expected one of: {valid}")


def band_name_for_tones(f0: float, f1: float) -> str:
    """Return canonical preset name matching (f0, f1), or 'custom' otherwise."""
    for preset in BAND_PRESETS.values():
        if math.isclose(float(f0), preset.f0, abs_tol=1e-6) and math.isclose(
            float(f1), preset.f1, abs_tol=1e-6
        ):
            return preset.name
    return "custom"


def validate_band_frequencies(
    f0: float,
    f1: float,
    *,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    bit_ms: int = DEFAULT_BIT_MS,
) -> tuple[float, float]:
    """Validate an (f0, f1) carrier pair against acoustic range, Nyquist, and separation bounds."""
    sr = validate_sample_rate(sample_rate)
    bms = validate_bit_ms(bit_ms)
    val0 = _check_finite_number(f0, "f0")
    val1 = _check_finite_number(f1, "f1")
    if val0 <= 0.0 or val1 <= 0.0:
        raise ValueError(f"f0 ({val0} Hz) and f1 ({val1} Hz) must both be positive")
    if val0 == val1:
        raise ValueError(f"f0 ({val0} Hz) and f1 ({val1} Hz) must be distinct")
    for label, hz in (("f0", val0), ("f1", val1)):
        if hz < MIN_TONE_HZ or hz > MAX_TONE_HZ:
            raise ValueError(
                f"{label} ({hz:.1f} Hz) must be within {MIN_TONE_HZ:.0f}..{MAX_TONE_HZ:.0f} Hz"
            )
    nyq_limit = NYQUIST_SAFETY_RATIO * float(sr)
    if val0 >= nyq_limit or val1 >= nyq_limit:
        raise ValueError(
            f"Frequencies ({val0:.1f}, {val1:.1f} Hz) exceed {NYQUIST_SAFETY_RATIO:.2f}x Nyquist "
            f"margin (< {nyq_limit:.1f} Hz at sample_rate={sr} Hz)"
        )
    min_sep = min_tone_separation_hz(bms)
    if abs(val1 - val0) < min_sep:
        raise ValueError(
            f"|f1 - f0| = {abs(val1 - val0):.1f} Hz is below minimum {min_sep:.0f} Hz separation "
            f"required for bit_ms={bms} ms"
        )
    return val0, val1


def collect_band_warnings(band: Band, *, sample_rate: int = DEFAULT_SAMPLE_RATE) -> list[str]:
    """Return non-fatal hardware/acoustics warnings for a resolved band and sample rate."""
    warns: list[str] = []
    sr = validate_sample_rate(sample_rate)
    high_hz = max(band.f0, band.f1)
    if high_hz > WARN_ROLLOFF_HZ:
        warns.append(
            f"Tone {high_hz:.0f} Hz is above {WARN_ROLLOFF_HZ:.0f} Hz; many laptop microphones "
            "and speakers attenuate sharply above 18 kHz."
        )
    if not band.audible and sr < ULTRASONIC_MIN_SAMPLE_RATE:
        warns.append(
            f"Ultrasonic band ({band.f0:.0f}/{band.f1:.0f} Hz) selected at sample_rate={sr} Hz "
            f"(< {ULTRASONIC_MIN_SAMPLE_RATE} Hz); recommend 44100 Hz or 48000 Hz."
        )
    return warns


def emit_band_warnings(band: Band, *, sample_rate: int = DEFAULT_SAMPLE_RATE) -> list[str]:
    """Log and emit non-fatal UserWarning alerts for a band configuration."""
    warns = collect_band_warnings(band, sample_rate=sample_rate)
    for msg in warns:
        logger.warning("%s", msg)
        warnings.warn(msg, UserWarning, stacklevel=2)
    return warns


def resolve_band(
    name: str | None = None,
    f0: float | None = None,
    f1: float | None = None,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    bit_ms: int = DEFAULT_BIT_MS,
    *,
    emit_warnings: bool = True,
) -> Band:
    """Resolve and validate a frequency band preset or custom (f0, f1) carrier pair.

    Rules:
    - Preset ``name`` and custom ``f0``/``f1`` cannot be combined.
    - ``name="auto"`` is rejected here (use ``resolve_rx_bands()`` for RX/check/monitor).
    - Default when neither preset nor custom frequencies are supplied is ``"audible"``.
    """
    sr = validate_sample_rate(sample_rate)
    bms = validate_bit_ms(bit_ms)

    has_name = name is not None and (not isinstance(name, str) or name.strip() != "")
    if isinstance(name, str) and name == "":
        has_name = False
    has_f0 = f0 is not None
    has_f1 = f1 is not None

    if has_name and (has_f0 or has_f1):
        raise ValueError(
            "Specify either a band preset name OR custom --f0/--f1 frequencies, not both"
        )

    if has_f0 or has_f1:
        if f0 is None or f1 is None:
            raise ValueError("Provide both f0 and f1 when configuring custom frequencies")
        val0, val1 = validate_band_frequencies(f0, f1, sample_rate=sr, bit_ms=bms)
        band = Band(
            name="custom",
            f0=val0,
            f1=val1,
            description=f"Custom ({val0:.0f} / {val1:.0f} Hz)",
            audible=max(val0, val1) < AUDIBLE_MAX_HZ,
        )
    else:
        raw = name if has_name and name is not None else "audible"
        canon = canonical_band_name(raw)
        if canon == "auto":
            raise ValueError(
                "Band 'auto' is only supported on RX, check, and monitor; select 'audible', "
                "'mid', 'ultrasonic', or custom --f0/--f1"
            )
        preset = BAND_PRESETS[canon]
        validate_band_frequencies(preset.f0, preset.f1, sample_rate=sr, bit_ms=bms)
        band = preset

    if emit_warnings:
        emit_band_warnings(band, sample_rate=sr)
    return band


def resolve_rx_bands(
    name: str | None = None,
    f0: float | None = None,
    f1: float | None = None,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    bit_ms: int = DEFAULT_BIT_MS,
    *,
    emit_warnings: bool = True,
) -> list[Band]:
    """Resolve one band or ``auto`` (all presets fitting sample_rate) for RX/check/monitor."""
    sr = validate_sample_rate(sample_rate)
    bms = validate_bit_ms(bit_ms)

    has_name = name is not None and (not isinstance(name, str) or name.strip() != "")
    if isinstance(name, str) and name == "":
        has_name = False
    has_custom = f0 is not None or f1 is not None

    if has_name and has_custom:
        raise ValueError(
            "Specify either a band preset name OR custom --f0/--f1 frequencies, not both"
        )

    if has_custom:
        return [resolve_band(name=None, f0=f0, f1=f1, sample_rate=sr, bit_ms=bms, emit_warnings=emit_warnings)]

    canon = "auto" if not has_name or name is None else canonical_band_name(name)
    if canon != "auto":
        return [resolve_band(name=canon, sample_rate=sr, bit_ms=bms, emit_warnings=emit_warnings)]

    nyq_limit = NYQUIST_SAFETY_RATIO * float(sr)
    min_sep = min_tone_separation_hz(bms)
    bands: list[Band] = []
    for key in RX_AUTO_ORDER:
        preset = BAND_PRESETS[key]
        if (
            max(preset.f0, preset.f1) < nyq_limit
            and abs(preset.f1 - preset.f0) >= min_sep
        ):
            bands.append(preset)
            if emit_warnings:
                emit_band_warnings(preset, sample_rate=sr)
    if not bands:
        raise ValueError(
            f"No preset bands fit within sample_rate={sr} Hz and bit_ms={bms} ms"
        )
    return bands


def band_to_frequency_mode(band: Band, *, legacy_high_name: bool = False) -> FrequencyMode:
    """Convert a ``Band`` into a DSP ``FrequencyMode``."""
    if band.name == "audible":
        return FrequencyMode(
            name="audible",
            label="Audible Modem (1.8 / 2.6 kHz)",
            f0=band.f0,
            f1=band.f1,
        )
    if band.name == "mid":
        return FrequencyMode(
            name="mid",
            label="Mid-Freq Band (7.2 / 8.1 kHz)",
            f0=band.f0,
            f1=band.f1,
        )
    if band.name == "ultrasonic":
        if legacy_high_name:
            return FrequencyMode(
                name="high",
                label="High-Freq Stage (16.2 / 17.2 kHz)",
                f0=band.f0,
                f1=band.f1,
            )
        return FrequencyMode(
            name="ultrasonic",
            label="Ultrasonic Stage (16.2 / 17.2 kHz)",
            f0=band.f0,
            f1=band.f1,
        )
    return FrequencyMode(
        name=band.name or "custom",
        label=band.description or f"Custom ({band.f0:.0f} / {band.f1:.0f} Hz)",
        f0=float(band.f0),
        f1=float(band.f1),
    )


def band_from_frequency_mode(mode: FrequencyMode) -> Band:
    """Return the canonical ``Band`` corresponding to an existing ``FrequencyMode``."""
    canon = band_name_for_tones(mode.f0, mode.f1)
    if canon in BAND_PRESETS:
        return BAND_PRESETS[canon]
    return Band(
        name="custom",
        f0=float(mode.f0),
        f1=float(mode.f1),
        description=mode.label or f"Custom ({mode.f0:.0f} / {mode.f1:.0f} Hz)",
        audible=max(float(mode.f0), float(mode.f1)) < AUDIBLE_MAX_HZ,
    )


def build_mode_presets() -> dict[str, FrequencyMode]:
    """Build backward-compatible ``MODE_PRESETS`` from ``BAND_PRESETS``."""
    return {
        "audible": band_to_frequency_mode(BAND_PRESETS["audible"]),
        "mid": band_to_frequency_mode(BAND_PRESETS["mid"]),
        "high": band_to_frequency_mode(BAND_PRESETS["ultrasonic"], legacy_high_name=True),
    }


def spectrum_visual_bounds(f0: float, f1: float, sample_rate: int) -> tuple[float, float]:
    """Return ``(vis_low, vis_high)`` Hz span matching ``BandDemodulator`` spectrum bins."""
    lo = min(float(f0), float(f1))
    hi = max(float(f0), float(f1))
    span = max(100.0, hi - lo)
    vis_low = max(100.0, lo - 0.5 * span)
    vis_high = min(float(sample_rate) * 0.49, hi + 0.5 * span)
    if vis_high <= vis_low:
        vis_high = vis_low + 100.0
    return vis_low, vis_high


__all__ = [
    "AUDIBLE_MAX_HZ",
    "BAND_ALIASES",
    "BAND_PRESETS",
    "DEFAULT_BIT_MS",
    "DEFAULT_SAMPLE_RATE",
    "MAX_BIT_MS",
    "MAX_SAMPLE_RATE",
    "MAX_TONE_HZ",
    "MIN_BIT_MS",
    "MIN_SAMPLE_RATE",
    "MIN_TONE_HZ",
    "NYQUIST_SAFETY_RATIO",
    "RX_AUTO_ORDER",
    "ULTRASONIC_MIN_SAMPLE_RATE",
    "WARN_ROLLOFF_HZ",
    "Band",
    "FrequencyMode",
    "band_from_frequency_mode",
    "band_name_for_tones",
    "band_to_frequency_mode",
    "build_mode_presets",
    "canonical_band_name",
    "collect_band_warnings",
    "emit_band_warnings",
    "min_tone_separation_hz",
    "resolve_band",
    "resolve_rx_bands",
    "spectrum_visual_bounds",
    "validate_bit_ms",
    "validate_band_frequencies",
    "validate_sample_rate",
]
