# SonicShield Lab — CLI, Configuration, Audio & Python API Contract (v0.3.0)

Status: Authoritative Phase 1 + v0.3.0 Band Interface Contract  
Product Name: **SonicShield Lab** (`sonicshield-lab`)  
CLI Command: `airgap` (plus thin compatibility scripts `airgap_tx.py`, `airgap_rx.py`)  
Positioning: *A safe, hands-on lab that shows how sound can carry data across an air gap, and how to detect and defend against it.*

See [`BAND_SPEC.md`](BAND_SPEC.md) for the formal frequency-band registry, `min_tone_separation_hz` derivation, validation bounds, and warning rules.

---

## 1. Compatibility & Safety Invariants

1. **v1 On-Air Frame Forever Compatible:** Preamble `(0xAA, 0xAA)` + SFD `0xD5` + 1-byte `LEN` (`1..255`) + UTF-8 payload + `CRC-8(LEN || payload)` (`poly=0x07, init=0x00`) MUST remain byte-for-byte identical and decode cleanly forever.
2. **Core Dependencies:** `sonicshield_lab.core`, `sonicshield_lab.config`, `sonicshield_lab.tui`, and CLI tools require only **Python >= 3.10 standard library + NumPy**. `sounddevice` (PortAudio) is strictly optional via `pip install "sonicshield-lab[audio]"`.
3. **Offline First:** Zero runtime telemetry, zero outbound HTTP calls, zero CDN dependencies.
4. **Safe by Design:** All terminology and UI labels reflect educational lab & defensive inspection (`SonicShield Lab`). No stealth, persistence, background auto-run, or hidden-transmission mechanisms.
5. **Library Hygiene:** Zero `print()` debugging or raw `sys.stdout.write()` calls inside `sonicshield_lab.core`, `sonicshield_lab.audio`, or `sonicshield_lab.config`. Use `logging.getLogger("sonicshield_lab...")`.

---

## 2. Package Layout (`src/` layout)

```text
src/sonicshield_lab/
  __init__.py          # __version__ = "0.3.0", public re-exports
  config.py            # TOML configuration + env + CLI precedence
  logging_config.py    # Structured Python logging setup (--verbose)
  core/
    __init__.py
    bands.py           # Canonical Band dataclass, presets, validation & RX auto resolution
    modem.py           # FSK synthesizer, v1/v2/v2-MF/v3 framing, RS codec, FFT demodulator
    detector.py        # Protocol-agnostic narrowband FSK band-scanner & alert model
  audio/
    __init__.py
    backends.py        # Playback & capture backend abstractions + device listing
  tui/
    __init__.py
    ui_kit.py          # Projector-safe high-contrast theme, Unicode width helpers, box/meter widgets
  cli/
    __init__.py        # Unified `airgap` CLI router & subcommands
    tx.py              # Interactive & one-shot transmitter console + pure render functions
    rx.py              # Projector HUD receiver + link-check + pure render functions
    monitor.py         # Defensive FSK anomaly scanner, JSONL logger, local webhook & HUD
  tools/
    __init__.py
    preflight.py       # Hardware, OS audio tool, permissions & DSP self-test readiness check
    pregen.py          # Offline WAV deck generator + MANIFEST.json + DECK.txt
    sweep.py           # Deterministic seeded channel stress benchmark & CI threshold gate
    eval_monitor.py    # Synthetic positive/benign dataset evaluator & matplotlib plots
```

---

## 3. Public Python API Contract (`sonicshield_lab`)

