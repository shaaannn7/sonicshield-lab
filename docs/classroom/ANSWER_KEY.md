# Teacher Answer Key — Sound Across an Air Gap

## Part A: Activity Answers
1. `'A'` (`01000001`) -> **`L  H  L  L  L  L  L  H`** (`Low, High, Low, Low, Low, Low, Low, High`).
2. Sample student explanation: *Human high-frequency hearing drops with age (especially above 15–17 kHz), whereas standard 48 kHz laptop microphones still sample frequencies up to ~17–22 kHz.*

---

## Part B: Quiz Answer Key

1. **B** — A computer physically isolated from wired and wireless networks.
2. **C** — Frequency-Shift Keying (`f0` represents bit `0`, `f1` represents bit `1`).
3. **A** — Sound travels through air waves from speakers to microphones, independent of Wi-Fi, cellular, or Bluetooth chips.
4. **B** — A known alternating preamble (`0xAA 0xAA`) + Start Frame Delimiter (`0xD5` / `0x2A` / `0xB3` / `0x4C`) lets the receiver synchronize clock timing and ignore random room chatter.
5. **B** — Forward Error Correction (Reed-Solomon parity bytes) detects and mathematically repairs corrupted bytes inside the frame envelope without needing retransmission.
6. **B** — `v3` frames pair an HMAC-SHA256 authentication tag with a monotonically increasing counter; replaying an already-accepted counter raises `REPLAY`.
7. **A** — Voice noise suppression isolates speech frequencies and filters out narrowband sine waves and ultrasonic hiss.
8. **A, C, D** — Removing unneeded audio transducers, controlling personal recording hardware in restricted facilities, and deploying acoustic shielding/monitoring directly mitigate sound-based side channels.
