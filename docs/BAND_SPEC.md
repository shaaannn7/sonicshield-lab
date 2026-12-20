# SonicShield Lab — Frequency Band Selection Specification (`v0.3.0`)

Status: Authoritative Contract (`v0.3.0`)  
Module: `sonicshield_lab.core.bands` (re-exported via `sonicshield_lab.core` and `sonicshield_lab`)

---

## 1. Design Principles & Non-Negotiable Invariants

1. **Zero On-Air Wire Changes:** Frequency band selection changes only the FSK carrier tones `(f0, f1)` used to modulate/demodulate audio. Frame formats `v1`, `v2`, `v2-MF`, and `v3` remain byte-for-byte identical.
2. **No In-Band Band Signaling:** The selected band is never signaled inside a frame header. The receiver either selects the matching band (`--band ...` or `--f0/--f1`) or uses `--band auto` to listen across all valid presets simultaneously.
3. **Backward Compatibility:** With no band flags, `tx` defaults to `audible` (`1800 / 2600 Hz`) and produces byte-identical PCM samples to `v0.2.0`. Legacy `--mode audible` and `--mode high` flags, config keys, and API values remain supported alongside `--band`.
4. **No Silent Ultrasonic TX:** Every `tx` transmission prints a visible stdout banner line (for example `TRANSMITTING band=ultrasonic f0=16200 f1=17200 (near-inaudible)`) and the local web UI displays a persistent active banner whenever transmission occurs.

---

## 2. Core Data Model (`sonicshield_lab.core.bands`)

```python
@dataclass(frozen=True)
class Band:
    name: str          # canonical: "audible" | "mid" | "ultrasonic" | "custom"
    f0: float          # mark/bit-0 carrier frequency (Hz)
    f1: float          # space/bit-1 carrier frequency (Hz)
    description: str   # human-readable label
    audible: bool      # True if max(f0, f1) < 14000.0 Hz, else False
```

### Canonical Presets & Aliases

| Canonical `name` | Aliases | `f0` (Hz) | `f1` (Hz) | Shift | `audible` | Notes |
|---|---|---|---|---|---|---|
| `audible` | `normal` | `1800.0` | `2600.0` | `800 Hz` | `True` | Default TX band; exact `0.2.0` `audible` preset. |
| `mid` | — | `7200.0` | `8100.0` | `900 Hz` | `True` | Centered in `AcousticMonitor`'s `[4500, 14000]` Hz mid range; avoids speech first formants (`< 4 kHz`) and laptop `> 15 kHz` speaker/mic rolloff; usable even at `>= 22.05 kHz`. |
| `ultrasonic` | `high` | `16200.0` | `17200.0` | `1000 Hz` | `False` | Near-inaudible stage band; exact `0.2.0` `high` preset. |

---

## 3. Validation Rules & Tone Separation Bound

### Physical Derivation of Minimum Tone Separation (`min_tone_separation_hz`)

In `sonicshield_lab.core.modem.compute_timing(sample_rate, bit_ms)`:
- `win_samples = max(step_samples * 4, int(round(bit_samples * 0.6)))`
- Hann-windowed FFT bin spacing is `bin_hz = sample_rate / win_samples ≈ 1666.7 / bit_ms` Hz.
- The Hann window main lobe spans `4 * bin_hz ≈ 6667 / bit_ms` Hz, and `BandDemodulator` applies a per-tone target envelope `tol_hz = max(48.0, 1.45 * bin_hz)` plus a noise-exclusion margin `excl_hz = max(110.0, 1.8 * tol_hz)`.

To prevent main-lobe leakage and noise-mask overlap between `f0` and `f1`:

```python
min_tone_separation_hz(bit_ms: int = 50) -> float:
    return max(160.0, float(math.ceil(9000.0 / float(bit_ms))))
```

| Profile / `bit_ms` | FFT `bin_hz` | Hann main lobe (`4 * bin_hz`) | Required separation |
|---|---|---|---|
| `20 ms` | `~83.3 Hz` | `~333 Hz` | `>= 450 Hz` |
| `fast` (`30 ms`) | `~55.6 Hz` | `~222 Hz` | `>= 300 Hz` |
| `standard` (`50 ms`) | `~33.3 Hz` | `~133 Hz` | `>= 180 Hz` |
| `robust` (`100 ms`) | `~16.7 Hz` | `~67 Hz` | `>= 160 Hz` |

### `resolve_band(name=None, f0=None, f1=None, sample_rate=48000, bit_ms=50)` Rules

Raises a clear `ValueError` when any check fails:
1. **Mutual Exclusion:** Both preset `name` AND custom `f0`/`f1` supplied together in the same call or configuration layer -> `ValueError`.
2. **Paired Custom Tones:** Only one of `f0` or `f1` provided -> `ValueError`.
3. **Sample Rate & Bit Duration:** `sample_rate` must be finite in `[8000, 192000]` Hz; `bit_ms` in `[20, 500]` ms.
4. **Finite Positive Tones:** `f0` and `f1` must be finite floats (`math.isfinite`) and strictly `> 0`, with `f0 != f1`.
5. **Operating Range:** Both `f0` and `f1` must satisfy `500.0 <= hz <= 22500.0`.
6. **Nyquist Safety Margin:** Both `f0` and `f1` must satisfy `hz < 0.45 * sample_rate`. (At `44100 Hz`, `0.45 * sr = 19845 Hz`; at `48000 Hz`, `0.45 * sr = 21600 Hz`.)
7. **Profile-Aware Separation:** `abs(f1 - f0) >= min_tone_separation_hz(bit_ms)`.
8. **TX Auto Rejection:** `resolve_band(..., allow_auto=False)` rejects `name="auto"`.

### Non-Fatal Warnings

`resolve_band` / `resolve_rx_bands` emit a non-fatal warning (`warnings.warn(..., UserWarning)` + module logger warning):
1. When `max(f0, f1) > 18000.0` Hz: laptop/tablet microphones and built-in speakers commonly attenuate sharply above ~18 kHz.
2. When `not band.audible` (`max(f0, f1) >= 14000.0`) and `sample_rate < 44100`: sub-44.1 kHz sample rates restrict ultrasonic headroom.

### Receiver `auto` Mode (`resolve_rx_bands`)

For `rx`, `check`, and `monitor` (`band="auto"`):
- Evaluates valid presets (`ultrasonic`, `mid`, `audible`) whose frequencies fit `< 0.45 * sample_rate` in parallel via `StreamDemodulator`.
- Reports the locked/decoded canonical band (`band=audible|mid|ultrasonic|custom`) and exact `(f0, f1)` tones alongside legacy `mode=...` compatibility fields.

---

## 4. Configuration & Precedence

Precedence order (lowest to highest):
1. Built-in default (`audible` for TX; `auto` for RX/check)
2. TOML `[modem]` keys: `band = "audible|normal|mid|ultrasonic|high|auto|custom"`, optional `f0`, `f1`
3. Environment variables: `SONICSHIELD_BAND`, `SONICSHIELD_F0`, `SONICSHIELD_F1`
4. CLI flags: `--band`, legacy `--mode`, `--f0`, `--f1`

Within any single layer, specifying both a band name and custom `f0`/`f1` raises a validation error. A higher layer overriding a lower layer cleanly replaces the lower layer's band/tone selection.
