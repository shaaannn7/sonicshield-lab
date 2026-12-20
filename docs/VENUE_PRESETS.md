# Venue Presets & Simulated Benchmark Guide

SonicShield Lab includes three adaptive profiles combining symbol duration (`--bit-ms`) and forward error correction (`v2` Reed-Solomon over `GF(256)` + `CRC-16-CCITT`).

## Recommended Stage Presets

| Venue Environment | Recommended Flags | Expected Behavior | Operational Tip |
|---|---|---|---|
| **Quiet Classroom / Desk (`< 2 m`)** | `--profile standard` *(50 ms, `v2` FEC)* | Strong balance of 20 bps pacing and dropout resilience | Use `--mode high` (`16.2/17.2 kHz`) for "invisible" student reaction; keep `--mode audible` ready |
| **Fast Desktop Lab Loopback** | `--profile fast` *(30 ms, `v1` CRC-8)* | Faster ~33.3 bps text demo on low-echo clean mics | Note lower tolerance to dropouts and 1 collision observed at `-15 dB` noise in simulations |
| **Echoey Gym / Auditorium / Crowd** | `--profile robust --mode audible` *(100 ms, `v2` FEC)* | Slowest 10 bps rate mitigates `RT60` room smear & crowd chatter | Always run `airgap check` + TX `--calibrate` on stage 15 minutes before students arrive |

---

## Verified Hard-Channel Benchmark Results (Simulation)

Measured via seeded Monte Carlo stress benchmark (`airgap sweep --seed 2026 --trials 10 --hard`, payload `b"SANTA_KEY_2026"`, 17 harsh scenarios per band including `-18 dB` white noise, `RT60 = 0.4s..1.2s` room reverb, `-12 dB` chatter, `3/s` impulsive claps, `+/-12 dB` AGC pumping, and `60/150 ms` total dropouts):

| Profile | Bit Period & Integrity | 40-Byte Frame Airtime (`48 kHz`) | High Band Overall (`16.2/17.2 kHz`) | Audible Band Overall (`1.8/2.6 kHz`) | False Accepts (`false_ok`) | CI Gate Floor (`high` / `audible`) |
|---|---|---:|---:|---:|---:|---:|
| `fast` | `30 ms` / `v1` (`CRC-8`) | `11.32 s` | `54.7%` (`93/170`) | `41.8%` (`71/170`) | `1` *(at `-15 dB` noise)* | `50.0%` / `38.0%` |
| `standard` | `50 ms` / `v2` (`RS + CRC-16`) | `24.12 s` | `77.6%` (`132/170`) | `74.7%` (`127/170`) | `0` | `72.0%` / `70.0%` |
| `robust` | `100 ms` / `v2` (`RS + CRC-16`) | `47.72 s` | `88.8%` (`151/170`) | `88.8%` (`151/170`) | `0` | `84.0%` / `84.0%` |

**Highlighted Stress Comparisons (Simulated):**
- **150 ms Mid-Frame Complete Dropout + SNR 15:** `fast` drops to `10%` (high) / `0%` (audible); `standard` and `robust` achieve **`100%` recovery** in both bands (`fec_corrected > 0`).
- **Hall Reverb (`RT60 = 0.8s +6 dB`):** `fast` drops to **`0%`**, `standard` reaches `10% / 30%`, while `robust` (`100 ms` bit integration) recovers to **`60% / 90%`**.

> **Important Honesty Note:** Simulations model idealized Gaussian noise, exponential RIR reverb, chatter, claps, AGC gain modulation, and dropouts. Real laptop speakers and microphones exhibit individual frequency rolloffs and OS noise-cancellation behavior that only physical room rehearsal (`airgap check`) can verify.