### `sonicshield_lab.core.bands`
- Constants: `BAND_PRESETS: dict[str, Band]` (`audible`, `mid`, `ultrasonic`), `BAND_ALIASES: dict[str, str]` (`normal -> audible`, `high -> ultrasonic`), `MIN_TONE_HZ = 500.0`, `MAX_TONE_HZ = 22500.0`, `WARN_ROLLOFF_HZ = 18000.0`, `NYQUIST_SAFETY_RATIO = 0.45`, `AUDIBLE_MAX_HZ = 14000.0`.
- Data class: `Band(name: str, f0: float, f1: float, description: str, audible: bool)`
- Functions:
  - `min_tone_separation_hz(bit_ms: int = 50) -> float`
  - `resolve_band(name: str | None = None, f0: float | None = None, f1: float | None = None, sample_rate: int = 48000, bit_ms: int = 50, *, allow_auto: bool = False, emit_warnings: bool = True) -> Band`
  - `resolve_rx_bands(name: str | None = None, f0: float | None = None, f1: float | None = None, sample_rate: int = 48000, bit_ms: int = 50, *, emit_warnings: bool = True) -> list[Band]`
  - `band_to_frequency_mode(band: Band, *, legacy_high_name: bool = False) -> FrequencyMode`
  - `band_from_frequency_mode(mode: FrequencyMode) -> Band`

### `sonicshield_lab.core.modem`
- Constants: `DEFAULT_SAMPLE_RATE = 48000`, `DEFAULT_BIT_MS = 50`, `STEPS_PER_BIT = 10`, `SYNC_PREAMBLE = (0xAA, 0xAA)`, `SYNC_SFD = 0xD5`, `SYNC_SFD_FEC = 0x2A`, `FEC_HEADER_PARITY = 2`, `FEC_MAX_PAYLOAD = 202`, `MODE_PRESETS: dict[str, FrequencyMode]`.
- Data classes:
  - `FrequencyMode(name: str, label: str, f0: float, f1: float)`
  - `BandMetrics(mode: FrequencyMode, e0: float, e1: float, noise_floor: float, snr: float, score: float, spectrum_bins: list[float], snr0: float = 1.0, snr1: float = 1.0)`
  - `ReceiverEvent(kind: str, mode: FrequencyMode, char: str = "", byte_index: int = 0, expected_len: int = 0, payload_bytes: bytes = b"", crc_actual: int = 0, crc_expected: int = 0, bits_snapshot: str = "", snr: float = 0.0, raw_byte: int = 0, fec_corrected: int = 0, crc_bits: int = 8, frame_version: int = 1, note: str = "")`
- Functions & Classes:
  - `crc8(data: bytes, poly: int = 0x07, init: int = 0x00) -> int`
  - `crc16_ccitt(data: bytes, init: int = 0xFFFF) -> int`
  - `rs_encode(data: bytes, nsym: int) -> bytes`
  - `rs_decode(codeword: bytes, nsym: int) -> tuple[bytes, int]` (raises `ReedSolomonError`)
  - `fec_parity_len(payload_len: int) -> int`
  - `encode_frame(payload: bytes) -> list[int]`
  - `encode_frame_fec(payload: bytes) -> list[int]`
  - `frame_layout(payload_len: int, fec: bool = False) -> tuple[int, int, int]`
  - `synthesize_fsk_samples(payload: bytes, mode: FrequencyMode, *, sample_rate: int = 48000, bit_ms: int = 50, warmup_ms: int = 400, volume: float = 0.85, fec: bool = False) -> np.ndarray`
  - `synthesize_calibration_samples(mode: FrequencyMode, *, sample_rate: int = 48000, tone_ms: int = 1500, volume: float = 0.80) -> np.ndarray`
  - `write_wav(path: Path, samples: np.ndarray, sample_rate: int = 48000) -> None`
  - `read_wav(path: Path) -> tuple[int, np.ndarray]`
  - `BandDemodulator(...)`, `StreamDemodulator(...)`

### `sonicshield_lab.audio.backends`
- Data class: `DeviceInfo(backend: str, id: str, name: str, direction: str, is_monitor: bool = False, default_sample_rate: int | None = None, note: str = "")`
- Exceptions: `AudioBackendError(RuntimeError)`, `AudioBackendUnavailable(AudioBackendError)`
- Abstract Interfaces:
  - `PlaybackBackend`: `name: str`, `play_wav(path: Path, *, sample_rate: int, progress_cb=None) -> None`, `supports_progress: bool`
  - `CaptureBackend`: `name: str`, `open_stream(sample_rate: int, chunk_samples: int) -> AbstractContextManager[CaptureStream]`
  - `CaptureStream`: `chunks() -> Iterator[np.ndarray]`, `check_exit() -> None`
