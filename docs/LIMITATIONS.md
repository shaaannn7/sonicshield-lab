# Technical Limitations & Scope Notice

SonicShield Lab is designed for **controlled classroom teaching, engineering labs, and blue-team awareness exercises**. Before relying on it in any setting, review these honest physical and engineering boundaries:

1. **Physical Hardware & Acoustic Dependencies (Unverified in CI):**
   - Automated tests verify DSP math, codec bounds, subprocess wrappers, and simulated room degradation. **Real-hardware range per band (`audible`, `mid`, `ultrasonic`, custom `f0`/`f1`) is not yet measured**; only seeded simulation and loopback results exist. Actual acoustic range, speaker distortion, room reflections, and microphone sensitivity vary widely by hardware and room geometry and **must be tested locally (`airgap check` / `airgap preflight`) before stage demos**.
   - High-frequency (`16.2 / 17.2 kHz`) or custom `> 18 kHz` laptop microphone rolloff and off-axis attenuation can significantly reduce reception compared to loopback simulation.

2. **Operating System Voice-Processing Interference:**
   - OS-level "noise cancellation", automatic gain control (AGC), echo cancellation, and Bluetooth hands-free profiles (`16 kHz` wideband speech limit) can suppress continuous FSK tones or truncate `16–17 kHz` energy entirely.

3. **Low Bitrate (Not for Data Transfer):**
   - Achievable payload throughput is **`10–33 bits per second`** (roughly 1–4 characters/second before frame warmup and Reed-Solomon overhead). It is strictly inappropriate for large files or production telemetry.

4. **Monitor False Positives & Detection Horizon (`airgap monitor`):**
   - Evaluated via synthetic clips (`20/25` `80.0%` TPR, `2/32` `6.2%` FPR — see [DEFENSE_AND_HUNTING.md](DEFENSE_AND_HUNTING.md)): extreme high-pitch narrowband tones such as laptop coil whine or pure whistles near steady FSK shifts can occasionally raise low-mid confidence alerts, while ultra-low-amplitude stealth signals buried far below noise (`< -12 dB`) or spreads outside `800–22,500 Hz` will not trigger alerts.

5. **Not Production Cryptography:**
   - While `v3` frames add HMAC-SHA256 authentication and a session uint32 monotonic replay counter, SonicShield Lab payloads are plaintext (`unencrypted`) so students can inspect bits live. Never use SonicShield Lab to carry confidential data, credentials, or production control commands.
