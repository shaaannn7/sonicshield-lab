# Competitive & Alternative Landscape Scan

*All external entries below summarize publicly documented functionality verified via public search results.*

---

## 1. Data-Over-Sound SDKs & Libraries

| Alternative | Type & License | Core Capabilities | Key Contrast vs. SonicShield Lab | Public Reference |
|---|---|---|---|---|
| **ggwave** (`ggerganov/ggwave`) | Open Source (`MIT`) | Compact C/C++ FSK data-over-sound library with Python/WASM/Arduino bindings (`8–16 bytes/sec`) for IoT/device pairing + browser demo ([Waver](https://waver.ggerganov.com)) | Focuses purely on data transfer SDKs; lacks projector teaching HUD, defensive unknown-FSK anomaly detection, classroom quiz kit, or v3 replay counter teaching | https://github.com/ggerganov/ggwave · https://waver.ggerganov.com |
| **LISNR (Radius SDK)** | Proprietary Commercial B2B | Ultrasonic proximity SDK across iOS/Android/Linux/Windows with AES-256 & ToneLock for payments, mobility, and ticketing access | Closed enterprise proximity SDK requiring vendor accounts; not designed for open classroom air-gap education or generic FSK threat hunting | https://www.lisnr.com |
| **Quietnet** | Open Source (`MIT`) | Minimal browser/script acoustic text transfer proof-of-concept | Minimal toy demo without FEC error repair, anti-replay HMAC framing, defensive detector, or multi-platform CLI tools | *(Classic JS Web Audio demo)* |
| **Chirp.io** | Proprietary Commercial (acquired by Sonos in 2020) | Cross-platform "audio QR code" data-over-sound SDK formerly offering a free tier | Public developer portal/free tier has largely wound down post-acquisition | *(Discontinued public developer tier)* |

---

## 2. Security Awareness & Cyber Training Platforms

| Platform | Primary Focus | Pricing / Deployment Model *(Public)* | Complementary Position vs. SonicShield Lab | Public Website |
|---|---|---|---|---|
| **KnowBe4** | Enterprise phishing simulation + 200–1,000+ video/compliance SAT library (`SAT Foundation`, `SAT Advanced`) | Annual per-user SaaS (~`$1.63–$3.75+/user/mo` reported public tiers) | Cloud-delivered video & phishing drills; does **not** include live local hardware acoustic physics labs or defensive RF/audio tone detectors | https://www.knowbe4.com |
| **TryHackMe** | Browser-based interactive cybersecurity labs (`AttackBox`) & career skill paths | Free tier, Individual ~`$10–$14/mo`, Custom Business SaaS | Focuses on cloud VM hacking/SOC skills; relies on internet connectivity whereas SonicShield runs 100% air-gapped on stage | https://tryhackme.com |
| **NINJIO** | Behavioral storytelling micro-learning episodes + phishing (`Engage`, `Prodigy+`) | Custom annual per-user SaaS (~`$15–$35/user/yr` reported) | Focuses on short compliance video retention rather than hands-on physical-layer side-channel demos | https://www.ninjio.com |

---

## Strategic Takeaway
- **Zero Direct Overlap in Open Cyber-Safety Education + Defense:** Data-over-sound SDKs (`ggwave`, `LISNR`) optimize SDK embedding for app transfer—never anomaly detection or student pedagogy. Security-awareness platforms (`KnowBe4`, `TryHackMe`, `NINJIO`) run cloud SaaS simulations—leaving live physical-layer **air-gap proof + defense workshops** unserved.
- **Commercial Assumption:** SonicShield Lab can partner alongside awareness platforms as an offline workshop add-on, rather than competing head-on with full LMS video libraries.
