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
airgap tx "HELLO_CLASS_2026" --mode audible --fec --save-wav /tmp/demo.wav --no-play
airgap rx --wav /tmp/demo.wav --realtime
```
Or inspect visually in a browser (`[web]` extra):
```bash
airgap web --wav /tmp/demo.wav
# Open http://127.0.0.1:8765 — watch the 0–22.5 kHz spectrum, waterfall, & live decoding!
```

---

## Core Capabilities

| Command | Purpose |
|---|---|
| `airgap tx` | Interactive console or one-shot FSK audio transmitter (`v1` plain, `v2` Reed-Solomon FEC, `v3` HMAC-SHA256 authenticated) |
| `airgap rx` | High-contrast obsidian/phosphor projector HUD receiving `audible` (`1.8/2.6 kHz`) + near-silent `high` (`16.2/17.2 kHz`) simultaneously |
| `airgap monitor` | Defensive out-of-band FSK detector (`800–22,500 Hz`), flagging both SonicShield and unknown rogue narrowband FSK carriers |
| `airgap check` | Interactive link calibration grader (`GOOD` / `MARGINAL` / `WEAK` + frequency tilt dB) |
| `airgap web` | Loopback-bound local Web Dashboard (`127.0.0.1`) with live canvas spectrum, waterfall, link check, and alert viewer |
| `airgap pregen` | Generate an offline stage WAV deck (`audible`, `high`, `FEC`, `calibration`) for rehearsal |
| `airgap sweep` | Deterministic hard-channel stress benchmark (`--seed 2026`, CI regression thresholds) |
| `airgap preflight` | Hardware, audio backend, device, config, and DSP loopback self-check |
| `airgap doctor` | Redacted diagnostics ZIP bundle for troubleshooting (never includes keys or raw audio by default) |

---

## Two-Laptop Stage Setup (Live Demo)

1. **Disable microphone noise suppression / AI voice enhancement** on Laptop B (`pavucontrol` / OS Sound Settings) if testing near-silent `16.2 / 17.2 kHz` tones.
2. **Run Venue Calibration (`airgap check`):**
   - Laptop B (Projector): `airgap check`
   - Laptop A (Speaker, 1–3 m facing mic): `airgap tx --calibrate --mode high` and `--mode audible`
3. **Go Live:**
   - Projector (`rx`): `airgap rx --profile standard`
   - Transmitter (`tx`): `airgap tx` *(or `--profile robust` in echoey gymnasiums)*

> **Defensive Takeaway:** Always finish the demonstration by discussing **why isolated systems remain vulnerable to acoustic physics**, and how organizations defend them using **SCIF shielding, acoustic dampening, disabling unnecessary onboard audio hardware, media control, and continuous acoustic anomaly monitoring (`airgap monitor`)**.

---

## Documentation Hub

- **Classroom Teachers & Students:** [45-Min Lesson Plan](docs/classroom/LESSON_PLAN_45MIN.md) · [Worksheet & Quiz](docs/classroom/WORKSHEET_AND_QUIZ.md) · [Answer Key](docs/classroom/ANSWER_KEY.md) · [Parent/Teacher Info Sheet](docs/classroom/PARENT_TEACHER_INFO_SHEET.md)
- **Step-by-Step Guides:** [Tutorials (Classroom, Red/Blue, University DSP)](docs/TUTORIALS.md) · [Venue Presets & Benchmarks](docs/VENUE_PRESETS.md) · [Troubleshooting Decision Tree](docs/TROUBLESHOOTING.md) · [FAQ](docs/FAQ.md)
- **Technical & Protocol Specs:** [PROTOCOL.md](PROTOCOL.md) · [CLI Reference](docs/CLI_REFERENCE.md) · [Python API Reference](docs/API_REFERENCE.md) · [CLI/API Contract](docs/CLI_API_CONTRACT.md) · [Honest Limitations](docs/LIMITATIONS.md)
- **Security & Governance:** [Defense & Threat Hunting Guide](docs/DEFENSE_AND_HUNTING.md) · [Threat Model (STRIDE)](docs/THREAT_MODEL.md) · [Security Review](docs/SECURITY_REVIEW.md) · [Reproducible Builds](docs/REPRODUCIBLE_BUILDS.md) · [Ethics & AUP](docs/ETHICS_AND_ACCEPTABLE_USE.md) · [SECURITY.md](SECURITY.md) · [CONTRIBUTING.md](CONTRIBUTING.md)