- Selection rules:
  - `auto` prefers native Linux CLI (`pw-play`/`paplay`/`aplay`, `parecord`/`pw-record`/`arecord`) when available; falls back to `sounddevice` when installed (primary path on Windows/macOS).
  - Requesting `sounddevice` without the `[audio]` extra raises `AudioBackendUnavailable` telling the user to run `pip install "sonicshield-lab[audio]"`.

---

## 4. TOML Configuration Contract (`sonicshield_lab.config`)

Config file location (lowest to highest priority: built-in defaults < config file < environment variables < CLI flags):
1. Platform default path:
   - Linux: `$XDG_CONFIG_HOME/sonicshield-lab/config.toml` or `~/.config/sonicshield-lab/config.toml`
   - macOS: `~/Library/Application Support/sonicshield-lab/config.toml`
   - Windows: `%APPDATA%\sonicshield-lab\config.toml`
2. Explicit path via `--config PATH` or `SONICSHIELD_CONFIG` env var.
3. Environment overrides:
   - `SONICSHIELD_BAND`, `SONICSHIELD_F0`, `SONICSHIELD_F1`, `SONICSHIELD_MODE`, `SONICSHIELD_SAMPLE_RATE`, `SONICSHIELD_BIT_MS`, `SONICSHIELD_VOLUME`, `SONICSHIELD_FEC`, `SONICSHIELD_SNR`, `SONICSHIELD_PLAYBACK_BACKEND`, `SONICSHIELD_CAPTURE_BACKEND`, `SONICSHIELD_CAPTURE_SOURCE`, `SONICSHIELD_NO_COLOR`.

Schema:
```toml
[modem]
band = "audible"      # tx: audible|normal|mid|ultrasonic|high|custom ; rx: +auto
# f0 = 7200.0         # optional custom pair (must omit preset band/mode or set band="custom")
# f1 = 8100.0
mode = "audible"      # legacy alias for backward compatibility
sample_rate = 48000   # 8000..192000
bit_ms = 50           # 20..500
fec = false

[tx]
volume = 0.85         # 0.01..1.0
delay = 0             # 0..3600
gap = 1.5             # 0.0..3600.0
playback_backend = "auto"

[rx]
snr = 2.2             # 1.0..20.0
capture_backend = "auto"
source = ""
check_seconds = 20

[ui]
no_color = false
```

---

## 5. Unified CLI & Compatibility Contract

### Primary CLI: `airgap`
```text
airgap [--version] [--verbose] [--config PATH] <command> [args...]
  tx        Interactive & one-shot FSK transmitter console
  rx        Projector-ready FSK receiver HUD / --plain decoder
  monitor   Defensive audible & ultrasonic FSK anomaly monitor + JSONL / local webhook alerts
  check     Link quality test against calibration tones (alias to rx --check)
  preflight Hardware, audio backend, device, and offline DSP self-test check
  pregen    Generate ready-to-play offline WAV classroom/stage deck
  sweep     Simulated room channel reliability benchmark (--seed, --check-thresholds)
  web       Local-only projector web dashboard (FastAPI + bundled React UI)
  doctor    Collect a redacted diagnostics support bundle (no keys or audio by default)
```

### Preserved Root Compatibility Scripts
- `python3 airgap_tx.py ...` -> invokes `sonicshield_lab.cli.tx.main` and re-exports `build_mode`, `parse_args`, `resolve_player`, `render_tx_banner`, `_describe_tx_phase`, `play_wav_with_progress`, `split_text_chunks`, `transmit_text`, `transmit_once`, `tx_stage_text`, `next_wav_path`.
- `python3 airgap_rx.py ...` -> invokes `sonicshield_lab.cli.rx.main` and re-exports `HudRenderer`, `ReceiverUiState`, `BandCheck`, `LiveCapture`, `apply_events`, `classify_link`, `format_check_report`, `pcm_levels`, `update_level`, `settle_verified_banner`, `record_metrics`, `parse_args`, `resolve_modes`, `resolve_recorder`, `render_status_banner_lines`, `render_mic_level_lines`, `render_band_lines`, `render_payload_lines`, `render_dissector_lines`, `render_audit_lines`, `render_history_lines`.
- `python3 fsk_modem.py`, `ui_kit.py`, `terminal_ui.py`, `sweep_channel.py`, `preflight.py`, `pregen.py` -> thin root compatibility wrappers.

