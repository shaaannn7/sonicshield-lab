# Defensive Acoustic Monitoring, Threat Hunting & Mitigation Guide

Applies to: **SonicShield Lab (`sonicshield-lab >= 0.2.0`)** (`airgap monitor`, `v3` authenticated framing)  
Positioning: *Out-of-band acoustic detection and defensive hardening for schools, universities, air-gapped labs, and red/blue security teams.*

---

## 1. Operational Role of `airgap monitor`

Standard network firewalls, EDR agents, and DLP proxies do not inspect sound waves crossing a room. `airgap monitor` provides a standalone, fully offline defensive sensor that listens on a dedicated monitoring microphone across three isolated frequency bands simultaneously:

| Scan Band | Monitored Range (`48 kHz`) | Purpose |
|---|---:|---|
| `audible` | `800 Hz – 4,500 Hz` | Catches audible FSK modems & speaker telemetry without letting lower room rumble dominate |
| `mid` | `4,500 Hz – 14,000 Hz` | Catches mid-band tonal carriers often missed by human attention over noisy speakers |
| `ultrasonic` | `14,000 Hz – 22,500 Hz` *(<= 0.48 f_s)* | Independently monitors near-ultrasonic carriers even while loud speech (`< 4 kHz`) is active |

`airgap monitor` does **not** require knowing SonicShield framing (`0xAA 0xAA` or SFDs). It raises generic alerts from signal physics (narrowband local prominence, strong negative amplitude anti-correlation between two distinct frequencies `>= 180 Hz` apart, alternating switching rate `>= 4 Hz`, discrete dwell regularity), and attaches decoded payload metadata whenever SonicShield frames are also recognized.

---

## 2. Simulated Detection Evaluation (Honest Baseline)

