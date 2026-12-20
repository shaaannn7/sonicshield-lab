# Changelog

All notable changes to **SonicShield Lab** (`sonicshield-lab`) are documented here.

## [0.3.0] - 2026-12-20
### Added
- **Single Frequency Band Registry (`core/bands.py`, `docs/BAND_SPEC.md`):**
  - Frozen `Band(name, f0, f1, description, audible)` dataclass and `BAND_PRESETS`: `audible` (`1800/2600 Hz`, alias `normal`), `mid` (`7200/8100 Hz`), `ultrasonic` (`16200/17200 Hz`, alias `high`), plus arbitrary validated custom `f0`/`f1` pairs and `auto` parallel multi-band RX mode.
  - Strict validation via `resolve_band(...)`: finite positive tones, `f0 != f1`, `500..22500 Hz`, `< 0.45 * sample_rate` Nyquist safety margin, bit-duration-aware separation floor `max(160, ceil(9000 / bit_ms)) Hz`, mutual-exclusion against combining preset names with custom frequencies, and non-fatal rolloff (`> 18 kHz`) / low-sample-rate ultrasonic warnings.
  - Zero wire-format changes (`v1`/`v2`/`v2-MF`/`v3` stay byte-identical with zero in-band band signaling; default `tx` remains byte-identical to `0.2.0`).
- **Config & Environment Support (`config.py`):** Added TOML keys `modem.band`, `modem.f0`, `modem.f1` plus `SONICSHIELD_BAND`, `SONICSHIELD_F0`, `SONICSHIELD_F1` with precedence `CLI > env > config > default` and `0o600` file permissions preserved.
- **CLI & Wrappers (`cli/`, `tools/`, `airgap_tx.py`, `airgap_rx.py`, ...):**
  - Unified `--band {audible,normal,mid,ultrasonic,high,auto}` and `--f0 HZ --f1 HZ` across `tx`, `rx`, `check`, `monitor`, `preflight`, `pregen`, `sweep`, `web`, and `doctor` (`auto` disallowed for `tx`/`pregen`).
  - Mandatory visible TX announcement (`TRANSMITTING band=<name> f0=<hz> f1=<hz> (...)`) on every transmission.
  - Band-aware `preflight` (loopback decode + per-tone speaker-to-mic check) and `sweep --band ...`.
- **TUI (`tui/ui_kit.py`, `cli/rx.py`, `cli/monitor.py`, `cli/tx.py`):** Active band and tone pair displayed in header, live `b` hotkey to cycle RX/monitor bands, spectrum tone markers, and `--no-color` safe rendering.
- **Web Dashboard (`web/`, `[web]` extra):** Band selector dropdown (`Audible` / `Mid` / `Ultrasonic` / `Auto` / `Custom`), inline custom `f0`/`f1` validation, strict Pydantic v2 HTTP `422` server validation, live spectrum/waterfall carrier markers, ultrasonic disclosure notice, and persistent on-screen `TX ACTIVE (band, Hz)` banner.
- **Security & Documentation:** Added Semgrep rule `security/semgrep/bypass-band-registry.yaml` preventing unvalidated `FrequencyMode` instantiation outside `core/bands.py`; updated `ETHICS_AND_ACCEPTABLE_USE.md`, `THREAT_MODEL.md`, `VENUE_PRESETS.md`, `TUTORIALS.md`, `LESSON_PLAN_45MIN.md`, `LIMITATIONS.md`, and README. *Note: real-hardware range per band is not yet measured; only seeded simulation and loopback results exist.*

## [0.2.0] - 2026-12-20
### Added
- **Installable `src/` Package (`sonicshield-lab`):** Unified `airgap` CLI (`tx`, `rx`, `monitor`, `check`, `preflight`, `pregen`, `sweep`, `web`, `doctor`), TOML configuration with env overrides, structured `--verbose` logging, cross-platform `sounddevice` backend (`[audio]` extra), and offline `.pyz` zipapp builder.
- **Protocol v2, v2-MF & Authenticated v3 (`PROTOCOL.md`):** Reed-Solomon `GF(256)` + `CRC-16-CCITT`, multi-frame message chunking & LRU reassembly, HMAC-SHA256 + uint32 replay protection (`AUTHENTIC` / `UNVERIFIED` / `REPLAY`), adaptive operational profiles (`fast`, `standard`, `robust`), and seeded benchmark regression gate (`benchmarks/thresholds.json`).
- **Defensive Monitor (`airgap monitor`):** Real-time wideband FSK anomaly scanning across `audible` (`800–4500 Hz`), `mid` (`4500–14000 Hz`), and `ultrasonic` (`14000–22500 Hz`) ranges with generic unknown-FSK alerting, optional decode enrichment, JSONL logging, loopback-safe webhooks, and synthetic evaluation report (`docs/DEFENSE_AND_HUNTING.md`).
- **Optional Local Web Dashboard (`airgap web`, `[web]` extra):** Loopback-bound FastAPI + WebSocket server with locally bundled React 18 UI (`0` external CDNs), live 0–22.5 kHz spectrum and scrolling waterfall canvas, explicit TX loopback trigger, calibration link check, WAV upload inspection, and verified headless Chromium E2E tests.
- **Security Hardening (Phase 5):** Bounded WAV frame parsing (`CWE-770`), `NaN`/`Inf` demodulator sanitization, `0o600` POSIX config permissions, CLI key exposure warnings, custom Semgrep rules + AST invariant suite, CycloneDX 1.5 SBOM (`sbom.cdx.json`), and STRIDE threat model.
- **Documentation, CI & Classroom Kit (Phase 6):** Cross-OS Python 3.10–3.13 GitHub Actions CI, argparse-synced CLI reference, tutorials, venue guide, troubleshooting decision tree, FAQ, 45-minute school lesson plan + quiz/worksheet + answer key + parent/teacher sheet, and redacted `airgap doctor` support bundle tool.

## [0.1.0] - Initial Stage Release
- Interactive & CLI acoustic FSK transmitter (`airgap_tx.py`), dual-band HUD receiver (`airgap_rx.py`), and continuous-phase `fsk_modem.py` (`v1` plain frames).
