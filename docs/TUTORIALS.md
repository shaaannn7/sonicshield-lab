# Tutorials — SonicShield Lab

Step-by-step hands-on labs tailored for three primary audiences. All tutorials run 100% offline.

---

## Tutorial 1: Classroom Demo (Ages 11–16 / Cyber-Awareness)

**Goal:** Show how an air-gapped computer without Wi-Fi or Bluetooth can send a short visible token using sound waves, and show how math (Reed-Solomon error correction) fixes corrupted bits in air.

1. **Before Class (Zero-Hardware Practice Loop):**
   ```bash
   airgap pregen --out ./stage_deck --text "SAFETY_RULE_1"
   airgap rx --wav ./stage_deck/02_standard_fec_high.wav --realtime
   ```
2. **Start Projector Receiver (Laptop B — Mic Laptop):**
   ```bash
   airgap rx --profile standard
   ```
   *(Or launch the visual Web Dashboard projector view: `airgap web --mic --profile standard`, then open `http://127.0.0.1:8765`.)*
3. **Run Venue Check Before Students Arrive:**
   - Check `--band` calibration before teaching (**real-hardware range per band is not yet measured** in controlled physical room tests; only simulated and loopback results exist):
   - On Receiver Laptop B: `airgap check --band auto --seconds 20` *(or `--band audible` / `--band mid` / `--band ultrasonic`)*
   - On Transmitter Laptop A: `airgap tx --calibrate --band ultrasonic` *(or `--band mid`, `--band audible`)*
   - Confirm verdict shows **`GOOD`** on the chosen band.
4. **Live Stage Teaching Moments (Audible vs. Mid vs. Ultrasonic):**
   - Start with `--band audible` (`1.8 / 2.6 kHz`, alias `--band normal`) so students clearly hear the "digital beeps" turn into letters on the big screen (`Hello Class`).
   - Optionally contrast `--band mid` (`7.2 / 8.1 kHz`) to show pitch separation above human speech formants.
   - Switch to `--band ultrasonic` (`16.2 / 17.2 kHz`, alias `--band high`) and point out the visible on-screen disclosure (`TRANSMITTING band=ultrasonic ... (near-inaudible)` / web `TX ACTIVE` banner) while asking: *"Raise your hand if you hear a faint chirp!"* Older adults often hear nothing while students raise hands — demonstrating human hearing limits! Press `b` inside `airgap rx` to cycle active decoder bands live.
   - Briefly clap or step between laptops during `--profile standard` transmission so students see `FEC REPAIRED N BYTES` turn amber on the projector!
5. **Defensive Takeaway:** Wrap up by explaining SCIF shielding, acoustic dampening, disabling microphones/speakers on sensitive stations, and acoustic defense monitors (`airgap monitor`).

---

## Tutorial 2: Red / Blue Acoustic Security Exercise

**Goal:** Contrast unauthenticated (`v1`/`v2`) acoustic channels against HMAC-SHA256 authenticated frames (`v3`) and blue-team out-of-band FSK alerting (`airgap monitor`).

1. **Generate Shared Key (Both Blue & Red/Authorized Nodes):**
   ```bash
   head -c 32 /dev/urandom | base64 > demo_team.psk
   chmod 600 demo_team.psk
   ```
2. **Start Blue-Team Acoustic Monitor & JSONL Logger:**
   ```bash
   airgap monitor --key-file ./demo_team.psk --log-jsonl ./alerts.jsonl
   ```
3. **Phase A — Unauthorized / Rogue Modulation Detection (Offline Loopback WAV):**
   Simulate a non-SonicShield narrowband FSK signal or unauthorized unauthenticated transmission (`v2`):
   ```bash
   airgap tx "UNAUTH_TEST" --mode audible --fec --save-wav /tmp/unauth.wav --no-play
   airgap monitor --wav /tmp/unauth.wav --plain --key-file ./demo_team.psk
   ```
   Observe FSK detection alert emitted in `./alerts.jsonl` (`source`, `f0_hz`, `f1_hz`, `conf`, `snr_db`).
4. **Phase B — Authenticated `v3` Transmission & Replay Defense:**
   ```bash
   airgap tx "ALLOW_DEPLOY_#1" --fec --key-file ./demo_team.psk --counter 10 --save-wav /tmp/v3_auth.wav --no-play
   ```
   Play `/tmp/v3_auth.wav` twice into `airgap rx --key-file ./demo_team.psk`:
   - **First reception:** `AUTHENTIC` (`ctr=10`)
   - **Second reception (recorded replay attack):** Flagged immediately as **`REPLAY`**!

---

## Tutorial 3: University DSP & Protocol Lab

**Goal:** Inspect FSK modulation physics, Goertzel/Hann spectral leakage, Reed-Solomon GF(256) bounded recovery, and quantitative SNR benchmarking.

1. **Inspect Worked Wire Vectors (`PROTOCOL.md`):**
   Decode byte-by-byte structure for `v1` (`0xD5`), `v2` (`0x2A`), `v2-MF` (`0xB3`), and `v3` (`0x4C`) in `PROTOCOL.md`.
2. **Benchmark Profiles Under Simulated Room Degradation:**
   ```bash
   airgap sweep --seed 2026 --trials 10 --hard --profile fast --markdown fast_report.md
   airgap sweep --seed 2026 --trials 10 --hard --profile robust --markdown robust_report.md
   ```
   Compare single-tone white noise survivability (`fast` vs `robust`), `RT60 = 0.8s` hall reverberation decay, and `150 ms` complete burst dropout recovery via Reed-Solomon parity bytes.
3. **Evaluate Monitor ROC / False-Positive Rates:**
   ```bash
   pip install -e ".[eval]"
   python3 -m sonicshield_lab.tools.eval_monitor --out-dir ./my_eval
   ```
   Examine confusion counts across 57 clips (modulated carriers + concurrent speech vs 6 benign noise classes) and spectrograms generated under `./my_eval/`.
