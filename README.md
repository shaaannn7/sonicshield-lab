# SonicShield Lab (`sonicshield-lab`)

**A safe, hands-on lab that shows how sound can carry data across an air gap, and how to detect and defend against it.**

Designed for **school cyber-safety classes (ages 11–16)**, **security awareness / red-blue teams**, and **university DSP & security labs**. Works **100% offline**—zero telemetry, zero cloud calls, zero external CDNs.

---

## 60-Second Loopback Quickstart (No Speakers Needed)

### 1. Install (Linux / macOS / Windows)
```bash
# Core CLI + offline simulation + Linux PulseAudio/PipeWire/ALSA support (NumPy only):
pip install sonicshield-lab

# Optional cross-platform live PortAudio I/O (recommended on macOS/Windows):
pip install "sonicshield-lab[audio]"

# Optional local projector Web Dashboard (127.0.0.1 FastAPI + offline React UI):
pip install "sonicshield-lab[web]"
```
*(Or from source checkout: `pip install -e ".[audio,web,dev]"` or run standalone `python3 airgap_tx.py` / `airgap_rx.py` compatibility scripts.)*

### 2. Verify System & DSP Loopback
```bash
airgap preflight
```

### 3. Generate & Replay Your First Air-Gap Message Offline
```bash
airgap tx "HELLO_CLASS_2026" --band audible --fec --save-wav /tmp/demo.wav --no-play
airgap rx --wav /tmp/demo.wav --realtime

# Try mid-band (7.2 / 8.1 kHz), near-inaudible ultrasonic (16.2 / 17.2 kHz), or custom f0/f1:
airgap tx "MID_DEMO" --band mid --save-wav /tmp/mid.wav --no-play
airgap rx --band mid --wav /tmp/mid.wav
```
Or inspect visually in a browser (`[web]` extra):
```bash
airgap web --wav /tmp/demo.wav
# Open http://127.0.0.1:8765 — switch Audible / Mid / Ultrasonic / Auto / Custom bands live!
```

---

## Core Capabilities & Selectable Frequency Bands

| Command | Purpose |
|---|---|
| `airgap tx` | Explicit user-triggered FSK transmitter (`v1` plain, `v2` RS FEC, `v3` HMAC-SHA256) with `--band audible\|normal\|mid\|ultrasonic\|high` or `--f0 HZ --f1 HZ` and mandatory visible TX disclosure (`TRANSMITTING band=...`) |
| `airgap rx` | High-contrast obsidian/phosphor projector HUD receiving `--band auto` (default: `audible` + `mid` + `ultrasonic`), single preset, or custom `--f0/--f1`; press `b` live to cycle bands |
| `airgap monitor` | Defensive out-of-band FSK detector (`800–22,500 Hz`), flagging both SonicShield and unknown rogue narrowband FSK carriers; press `b` live to cycle scan band scope |
| `airgap check` | Interactive link calibration grader (`GOOD` / `MARGINAL` / `WEAK` + frequency tilt dB) for any preset or custom `--f0/--f1` |
| `airgap web` | Loopback-bound local Web Dashboard (`127.0.0.1`) with band selector (Audible / Mid / Ultrasonic / Auto / Custom), validated `f0`/`f1`, spectrum markers, ultrasonic notice, and persistent `TX ACTIVE` banner |
| `airgap pregen` | Generate an offline stage WAV deck (`audible`, `mid`, `ultrasonic`, `FEC`, `calibration`) for rehearsal |
| `airgap sweep` | Deterministic hard-channel stress benchmark (`--seed 2026`, `--band ...`, CI regression thresholds) |
| `airgap preflight` | Hardware, audio backend, device, config, band loopback self-test, and speaker-to-mic tone probe |
| `airgap doctor` | Redacted diagnostics ZIP bundle for troubleshooting (never includes keys or raw audio by default) |

> **Honest Hardware Scope:** Real-hardware physical room range per band (`audible` `1.8/2.6 kHz`, `mid` `7.2/8.1 kHz`, `ultrasonic` `16.2/17.2 kHz`, or custom `f0/f1`) is **not yet measured**; only seeded simulation and loopback results are verified in CI. Note that laptops often roll off strongly above `18 kHz` (`ultrasonic` / high custom pairs).

---

## Two-Laptop Stage Setup (Live Demo)

1. **Disable microphone noise suppression / AI voice enhancement** on Laptop B (`pavucontrol` / OS Sound Settings) if testing near-inaudible `16.2 / 17.2 kHz` ultrasonic tones.
2. **Run Venue Calibration (`airgap check`):**
   - Laptop B (Projector): `airgap check --band auto`
   - Laptop A (Speaker, 1–3 m facing mic): `airgap tx --calibrate --band ultrasonic` and `--band audible`
3. **Go Live:**
   - Projector (`rx`): `airgap rx --profile standard` *(press `b` to cycle bands if needed)*
   - Transmitter (`tx`): `airgap tx` *(default `audible`; or `--band mid` / `--band ultrasonic` / `--profile robust` in echoey rooms)*

> **Classroom Note (Audible vs. Mid vs. Ultrasonic):** Start demos on `--band audible` (`1.8 / 2.6 kHz`) so students hear `0` and `1` chirps directly, use `--band mid` (`7.2 / 8.1 kHz`) to bypass room speech clutter below 4 kHz, and only demonstrate `--band ultrasonic` (`16.2 / 17.2 kHz`) explicitly with the screen TX banner visible so students connect invisible audio to monitoring defenses. Always conclude with **SCIF shielding, acoustic dampening, disabling unnecessary onboard audio hardware, media control, and continuous acoustic anomaly monitoring (`airgap monitor`)**.

---

## Documentation Hub

- **Classroom Teachers & Students:** [45-Min Lesson Plan](docs/classroom/LESSON_PLAN_45MIN.md) · [Worksheet & Quiz](docs/classroom/WORKSHEET_AND_QUIZ.md) · [Answer Key](docs/classroom/ANSWER_KEY.md) · [Parent/Teacher Info Sheet](docs/classroom/PARENT_TEACHER_INFO_SHEET.md)
- **Step-by-Step Guides:** [Tutorials (Classroom, Red/Blue, University DSP)](docs/TUTORIALS.md) · [Venue Presets & Benchmarks](docs/VENUE_PRESETS.md) · [Troubleshooting Decision Tree](docs/TROUBLESHOOTING.md) · [FAQ](docs/FAQ.md)
- **Technical & Protocol Specs:** [PROTOCOL.md](PROTOCOL.md) · [Band Spec](docs/BAND_SPEC.md) · [CLI Reference](docs/CLI_REFERENCE.md) · [Python API Reference](docs/API_REFERENCE.md) · [CLI/API Contract](docs/CLI_API_CONTRACT.md) · [Honest Limitations](docs/LIMITATIONS.md)
- **Security & Governance:** [Defense & Threat Hunting Guide](docs/DEFENSE_AND_HUNTING.md) · [Threat Model (STRIDE)](docs/THREAT_MODEL.md) · [Security Review](docs/SECURITY_REVIEW.md) · [Reproducible Builds](docs/REPRODUCIBLE_BUILDS.md) · [Ethics & AUP](docs/ETHICS_AND_ACCEPTABLE_USE.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md)
