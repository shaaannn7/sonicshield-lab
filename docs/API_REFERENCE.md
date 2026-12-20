# SonicShield Lab Python API Reference

SonicShield Lab exposes clean, typed Python interfaces under `sonicshield_lab`. Core DSP and CLI functionality require only the Python standard library (>= 3.10) and `numpy`.

---

## 1. Band Registry & Core Modem (`sonicshield_lab.core.bands`, `sonicshield_lab.core.modem`)

- **`Band`** *(frozen dataclass)*: `name`, `f0`, `f1`, `description`, `audible` — converted via `.to_frequency_mode()`.
- **`BAND_PRESETS: dict[str, Band]`**:
  - `"audible"` (alias `"normal"`): `1800.0 / 2600.0 Hz`
  - `"mid"`: `7200.0 / 8100.0 Hz`
  - `"ultrasonic"` (alias `"high"`): `16200.0 / 17200.0 Hz`
- **`resolve_band(name=None, f0=None, f1=None, *, sample_rate=48000, bit_ms=50, emit_warnings=True) -> Band`** & **`resolve_rx_bands(...) -> list[Band]`** — Validates `[500, 22500]` Hz, `< 0.45 * sample_rate`, separation `>= max(160, ceil(9000/bit_ms))` Hz, rejects mixing preset name + custom `f0`/`f1`, and warns on `> 18 kHz` rolloff or `< 44.1 kHz` ultrasonic rates.
- **`MODE_PRESETS: dict[str, FrequencyMode]`** — Derived from the band registry (`audible`, `mid`, `high`).
- **`PROFILE_PRESETS: dict[str, SignalProfile]`** — Reliability presets:
  - `"fast"`: `bit_ms=30`, `fec=False` (`33.3 bps`, v1)
  - `"standard"`: `bit_ms=50`, `fec=True` (`20.0 bps`, v2 FEC)
  - `"robust"`: `bit_ms=100`, `fec=True` (`10.0 bps`, v2 FEC)
- **`encode_message_frames(payload: bytes, *, fec: bool = False, key: bytes | None = None, start_counter: int = 1, msg_id: int | None = None) -> list[EncodedFrameSpec]`**  
  Encodes `payload` into one single frame (`v1`, `v2`, `v3`) or multiple reassembled chunks (`v2-MF`, `v3-MF`). Returns `EncodedFrameSpec` items containing `.bits` and `.frame_version`.
- **`synthesize_fsk_samples(payload: bytes, mode: FrequencyMode, *, sample_rate: int = 48000, bit_ms: int = 50, warmup_ms: int = 400, tail_ms: int = 120, volume: float = 0.85, fec: bool = False, frame_bits: list[int] | None = None) -> np.ndarray`**  
  Generates click-free continuous-phase mono `float64` samples in `[-1.0, 1.0]`.
- **`synthesize_calibration_samples(mode: FrequencyMode, *, sample_rate: int = 48000, tone_ms: int = 1500, volume: float = 0.80) -> np.ndarray`**  
  Synthesizes `f0` then `f1` calibration tones for venue soundchecks.
- **`estimate_airtime_sec(payload_len: int, *, sample_rate: int = 48000, bit_ms: int = 50, warmup_ms: int = 400, tail_ms: int = 120, fec: bool = False, frame_bits_len: int | None = None) -> float`**
- **`write_wav(path: Path, samples: np.ndarray, sample_rate: int = 48000) -> None`**
- **`read_wav(path: Path) -> tuple[int, np.ndarray]`**  
  Validates bounds (`1..8` channels, `16-bit` PCM, `8000..192000 Hz`, `<= 600s` max length) and returns `(sample_rate, mono_float64_samples)`.
- **`StreamDemodulator(modes: list[FrequencyMode], *, sample_rate: int = 48000, bit_ms: int = 50, snr_threshold: float = 2.2, spectrum_bars: int = 16, exclusive_lock: bool = True, auth_key: bytes | None = None, replay_guard: ReplayGuard | None = None, assemble_multiframe: bool = True)`**
  - `.feed(samples: np.ndarray) -> list[ReceiverEvent]`
  - `.flush() -> list[ReceiverEvent]`
  - `.demodulators[i].latest_metrics -> BandMetrics` (`e0`, `e1`, `noise_floor`, `snr`, `snr0`, `snr1`, `score`, `spectrum_bins`)
- **Codec primitives:** `crc8(data)`, `crc16_ccitt(data)`, `rs_encode(data, nsym)`, `rs_decode(codeword, nsym)`, `frame_layout(payload_len, fec=False)`.

---

## 2. Defensive Detector (`sonicshield_lab.core.detector`)

- **`DEFAULT_SCAN_BANDS`** — `audible` (`800–4500 Hz`), `mid` (`4500–14000 Hz`), `ultrasonic` (`14000–22500 Hz`).
- **`AcousticMonitor(*, sample_rate: int = 48000, scan_bands: tuple[BandScanSpec, ...] = DEFAULT_SCAN_BANDS, confidence_threshold: float = 0.62, cooldown_sec: float = 2.0, decode_protocol: bool = True, decode_bit_ms: int = 50, decode_modes: list[FrequencyMode] | None = None, auth_key: bytes | None = None)`**
  - `.feed(samples: np.ndarray) -> list[MonitorAlert]`
  - `.flush() -> list[MonitorAlert]`
  - `.detectors[i].latest_status -> BandScanStatus` (`band`, `peak_hz`, `prominence`, `snr_db`, `active_pair`, `last_confidence`)
- **`MonitorAlert.to_dict() -> dict[str, Any]`** — Returns JSON-ready dictionary containing `timestamp`, `band`, `f0_hz`, `f1_hz`, `est_bit_ms`, `est_baud`, `confidence`, `snr_db`, `switches`, `source`, `decoded_protocol`, `decoded_text`, `auth_status`.

---

## 3. Link Quality & Audio Backends

- **`sonicshield_lab.core.link`**: `pcm_levels(pcm)`, `BandCheck`, `classify_link(best0, best1, tilt_db)`.
- **`sonicshield_lab.audio.backends`**:
  - `resolve_playback_backend(backend="auto", device=None) -> PlaybackBackend`
  - `resolve_capture_backend(backend="auto", sample_rate=48000, source=None) -> CaptureBackend`
  - `list_audio_devices() -> list[DeviceInfo]`
  - Exceptions: `AudioBackendError`, `AudioBackendUnavailable`.

---

## 4. Configuration & Local Web Engine

- **`sonicshield_lab.config`**: `SonicShieldConfig`, `load_config(config_path=None, *, apply_env=True)`, `save_config(cfg, config_path=None)`, `default_config_path()`.
- **`sonicshield_lab.web.service.DashboardEngine`** (`stdlib + numpy` only, thread-safe):
  - `process_pcm(samples)`, `transmit_text(...)`, `run_link_check(...)`, `run_demo_preset(sample)`, `process_wav_bytes(raw_bytes)`.
- **`sonicshield_lab.web.app.create_app(engine=None)`** (requires `pip install "sonicshield-lab[web]"`).
