# Troubleshooting Decision Tree

```text
Does offline loopback work?
  Run: airgap preflight
  ├─ FAIL ─> Check Python >= 3.10 and numpy installed; review printed fix hint.
  └─ PASS ─> Run WAV loopback: airgap tx "TEST" --save-wav test.wav --no-play && airgap rx --wav test.wav --plain
       ├─ Fails on mismatched sample rate? ─> Ensure both TX and RX use 48000 Hz (default).
       └─ Works! ─> Move to live speaker + microphone test:
            Run: airgap check   (RX)   +   airgap tx --calibrate --mode audible (TX)
            │
            ├─ "NO AUDIO - mic muted or wrong input?"
            │    ├─ Check OS mic mute button / hardware switch.
            │    ├─ Run: airgap rx --list-devices
            │    └─ Verify NOT selecting a `*.monitor` loopback sink instead of physical mic!
            │
            ├─ "CLIPPING - lower the speaker volume" (PK near 0 dBFS)
            │    └─ Reduce TX volume (`--volume 0.50`) or move laptop speaker > 1 m away.
            │
            ├─ Audible shows GOOD, but HIGH (16.2/17.2 kHz) shows NO SIGNAL / WEAK
            │    ├─ Turn OFF OS "AI Noise Cancellation / Voice Isolation / Echo Cancellation" on mic!
            │    ├─ Check mic hardware sample rate >= 44,100 Hz (16 kHz wideband mics cut off > 7 kHz).
            │    └─ If hardware rolls off > 15 kHz, use `--mode audible` for guaranteed hall reliability.
            │
            ├─ Sync locks (`SYNC_LOCKED`), starts decoding, then drops (`CARRIER LOST`)
            │    ├─ Room echo or AC fan too strong for 50 ms symbols.
            │    └─ Switch BOTH laptops to `--profile robust` (`100 ms` + `v2 FEC`).
            │
            └─ `CRC-8 FAIL` or `FEC could not repair frame`
                 ├─ Noise burst corrupted too many symbols at once.
                 └─ Switch TX & RX to `--profile robust`, enable `--fec`, reduce distance to 1–2 m.
```

## Quick Platform Notes
- **Linux (PipeWire / PulseAudio / ALSA):** Built-in `pw-play`/`pw-record`, `paplay`/`parecord`, `aplay`/`arecord` work with zero extra pip installs. Use `pavucontrol` -> Recording tab to disable WebRTC/noise-cancellation filters if enabled.
- **macOS & Windows:** Install `pip install "sonicshield-lab[audio]"` for PortAudio (`sounddevice`), and grant terminal Microphone permission under System Settings -> Privacy & Security.
- **Web Dashboard (`airgap web`) missing dependencies:** Install `pip install "sonicshield-lab[web]"` if FastAPI/Uvicorn are absent.
