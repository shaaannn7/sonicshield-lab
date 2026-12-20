# 45-Minute Classroom Lesson Plan: Sound Across an Air Gap

- **Target Audience:** School Students, Ages 11–16 (Classes 6–10)
- **Subjects:** Computer Science, Digital Citizenship & Cyber-Safety, Physics of Sound
- **Equipment Required:**
  - 2 laptops (`Laptop A` offline in Airplane Mode, `Laptop B` plugged into projector) **OR** 1 projector laptop running `airgap web` offline loopback mode (zero speakers needed if practicing).
  - Student printed copies of [WORKSHEET_AND_QUIZ.md](WORKSHEET_AND_QUIZ.md).

---

## Learning Objectives
By the end of the session, students will be able to:
1. Define what a computer **air gap** is and explain why turning off Wi-Fi and Bluetooth reduces network risk.
2. Explain how digital bits (`0` and `1`) can be carried across empty air using **Audio Frequency-Shift Keying (FSK)** sound waves (`f0` vs `f1`).
3. Describe why Error-Correcting Codes (**Reed-Solomon**) let receivers heal corrupted messages when real-world interference hits.
4. Name three physical and technical defenses protecting sensitive rooms against acoustic side-channel leaks.

---

## Timed Agenda (45 Minutes)

### 00:00 – 07:00 | Hook & Question: "Can Two Unplugged Laptops Talk?"
- Show `Laptop A` visibly in **Airplane Mode (Wi-Fi OFF, Bluetooth OFF, zero cables)**.
- Ask the class: *"If a computer has zero internet, zero cables, and zero Wi-Fi, can a message still cross this desk to `Laptop B`?"*
- Introduce the term **Air Gap** (like a drawbridge raised over a castle moat) and **Physics Side-Channels** (light, heat, vibrations, sound).

### 07:00 – 17:00 | Part 1 Live Demo: Binary in Sound (`Audible Mode: 1.8 / 2.6 kHz`)
- Show `Laptop B` projector screen running `airgap rx --profile standard` (or `airgap web`).
- Transmit a student-chosen word (`HELLO_GRADE8`) from `Laptop A` in **audible mode**.
- Point to the live HUD/Waterfall: show the frequency hopping between **two notes (`1,800 Hz` = `0`, `2,600 Hz` = `1`)**, byte-by-byte binary decoding, and green `VERIFIED (CRC-16 PASS)` banner.
- Have students complete **Worksheet Part A** (encoding a 2-letter ASCII binary trace!).

### 17:00 – 27:00 | Part 2 Live Demo: The "Age-Test" High-Frequency Channel (`16.2 / 17.2 kHz`)
- Switch `Laptop A` to `--band ultrasonic` (`16,200 / 17,200 Hz`; legacy alias `--mode high`). Point out the mandatory visible disclosure line on screen (`TRANSMITTING band=ultrasonic ... (near-inaudible)`) so students see that ethical demos never hide transmissions.
- Transmit `SILENT_WAVE`. Ask: *"Raise your hand right now if you hear a mosquito chirp!"*
- Observe that most younger students raise their hands while teachers/older adults often hear complete silence!
- Discuss **human hearing biology (20 Hz–20 kHz, age presbycusis)** and how microphones + `airgap monitor` still catch the carrier even when adults cannot hear it.

> **Classroom Note — Audible vs. Mid vs. Ultrasonic Bands:**
> - **Audible (`--band audible`, `1.8 / 2.6 kHz`):** Clearly heard by everyone; best for first explanations of how `0` and `1` map to two musical notes.
> - **Mid (`--band mid`, `7.2 / 8.1 kHz`):** Sits above everyday classroom voices (`< 4 kHz`) while staying below laptop mic high-frequency rolloff; still clearly audible as high chirps.
> - **Ultrasonic (`--band ultrasonic`, `16.2 / 17.2 kHz`):** Near-inaudible to adults, ideal for the age-test and showing why defenders monitor beyond human hearing. *Note: **real-hardware range per band is not yet measured** across different classrooms; always run `airgap check` or `airgap preflight --band <band>` before class, and keep `--band audible` ready as a reliable stage backup.*

### 27:00 – 35:00 | Part 3 Live Demo: Healing Broken Sound (`Reed-Solomon Math + Integrity`)
- Explain how clapping, echoes, or shuffling backpacks can damage bits in flight.
- Send a frame with FEC ON (or click `Demo: Ultrasonic + FEC Repair` in `airgap web`, OR clap once mid-message!) -> highlight the amber **`FEC REPAIRED N BYTES`** badge!
- Connect briefly to **QR codes and spacecraft radio**, which use the exact same Reed-Solomon math to survive scratches and cosmic noise!
- Optionally demonstrate `--key-file` (`v3` `AUTHENTIC` vs `REPLAY`) so students understand why verification alone isn't authentication without cryptography.

### 35:00 – 45:00 | Wrap-Up, Quiz & Defensive Takeaways
- Run `airgap monitor` for 30 seconds showing how defenders detect unauthorized tone transmissions in real time.
- Review the **4 Defenses**:
  1. Remove/disable speakers and microphones in high-security zones.
  2. Physical device policies (no personal phones inside restricted server rooms).
  3. Acoustic dampening & SCIF shielded rooms.
  4. Out-of-band anomaly detection (`airgap monitor`).
- Students complete the 8-question quiz in [WORKSHEET_AND_QUIZ.md](WORKSHEET_AND_QUIZ.md); review answers together using [ANSWER_KEY.md](ANSWER_KEY.md).
