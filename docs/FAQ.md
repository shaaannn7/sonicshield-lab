# Frequently Asked Questions (FAQ)

**1. Is SonicShield Lab malware or an exploit tool?**  
No. SonicShield Lab is a defensive security education toolkit and acoustic detector. Transmissions are strictly explicit user-triggered demonstrations of pure FSK audio physics, paired with out-of-band acoustic monitoring (`airgap monitor`) to teach students and defenders how air gaps can leak sound and how to catch them.

**2. Can I run the entire demo without two laptops or physical speakers?**  
Yes! Run either `airgap preflight`, WAV loopback (`airgap tx ... --save-wav clip.wav --no-play && airgap rx --wav clip.wav --realtime`), or `airgap web` using the built-in silent **Loopback Test** and classroom demo presets (`Audible Frame`, `Ultrasonic + FEC Repair`, `Rogue FSK Alert`).

**3. Why do teenagers hear the `high` mode (`16.2 / 17.2 kHz`) while adults often cannot?**  
Human high-frequency hearing declines gradually with age (presbycusis). Many adults above age 30 cannot hear `17 kHz` at moderate speaker volumes, while younger ears (ages 11–18) often detect a soft chirp—making it an unforgettable live classroom moment.

**4. Why did `16.2 / 17.2 kHz` fail on one laptop microphone when `1.8 / 2.6 kHz` worked?**  
Modern videoconferencing OS pipelines ("AI Noise Suppression", WebRTC, Beamforming, Voice Isolation) actively filter out steady pure tones and high frequencies above voice speech bands (`> 8 kHz`). Always run `airgap check` + `tx --calibrate` beforehand and disable OS voice noise cancellation on the receiving microphone, or switch to `--mode audible`.

**5. Why not transmit at `20–24 kHz` where nobody can hear anything?**  
Standard laptop speakers and consumer microphones captured at `44.1 kHz` / `48 kHz` often suffer steep hardware low-pass attenuation above `17.5–18 kHz`. Choosing `16.2 / 17.2 kHz` keeps compatibility across standard classroom laptops.

**6. How fast does it transfer text?**  
Intentionally slow and dramatic for visual teaching: `33.3 bps` (`fast`), `20.0 bps` (`standard` + FEC), or `10.0 bps` (`robust` + FEC). A 14-character message takes roughly 6–12 seconds including warmup/sync/parity overhead.

**7. Does SonicShield Lab phone home or send telemetry?**  
Never. The entire CLI, modem, preflight, benchmark, and FastAPI/React web dashboard operate 100% offline. All frontend JavaScript and CSS assets are bundled locally inside the package.

**8. How do I inspect a bug or send diagnostics safely without leaking secrets or audio?**  
Run `airgap doctor --out support_bundle.zip`. It automatically redacts pre-shared key environment variables (`SONICSHIELD_PSK`) and excludes raw microphone audio unless you explicitly pass `--attach-wav`.
