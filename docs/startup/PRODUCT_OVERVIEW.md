# SonicShield Lab — One-Page Product Overview

> **Mission:** *A safe, hands-on lab that shows how sound can carry data across an air gap, and how to detect and defend against it.*

## The Problem
- **Schools & Universities:** Cyber-safety talks and networking courses rely on static slides. Students struggle to visualize physical-layer bits (`0` and `1`), Forward Error Correction (Reed-Solomon), and why "Airplane Mode" alone does not eliminate physical side channels.
- **Security & Red/Blue Teams:** Teams run phishing drills routinely, yet rarely possess an accessible, safe, documented lab to demonstrate acoustic covert-channel awareness and validate room-level anomaly detection (`800 Hz – 22.5 kHz`) without deploying risky research malware.

## The Solution: SonicShield Lab (`v0.2.0`)
SonicShield Lab packages an **installable offline educational FSK modem**, a **projector-first dual-band decoder (`1.8/2.6 kHz` audible & `16.2/17.2 kHz` near-silent)**, an **out-of-band acoustic FSK anomaly detector (`airgap monitor`)**, a **local-only FastAPI + React Web Dashboard (`airgap web`)**, and a **ready-to-teach 45-minute classroom kit**.

| Customer Segment | Job To Be Done | Key Delivered Artifact |
|---|---|---|
| **Schools & Cyber-Awareness Trainers (Ages 11–16)** | Deliver an unforgettable, zero-risk offline assembly/class on bits, sound physics, and air-gap safety | `airgap rx`, `airgap web`, 45-min lesson plan, quiz, worksheet, parent info sheet |
| **Security Teams (Red / Blue Exercises)** | Teach cryptographic authentication (`v3` HMAC + replay counter), run tabletop room tests, log out-of-band tone alerts | `airgap monitor --log-jsonl`, `v3 --key-file`, generic FSK IDS detector |
| **University DSP & InfoSec Labs** | Inspect worked GF(256) Reed-Solomon byte vectors, Goertzel SNR telemetry, and Monte Carlo channel curves | `PROTOCOL.md`, `airgap sweep`, `eval_monitor.py`, typed Python SDK |

## Key Differentiators
1. **100% Offline & Safe by Design:** Zero telemetry, zero external runtime CDNs, explicit user-triggered TX, Apache-2.0 core with dual commercial kit option (`LICENSE-COMMERCIAL.md`).
2. **Detects Unknown Carries Too:** `airgap monitor` alerts on narrowband alternating FSK energy across `0.8–22.5 kHz` without requiring knowledge of SonicShield's framing.
3. **Zero-Hardware Onboarding:** Offline `.wav` loopback deck (`airgap pregen`), `airgap preflight`, and `airgap web` loopback demos let instructors prepare in under 5 minutes without a second laptop.

## Verified Evidence vs. Business Assumptions
- **Verified in Repository Suite:** Offline DSP loopback, `v1`/`v2`/`v2-MF`/`v3` framing & fuzz safety, simulated hard-channel sweep reliability (`77.6%` high / `74.7%` audible on `standard`; `88.8%` on `robust` at `--seed 2026`), `80.0%` (`20/25`) TPR / `6.2%` (`2/32`) FPR on 57 synthetic monitor clips, and loopback Chromium E2E dashboard workflow.
- **Commercial & Environmental Assumptions:** Hardware laptop mic/speaker range across arbitrary gyms, willingness to pay per school/enterprise tier, and customer deployment support load remain assumptions to validate during Phase 7 pilots.
