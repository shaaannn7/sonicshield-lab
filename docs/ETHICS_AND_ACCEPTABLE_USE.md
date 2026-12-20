# Ethics & Acceptable-Use Statement

SonicShield Lab exists strictly for **safety education, engineering instruction, and authorized defensive red/blue exercises**:
> *"A safe, hands-on lab that shows how sound can carry data across an air gap, and how to detect and defend against it."*

## Acceptable Uses
- Live classroom & auditorium cyber-safety demonstrations (with audience & host consent).
- University DSP / cybersecurity coursework studying FSK modulation, Reed-Solomon ECC, and side-channel containment.
- Authorized defensive red/blue exercises testing facility acoustic isolation controls (`SCIFs`, conference rooms) and validating out-of-band acoustic alerting (`airgap monitor`).

## Prohibited Behavior & Non-Goals
SonicShield Lab **will never accept** features that:
- Conceal or mask execution from the local operator (**inaudible/ultrasonic transmission is allowed ONLY as an explicit, visible, user-triggered demo** — never stealth, persistence, background TX, or silent autorun). Every transmission on `tx` / `web` prints and displays an active TX indicator with the active band and tone frequencies (`TRANSMITTING band=... f0=... f1=...` or on-screen `TX ACTIVE` banner).
- Establish stealth persistence, autorun hooks, firmware implants, or bypass OS permission/microphone privacy indicators.
- Target or operate against unconsenting infrastructure or isolated facilities without explicit written authorization.

When presenting live demonstrations to students or organizations, always conclude with **physical and operational defenses** (acoustic isolation, disabling unused onboard audio hardware, media control policies, and out-of-band monitoring).