---

## 6. Local Web Dashboard Contract (`sonicshield_lab.web`, Extra `[web]`)

- Optional extra: `pip install "sonicshield-lab[web]"` (`fastapi`, `uvicorn`). Core CLI and modem remain usable with `numpy` + stdlib only when `[web]` is not installed.
- Binding & offline invariants:
  - Defaults to loopback `127.0.0.1:8765` (`[web]` TOML section / `SONICSHIELD_WEB_HOST`, `SONICSHIELD_WEB_PORT`). Non-loopback bindings log an explicit security warning.
  - Zero runtime CDN links or outbound network requests: React UMD bundles (`react.production.min.js`, `react-dom.production.min.js`), styles, and application JS are packaged under `sonicshield_lab/web/static/` and served with `X-Content-Type-Options: nosniff` and strict CSP (`default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self' ws: wss:; img-src 'self' data:`).
  - No arbitrary server-side filesystem paths are accepted over HTTP/WebSocket: WAV replay accepts bounded uploads (`<= 10 MiB` PCM WAV) or built-in named simulation presets (`audible_demo`, `high_fec_demo`, `attack_sim`).
- REST endpoints:
  - `GET /` — bundled projector SPA HTML.
  - `GET /static/{asset_name}` — strict allowlisted static asset server (works inside both wheels and zipapps via `importlib.resources`).
  - `GET /api/health` — service status, version, `loopback_only`, capture state, and available backends/presets.
  - `GET /api/state` — full dashboard snapshot (profile/mode/bit_ms/fec/scan, audio levels, 80-bin 0–22 kHz spectrum, band metrics, latest link-check report, message history, monitor alerts).
  - `POST /api/profile` — updates active `profile` (`fast|standard|robust`), `band` (`audible|normal|mid|ultrasonic|high|auto|custom`), custom `f0`/`f1`, legacy `mode`, `bit_ms`, `fec`, and `scan` (`all|audible|mid|ultrasonic`); returns HTTP 422 on invalid tone parameters.
  - `POST /api/tx` — explicit user transmit trigger (`text`, `band` / legacy `mode`, optional custom `f0`/`f1`, optional `fec`, `loopback_only`); validates UTF-8 payload & frequencies (HTTP 422 on invalid band/f0/f1), announces active band & frequencies, and feeds loopback or plays via OS audio backend cleanly.
  - `POST /api/check` — runs deterministic channel link check (`band`: `audible|normal|mid|ultrasonic|high|auto|custom` + optional `f0`/`f1` or legacy `mode`: `audible|high|both`, `loopback`: bool) and records per-band `GOOD` / `MARGINAL` / `WEAK` / `NO SIGNAL` verdicts + tilt dB.
  - `POST /api/demo` — injects bounded built-in simulation samples (`audible_demo`, `high_fec_demo`, `attack_sim`) through the live DSP decoder + spectrum + monitor pipeline.
  - `POST /api/wav/upload` — uploads & processes a mono/stereo PCM WAV (`<= 10 MiB`) through both `StreamDemodulator` and `AcousticMonitor`.
  - `POST /api/capture` — starts/stops live microphone capture (`action`: `start|stop`, optional `source`, `backend`).
  - `GET /api/history` / `POST /api/history/clear` — returns or clears message & alert logs.
- WebSocket:
  - `WS /ws/live` — pushes initial `snapshot` followed by compact `telemetry` ticks (`spectrum_db`, `level_db`, `peak_db`, `status`, `active_mode`, `partial_text`, `bands`, incremental `messages` / `alerts`) and answers client `{"type": "ping"}` with `{"type": "pong"}`.
