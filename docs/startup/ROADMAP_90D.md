# 90-Day Product & Go-To-Market Roadmap

> **Verified vs. Assumed:** Features labeled **Done / Verified Baseline** reflect tested `v0.2.0` deliverables in this repository. Milestones below reflect planned execution targets and commercial adoption hypotheses.

---

## Baseline Ready at Day 0 (`v0.2.0` Verified in Repo)
- Core offline DSP library + `v1`/`v2`/`v2-MF`/`v3` protocol spec & worked byte vectors (`PROTOCOL.md`).
- Unified CLI (`tx`, `rx`, `monitor`, `check`, `preflight`, `pregen`, `sweep`, `web`, `doctor`).
- Cross-platform backend abstraction (`CLI` + `sounddevice` `[audio]` + bundled offline FastAPI/React dashboard `[web]`).
- Security review, Semgrep rules, fuzz suite, CycloneDX SBOM, GitHub Actions CI, and 45-minute classroom kit.

---

## Days 1 – 30: Pilot Classrooms & Real-Hardware HCL Calibration
- **Hardware Compatibility Matrix *(Addresses unverified real hardware gap)*:** Run physical room measurements (`1 m`, `3 m`, `6 m`) across at least 10 common school Chromebooks, ThinkPads, MacBooks, and Windows laptops, publishing verified `GOOD`/`MARGINAL` band tables per OS audio pipeline.
- **Educator Pilot Cohort *(Assumption validation)*:** Run 5 live school cyber-safety workshops (Classes 6–10) using the 45-minute lesson kit, measuring setup time (`target < 5 min`), quiz scores, and audio-noise-cancellation friction points.
- **PyPI & Signed Release Publication:** Publish `sonicshield-lab` `v0.2.0` on PyPI with online `pip-audit` gate and SHA-256 checksums for offline USB `.pyz` bundles.

---

## Days 31 – 60: Blue-Team Operationalization & Packaging Polish
- **Hardware-Agnostic Native Installers:** Ship signed OS installers / standalone bundles (macOS `.pkg` / Windows `.msi` via CI pipelines) so zero-Python K–12 IT admins can deploy with one click.
- **SOC / Red-Blue Lab Packs:** Add SIEM/CEF syslog mapping presets and multi-node calibration worksheets (`v3` counter rotation drills) alongside an interactive "Build Your Own Tone Filter" student Python notebook.
- **Web Dashboard Polish:** Add downloadable PNG spectrogram exports from `airgap web` snapshots so students can attach captured waterfalls directly to lab reports.

---

## Days 61 – 90: Commercial Kits & Institutional Partnerships
- **Launch Commercial Packaging (Option 1 + Option 2):** Open paid **Classroom Pro Kit** (`$149/yr` hypothesis) and **Enterprise Red/Blue Awareness Pack** (`$950/yr` hypothesis) with invoicing for schools & corporate L&D teams.
- **Partner Outreach *(Assumption)*:** Approach cyber-safety non-profits, CSTA educator chapters, and SOC awareness coordinators for live conference stage kits and curriculum co-branding.
- **v1.0 Readiness Gate:** Lock API compatibility, promote CI matrix across real tagged `v1.0.0` release, and publish field benchmark addendum comparing simulated (`sweep`) vs. multi-room hardware measurements.
