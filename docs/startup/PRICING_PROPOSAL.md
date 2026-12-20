# Pricing-Model Proposal — SonicShield Lab

> **Transparency Note:** Packaging architecture (Apache-2.0 core + dual-license notice `LICENSE-COMMERCIAL.md`) and technical feature tiers are implemented/verified in the codebase; price points, conversion rates, and unit economics below are **commercial assumptions** requiring pilot market validation.

---

## Option 1: Open Core + Paid Classroom / Enterprise Kit *(Recommended Launch Model)*

- **Core Community Edition (`$0`, Apache-2.0):** Full open CLI (`airgap tx`, `rx`, `monitor`, `check`, `preflight`, `pregen`, `sweep`, `web`, `doctor`), protocol v1–v3, and bundled curriculum markdown. Drives grassroots educator and security community adoption.
- **Classroom Pro Kit (`$149` / school / year — *Assumption*):** Signed offline `.pyz`/installer USB images, slide decks, editable LMS SCORM/PDF student packets, pre-tested hardware compatibility list (HCL) profiles, and instructor quickstart videos.
- **Enterprise Red/Blue Awareness Pack (`$950` / team / year — *Assumption*):** Commercial redistribution license, customizable branding presets for internal awareness fairs, SIEM/SOAR webhook templates, and priority bug-fix SLAs.

---

## Option 2: Per-Seat Training License *(Best for Commercial Bootcamps & Awareness Vendors)*

- **Educator / Trainer License (`$19` / active student cohort seat or `$39` / pro trainee / year — *Assumption*):** Bundled into structured workshops, CTF competitions, or corporate tabletop cyber-safety days where each learner runs `airgap` lab assignments (`eval_monitor`, `sweep`, `monitor`) on local laptops.
- **Institutional Volume Discount (`$12/seat` at 250+ seats — *Assumption*):** Aligns revenue directly with cohort scale without requiring cloud seat telemetry (honors offline license keys / honor-system invoicing).

---

## Option 3: Support, Custom Integration & Calibration Subscription *(Enterprise Defense / Universities)*

- **Annual Support & Maintenance (`$2,400 – $6,000` / org / year — *Assumption*):** Dedicated engineering support, signed reproducible release tarballs + SBOM attestations (`sbom.cdx.json`), custom frequency-plan tuning for specialized lab hardware, and annual threat-hunting curriculum updates.

---

## Comparison & Pilot Recommendation

| Dimension | Option 1: Open Core + Kits | Option 2: Per-Seat Training | Option 3: Support Subscription |
|---|---|---|---|
| Friction to First Class | Lowest (`pip install sonicshield-lab`) | Medium (seat provisioning) | Higher (procurement cycle) |
| Offline Compatibility | Native | Native (offline keys) | Native + signed air-gap bundles |
| Early Cash Predictability | Fast (single-buyer school/team kits) | Tied to cohort schedules | Strong recurring ACV (`B2B`) |
| **Status** | Packaging & artifacts verified; revenue price tested via pilots | Packaging verified; seat demand **assumption** | SBOM/ci release pipeline verified; enterprise ACV **assumption** |
