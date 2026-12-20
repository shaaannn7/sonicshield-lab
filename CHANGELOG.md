# Changelog

All notable changes to **SonicShield Lab** (`sonicshield-lab`) are documented here.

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
