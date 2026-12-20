# Live Stage & Buyer Demo Script (10-Minute Precision Flow)

**Pre-Demo Check (T-15 min, backstage):**
1. Run `airgap preflight` on both laptops (zero FAIL checks).
2. On Receiver (`Laptop B`, projector), turn OFF OS mic noise suppression. Run `airgap check` while Transmitter (`Laptop A`, Airplane Mode ON) runs `airgap tx --calibrate --mode high` and `--mode audible` -> confirm **`GOOD`** verdict. *(Fallback ready: `airgap pregen --out ./backup_wavs` on desktop, or `airgap web` offline loopback.)*

---

## 00:00 – 01:30 | Hook: True Isolation vs. Physics
- **Show:** Hold up `Laptop A` showing Airplane Mode ON, Wi-Fi disabled, Bluetooth disabled, zero cables. Put `Laptop B` up on projector (`airgap rx --profile standard`).
- **Say:** *"Every compliance checklist says unplugged means isolated. But computers interact with air through speakers, coils, and fans. Watch two computers exchange text without a single radio packet."*

## 01:30 – 03:30 | Scene 1: Visible Sound Carrying Data (`1.8 / 2.6 kHz`)
- **Action (`Laptop A`):** Type `SAFETY_FIRST` and press Enter in `airgap tx` (`audible` mode, `v2` FEC).
- **Point to Projector:** Highlight cyan `SYNC LOCKED`, byte counter stepping up (`1..12 B`), spectral bar flipping `0` (`1800 Hz`) vs `1` (`2600 Hz`), ending on bright green **`VERIFIED | CRC-16 PASS`**.

## 03:30 – 05:30 | Scene 2: The Audience Age-Split Trick (`16.2 / 17.2 kHz`)
- **Action (`Laptop A`):** Type `:high`, press Enter, then send `AIR_GAP_2026`.
- **Ask Audience:** *"Keep quiet and raise your hand if you hear a faint chirp right now."* (Teens/young adults raise hands; older adults hear silence while the projector decodes cleanly.)
- **Takeaway:** *"Microphones pick up signals many human ears never notice."*

## 05:30 – 07:30 | Scene 3: Self-Healing Math & Replay Protection (`v2 FEC` + `v3`)
- **Action:** Either run `airgap web` and click **`Demo: Ultrasonic + FEC Repair`** (`REED_SOLOMON_FIX` repaired live -> amber **`FEC REPAIRED 2 BYTES`**) OR clap mid-frame live with `--profile standard`.
- **Switch briefly to `v3` (`--key-file`):** Show `AUTHENTIC` on first play, then replay the recorded `.wav` showing immediate **`REPLAY`** crimson flag.

## 07:30 – 09:30 | Scene 4: Turning Offense Proof into Blue-Team Defense (`airgap monitor`)
- **Action:** Switch to `airgap monitor` (or click **`Demo: Rogue FSK Alert`** in `airgap web`).
- **Say:** *"Teaching the physics only matters if we teach detection and hardening. Notice our monitor alerts on both SonicShield and completely unknown rogue narrowband tones (`unknown_fsk`/`generic_fsk`), emits SIEM-ready JSONL, and keeps everything 100% local."*

## 09:30 – 10:00 | Close & Call to Action
- **Summarize defenses:** Physical mic/speaker policies, SCIF dampening, disabling unneeded onboard audio hardware, continuous out-of-band monitoring, and safe classroom hands-on education (`airgap` open core + classroom/enterprise kit).