Evaluated deterministically via [`sonicshield_lab.tools.eval_monitor`](file:///home/shan/Downloads/Projects/airgap/src/sonicshield_lab/tools/eval_monitor.py) (`--seed 2026`, `48 kHz`, default `confidence >= 0.62`, `decode_protocol=False` pure generic detector) across **25 positive FSK clips** and **32 negative benign clips** spanning **6 room-noise categories**:

- **True Positive Rate (Recall):** **`20/25` (`80.0%`)**
- **False Positive Rate:** **`2/32` (`6.2%`)**
- **Precision:** **`90.9%`**

| Category | Ground Truth | Clips | Alerts Raised | Trigger Rate | Notes |
|---|---|---:|---:|---:|---|
| `fsk_sonicshield` | Positive | 6 | 6 | `100.0%` | SonicShield `v1`/`v2` (`audible` + `high`, `30/50/100 ms`) |
| `fsk_unseen` | Positive | 8 | 8 | `100.0%` | Non-SonicShield raw FSK pairs (`1.2/2.1k` to `19.2/20.1k`, `25–80 ms`) |
| `fsk_degraded` | Positive | 11 | 6 | `54.5%` | Passes `+10/+3/0 dB`, `0.08` weak FSK+fan, and concurrent speech+ultrasonic FSK |
| `speech` | Negative | 5 | 0 | `0.0%` | Multi-harmonic pitch-modulated speech contours (`0` false alarms) |
| `fans` | Negative | 5 | 0 | `0.0%` | Pink/brown HVAC & server-rack noise + `120 Hz` hum (`0` false alarms) |
| `claps` | Negative | 5 | 0 | `0.0%` | Impulsive hand claps & mechanical key bursts `1..9/s` (`0` false alarms) |
| `coil_whine` | Negative | 5 | 0 | `0.0%` | Steady/drifting GPU/DC-DC tones `14.8..20.4 kHz` + dual harmonics (`0` false alarms) |
| `alarms` | Negative | 6 | 1 | `16.7%` | `0/5` on steady, pulsed, `1 Hz` siren, FM sweep; `1/1` on `6 Hz` dual-tone square buzzer |
| `music` | Negative | 6 | 1 | `16.7%` | `0/5` on chords, slow arpeggio, guitar strums; `1/1` on fast `10 bps` musical trill |

![Per-Class Evaluation Summary](assets/monitor_eval_summary.png)
![Confidence Sensitivity Sweep](assets/monitor_confidence_curve.png)
![Spectrogram Contrast: FSK vs Coil Whine vs Speech](assets/monitor_spectrograms.png)

### Verified Edge Cases Behind the Numbers
- **Exact False Negatives (`5/25`, `fsk_degraded`):**
  1. `fsk_snr_neg15db` (`-15 dB` wideband white noise) & `fsk_snr_neg22db` (`-22 dB`): signal drops below the `3.0x` local prominence floor (wideband cutoff lies around `-10 dB`).
  2. `fsk_burst_0_22s` (`0.22 s` micro-burst): shorter than the `~0.8 s` (`>= 5` switch) observation window.
  3. `fsk_narrow_shift_90hz` (`18,500 / 18,590 Hz`): frequency spacing `< 180 Hz` minimum cluster separation.
  4. `fsk_above_nyquist_band` (`23,100 / 23,600 Hz`): exceeds `22,500 Hz` (`<= 0.48 * 48 kHz`) scan ceiling.
- **Exact False Positives (`2/32`):**
  - `benign_alarm_fast_trill` (`2200/2900 Hz @ 6 Hz` square alternation) and `benign_music_trill` (`1760/2093 Hz @ 10 bps` alternating notes). Both waveforms are physically alternating constant-envelope two-tone signals without framing headers. If alerting in an office near dual-tone door buzzers, restrict monitoring to `--scan ultrasonic` (`14–22.5 kHz`) and correlate audible alerts before escalating.

---

## 3. What This Detects vs What It Cannot

| What `airgap monitor` Detects Well | Known Blind Spots & Physical Limits |
|---|---|
| Continuous-phase or sharp 2-FSK modulated carriers inside `800 Hz – 22.5 kHz` (`48 kHz` capture) | Signals above Nyquist (`> 0.48 * f_s`) or attenuated by cheap laptop mics (`> 18–20 kHz` rolloff) |
| Unknown frequencies (`>= 180 Hz` separation) and bit rates (`~4..125 bps`) sustained `>= ~0.8 s` | Sub-second micro-bursts (`< 0.5 s`), slow `< 3 bps` signaling, or ultra-narrow `< 180 Hz` shifts |
| Ultrasonic acoustic signaling hidden underneath audible room speech (`< 4.5 kHz`) | OS noise-cancellation/AGC enabled on the monitor's own mic input (can erase steady sine tones!) |
| Simultaneous frame decode + `v3` `AUTHENTIC` / `UNVERIFIED` / `REPLAY` status attribution | Spread-spectrum (DSSS/FHSS), OFDM, wideband impulse modulation, or non-acoustic side channels (EMI/RF, optical, thermal) |

---

## 4. Blue-Team Threat Hunting Playbook

### Step 1: Form Concrete Hypotheses
- **Hypothesis A (Ultrasonic Leak):** An unauthorized script or compromised host in a segmented zone uses desktop speakers or piezo transducers to modulate `14–22 kHz` FSK bursts (`airgap monitor --scan ultrasonic --log-jsonl alerts.jsonl`).
- **Hypothesis B (Spoofed/Replayed Acoustic Trigger):** An attacker inside speaker range plays recorded `v1`/`v2` or captured `v3` audio to trigger an audio-listening test harness (`auth_status == "UNVERIFIED"` or `"REPLAY"`).

### Step 2: Acoustic & Host Telemetry Correlation
Ingest JSON-Lines alert logs produced by `airgap monitor --log-jsonl /var/log/sonicshield/alerts.jsonl`:
```json
{
  "timestamp": "2026-12-19T18:20:00+05:30",
  "band": "ultrasonic",
  "f0_hz": 16188.0,
  "f1_hz": 17188.0,
  "est_bit_ms": 50.0,
  "est_baud": 20.0,
  "confidence": 0.96,
  "snr_db": 18.2,
  "switches": 16,
  "source": "protocol+generic",
  "decoded_protocol": "v3",
  "decoded_text": "...",
  "auth_status": "REPLAY"
}
```

Inspect alerts offline with `jq`:
```bash
# High-confidence ultrasonic alerts or any spoofing/replay events
jq -c 'select(.confidence >= 0.75 and (.band == "ultrasonic" or .auth_status == "REPLAY" or .auth_status == "UNVERIFIED"))' alerts.jsonl
```

Correlate timestamps against host audio device activity on Linux endpoints in the isolated room:
```bash
# Check processes holding /dev/snd/* or active PipeWire/PulseAudio playback streams
fuser -v /dev/snd/*
pw-cli list-objects Node | grep -E "node.name|media.class|application.process.binary"
```

### Step 3: Validate Detection Pipelines Safely (Lab Only)
Replay known WAV captures into `airgap monitor` without transmitting live sound:
```bash
airgap pregen --out-dir ./lab_deck
airgap monitor --wav ./lab_deck/01_audible_hello.wav --log-jsonl /tmp/verify.jsonl --plain
```

### Step 4: Optional Local SIEM Webhook Forwarding
By default `--webhook` is disabled and **all non-loopback targets are refused** to guarantee zero unintended outbound traffic:
```bash
airgap monitor --log-jsonl /var/log/sonicshield/alerts.jsonl --webhook http://127.0.0.1:9000/ingest
```
Passing an external collector IP requires explicit operator opt-in with `--allow-remote-webhook`.

---

## 5. Threat-to-Control Mitigation Mapping

| Threat Scenario | Primary Risk | Recommended Mitigations (Layered Defense-in-Depth) | Verification Check |
|---|---|---|---|
| **Acoustic exfiltration from air-gapped workstation** | Confidential data modulated out via built-in speakers/headphones | **Physical:** Remove/disconnect internal speakers & buzzers; seal jacks.<br>**OS/Firmware:** Disable HD Audio codec in UEFI/BIOS; blacklist `snd_*` kernel modules on high-security nodes.<br>**Monitor:** Deploy out-of-band `airgap monitor` sensors in the room (`--scan all`). | `aplay -l` shows no playback hardware; `airgap preflight` flags no audio sinks. |
| **Bypass via mobile phones or hidden microphones** | Attacker captures faint ultrasonic FSK from across room (`1–4 m`) | **Policy & Physical:** Enforce device-free SCIF zones (lockers outside room); use acoustic baffling / background masking above target floor.<br>**Protocol/Hardware:** Minimize speaker volume / disable unintended piezoelectric PWM resonance. | Physical room inspection + calibrated `airgap check` attenuation check. |
| **Unauthenticated command injection (`v1`/`v2` spoofing)** | Phone speaker replays valid `v1`/`v2` tones to trigger automated audio listeners | **Protocol:** Never build unattended automation on unauthenticated sound (`v1`/`v2`). Use `v3` (`--key-file` / `SONICSHIELD_PSK`) HMAC-SHA256 verification.<br>**Monitor:** Alert immediately on `UNVERIFIED` `v3` frames. | Forged WAV without valid PSK displays `UNVERIFIED` in `rx` HUD & alert logs. |
| **Record-and-replay of genuine `v3` audio** | Previously captured genuine transmission replayed later | **Protocol:** Enforce monotonic `ReplayGuard` counters per PSK session; maintain strict key rotation (`--counter`).<br>**Operational:** Require human visual/physical verification for stage or control actions. | Replaying an identical `v3` WAV produces `REPLAY BLOCKED` (`ReplayGuard` counter unchanged). |
| **Monitor blindness due to OS DSP processing** | Endpoint noise suppression erases steady ultrasonic/FSK tones | **Endpoint Audio Config:** Use raw/unfiltered capture profile; disable WebRTC/PipeWire/OS AI noise cancellation on sensor microphones; check `> 16 kHz` headroom quarterly with `airgap tx --calibrate` + `airgap check`. | `airgap check` reports `GOOD` SNR in both `audible` and `high` (`> 16 kHz`) bands. |
