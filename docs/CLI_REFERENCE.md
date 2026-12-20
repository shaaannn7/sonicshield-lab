# SonicShield Lab CLI Reference (`v0.2.0`)

*Auto-generated from live `argparse` definitions via `scripts/generate_cli_docs.py`.*

## Top-Level Entrypoint (`airgap`)

| Subcommand | Purpose | Legacy Compatibility Alias |
|---|---|---|
| [`airgap tx`](#airgap-tx) | Transmit words/sentences or calibration tones acoustically | `python3 airgap_tx.py ...` |
| [`airgap rx`](#airgap-rx) | Launch the projector-ready receiver HUD / decoder | `python3 airgap_rx.py ...` |
| [`airgap monitor`](#airgap-monitor) | Scan audible & ultrasonic bands for suspicious FSK transmissions | — |
| [`airgap check`](#airgap-check) | Listen for calibration tones and grade per-band microphone link | `python3 airgap_rx.py --check ...` |
| [`airgap preflight`](#airgap-preflight) | Verify audio backends, hardware devices, config, and DSP loopback | `python3 preflight.py ...` |
| [`airgap pregen`](#airgap-pregen) | Generate a ready-to-play offline WAV classroom/stage deck | `python3 pregen.py ...` |
| [`airgap sweep`](#airgap-sweep) | Run Monte Carlo simulated channel reliability benchmarks | `python3 sweep_channel.py ...` |
| [`airgap web`](#airgap-web) | Launch the local-only FastAPI + React live web dashboard | — |
| [`airgap doctor`](#airgap-doctor) | Collect a redacted diagnostics support bundle (no keys or audio by default) | — |

Global pre-subcommand options:
- `airgap --version` — print installed version string and exit.
- `airgap --config PATH <subcommand>` — load explicit TOML defaults.
- `airgap --verbose <subcommand>` — enable structured DEBUG logs.

```text
usage: airgap [-h] [--version] [--config CONFIG] [--verbose]
              [{check,doctor,monitor,preflight,pregen,rx,sweep,tx,web}]

SonicShield Lab — Educational & defensive acoustic air-gap signaling toolkit.

positional arguments:
  {check,doctor,monitor,preflight,pregen,rx,sweep,tx,web}
                        Subcommand to execute

options:
  -h, --help            show this help message and exit
  --version             show program's version number and exit
  --config CONFIG       Path to TOML configuration file
  --verbose             Enable structured debug logging

Run `airgap <command> --help` for full command options.
```

## `airgap tx`

Transmit words/sentences or calibration tones acoustically

```text
usage: airgap tx [-h] [--config CONFIG] [--verbose] [--band {audible,normal,mid,ultrasonic,high}]
                 [--mode {audible,high,mid}] [--f0 F0] [--f1 F1] [--sample-rate SAMPLE_RATE]
                 [--profile {fast,robust,standard}] [--key KEY] [--key-file KEY_FILE]
                 [--counter COUNTER] [--bit-ms BIT_MS] [--volume VOLUME] [--fec] [--delay DELAY]
                 [--repeat REPEAT] [--gap GAP] [--calibrate] [--save-wav SAVE_WAV] [--no-play]
                 [--backend {auto,pw-play,paplay,aplay,sounddevice}] [--interactive] [--no-color]
                 [message]

SonicShield Lab — Offline Educational Audio FSK Transmitter

positional arguments:
  message               Word or sentence to transmit (omit to enter live interactive typing mode)

options:
  -h, --help            show this help message and exit
  --config CONFIG       Path to TOML configuration file
  --verbose             Enable structured debug logging to stderr
  --band {audible,normal,mid,ultrasonic,high}
                        Frequency band preset: 'audible' (alias 'normal', 1.8/2.6 kHz), 'mid'
                        (7.2/8.1 kHz), 'ultrasonic' (alias 'high', 16.2/17.2 kHz)
  --mode {audible,high,mid}
                        Legacy frequency selector alias for --band (kept for backward
                        compatibility)
  --f0 F0               Custom bit-0 carrier frequency (Hz)
  --f1 F1               Custom bit-1 carrier frequency (Hz)
  --sample-rate SAMPLE_RATE
                        Sample rate in Hz (default: 48000)
  --profile {fast,robust,standard}
                        Reliability preset: 'fast' (30ms v1), 'standard' (50ms v2 FEC), 'robust'
                        (100ms v2 FEC)
  --key KEY             Pre-shared key string for v3 HMAC-SHA256 frames (prefer --key-file or
                        SONICSHIELD_PSK)
  --key-file KEY_FILE   Read pre-shared key bytes from file for v3 authenticated frames
  --counter COUNTER     Starting uint32 anti-replay counter for v3 authenticated frames (default:
                        1)
  --bit-ms BIT_MS       Bit duration in ms, 20..500 (default: 50 or --profile default). Use 100 in
                        echoey halls.
  --volume VOLUME       Output amplitude 0.01..1.0 (default: 0.85)
  --fec                 Send error-corrected v2/v2-MF frames (Reed-Solomon + CRC-16) for
                        drop/burst resilience
  --delay DELAY         Countdown seconds before playing (default: 0)
  --repeat REPEAT       Number of transmissions (default: 1)
  --gap GAP             Seconds between repeated transmissions (default: 1.5)
  --calibrate           Transmit two calibration test tones (f0 then f1)
  --save-wav SAVE_WAV   Write generated audio to a WAV file (numbered name_001.wav when several
                        bursts are sent)
  --no-play             Do not play audio (use with --save-wav)
  --backend {auto,pw-play,paplay,aplay,sounddevice}
                        Audio playback backend (default: auto)
  --interactive         Interactive typing prompt for live messages
  --no-color            Disable ANSI color output
```

### Interactive Prompt Commands (`airgap tx` with no payload)
- `:band <name>` / `:audible` / `:mid` / `:ultrasonic` / `:high` — switch band (clears manual `--f0`/`--f1` overrides)
- `:fec on` / `:fec off` — toggle Reed-Solomon + CRC-16 frames (`v2`)
- `:cal` — emit two-tone calibration sweep for `airgap check`
- `:status` — print mode, baud rate, FEC, volume, last airtime estimate
- `:clear` — clear session transmission log and redraw panel
- `:help` / `:quit` — show commands / exit

## `airgap rx`

Launch the projector-ready receiver HUD / decoder

```text
usage: airgap rx [-h] [--config CONFIG] [--verbose]
                 [--band {audible,normal,mid,ultrasonic,high,auto}]
                 [--mode {audible,high,mid,auto}] [--f0 F0] [--f1 F1] [--sample-rate SAMPLE_RATE]
                 [--profile {fast,robust,standard}] [--key KEY] [--key-file KEY_FILE]
                 [--bit-ms BIT_MS] [--snr SNR]
                 [--backend {auto,parecord,pw-record,arecord,sounddevice}] [--source SOURCE]
                 [--list-devices] [--wav WAV] [--record RECORD] [--realtime] [--check]
                 [--check-seconds CHECK_SECONDS] [--plain] [--no-color]

SonicShield Lab — Projector-Ready Acoustic FSK Receiver HUD

options:
  -h, --help            show this help message and exit
  --config CONFIG       Path to TOML configuration file
  --verbose             Enable structured debug logging to stderr
  --band {audible,normal,mid,ultrasonic,high,auto}
                        Frequency band preset: 'audible' (alias 'normal', 1.8/2.6 kHz), 'mid'
                        (7.2/8.1 kHz), 'ultrasonic' (alias 'high', 16.2/17.2 kHz), or 'auto' (scan
                        all)
  --mode {audible,high,mid,auto}
                        Legacy frequency selector alias for --band (kept for backward
                        compatibility)
  --f0 F0               Custom bit-0 carrier frequency (Hz)
  --f1 F1               Custom bit-1 carrier frequency (Hz)
  --sample-rate SAMPLE_RATE
                        Sample rate in Hz (default: 48000)
  --profile {fast,robust,standard}
                        Reliability preset: 'fast' (30ms v1), 'standard' (50ms v2 FEC), 'robust'
                        (100ms v2 FEC)
  --key KEY             Pre-shared key string for v3 HMAC-SHA256 frames (prefer --key-file or
                        SONICSHIELD_PSK)
  --key-file KEY_FILE   Read pre-shared key bytes from file for v3 authenticated frames
  --bit-ms BIT_MS       Bit duration in ms, 20..500 (default: 50 or --profile default). Must match
                        the transmitter.
  --snr SNR             Sync detection SNR threshold (default: 2.2)
  --backend {auto,parecord,pw-record,arecord,sounddevice}
                        Audio capture backend (default: auto)
  --source SOURCE       Optional audio input source/device name
  --list-devices        List audio capture devices and exit
  --wav WAV             Decode from a WAV file instead of live mic
  --record RECORD       Also save the live microphone audio to this WAV file (replay a bad run
                        later with --wav)
  --realtime            Pace --wav decoding at wall-clock speed
  --check               Link check: listen for the transmitter's --calibrate tones and report per-
                        band quality
  --check-seconds CHECK_SECONDS
                        Length of the --check listening window (default: 20)
  --plain               Plain line-based log output instead of terminal HUD
  --no-color            Render HUD without ANSI colors
```

## `airgap monitor`

Scan audible & ultrasonic bands for suspicious FSK transmissions

```text
usage: airgap monitor [-h] [--config CONFIG] [--verbose] [--scan {all,audible,mid,ultrasonic}]
                      [--band {audible,normal,mid,ultrasonic,high,auto}]
                      [--mode {audible,high,mid,auto}] [--f0 F0] [--f1 F1]
                      [--sample-rate SAMPLE_RATE] [--confidence CONFIDENCE] [--cooldown COOLDOWN]
                      [--profile {fast,robust,standard}] [--key KEY] [--key-file KEY_FILE]
                      [--bit-ms BIT_MS] [--no-decode]
                      [--backend {auto,parecord,pw-record,arecord,sounddevice}] [--source SOURCE]
                      [--list-devices] [--wav WAV] [--realtime] [--log-jsonl LOG_JSONL]
                      [--webhook WEBHOOK] [--allow-remote-webhook] [--plain] [--no-color]

SonicShield Lab — Defensive Acoustic FSK Anomaly & Covert-Channel Monitor

options:
  -h, --help            show this help message and exit
  --config CONFIG       Path to TOML configuration file
  --verbose             Enable structured debug logging to stderr
  --scan {all,audible,mid,ultrasonic}
                        Frequency regions to scan (default: all = audible + mid + ultrasonic)
  --band {audible,normal,mid,ultrasonic,high,auto}
                        Frequency band preset: 'audible' (alias 'normal', 1.8/2.6 kHz), 'mid'
                        (7.2/8.1 kHz), 'ultrasonic' (alias 'high', 16.2/17.2 kHz), or 'auto' (scan
                        all)
  --mode {audible,high,mid,auto}
                        Legacy frequency selector alias for --band (kept for backward
                        compatibility)
  --f0 F0               Custom bit-0 carrier frequency (Hz)
  --f1 F1               Custom bit-1 carrier frequency (Hz)
  --sample-rate SAMPLE_RATE
                        Sample rate in Hz (default: 48000)
  --confidence CONFIDENCE
                        Minimum FSK anomaly confidence score to alert, 0.20..0.99 (default: 0.62)
  --cooldown COOLDOWN   Minimum seconds between repeat alerts on same tone pair (default: 2.0)
  --profile {fast,robust,standard}
                        Reliability preset: 'fast' (30ms v1), 'standard' (50ms v2 FEC), 'robust'
                        (100ms v2 FEC)
  --key KEY             Pre-shared key string for v3 HMAC-SHA256 frames (prefer --key-file or
                        SONICSHIELD_PSK)
  --key-file KEY_FILE   Read pre-shared key bytes from file for v3 authenticated frames
  --bit-ms BIT_MS       Bit period for optional protocol decode (default: 50 or --profile)
  --no-decode           Run generic FSK tone-modulation detection only without decoding
                        SonicShield frames
  --backend {auto,parecord,pw-record,arecord,sounddevice}
                        Audio capture backend (default: auto)
  --source SOURCE       Optional input source/device
  --list-devices        List audio capture devices and exit
  --wav WAV             Scan a WAV file instead of live microphone
  --realtime            Pace --wav scanning at wall-clock speed
  --log-jsonl LOG_JSONL
                        Append structured JSON-Lines alerts to PATH
  --webhook WEBHOOK     Optional local HTTP(S) webhook URL for JSON alert delivery (disabled by
                        default)
  --allow-remote-webhook
                        Explicitly allow non-loopback hosts for --webhook
  --plain               Print one-line text alerts instead of terminal HUD
  --no-color            Disable ANSI colors in HUD
```

## `airgap check`

Listen for calibration tones and grade per-band microphone link

`airgap check [args...]` is an alias forwarding directly to `airgap rx --check [args...]`.

## `airgap preflight`

Verify audio backends, hardware devices, config, and DSP loopback

```text
usage: airgap preflight [-h] [--config CONFIG] [--verbose]
                        [--band {audible,normal,mid,ultrasonic,high,auto}]
                        [--mode {audible,high,mid,auto}] [--f0 F0] [--f1 F1]
                        [--sample-rate SAMPLE_RATE] [--bit-ms BIT_MS] [--no-self-test]
                        [--no-live-probe] [--strict] [--json]

SonicShield Lab — Audio, Config & DSP Preflight Check

options:
  -h, --help            show this help message and exit
  --config CONFIG       Path to TOML configuration file
  --verbose             Enable structured debug logging
  --band {audible,normal,mid,ultrasonic,high,auto}
                        Frequency band preset: 'audible' (alias 'normal', 1.8/2.6 kHz), 'mid'
                        (7.2/8.1 kHz), 'ultrasonic' (alias 'high', 16.2/17.2 kHz), or 'auto' (scan
                        all)
  --mode {audible,high,mid,auto}
                        Legacy frequency selector alias for --band (kept for backward
                        compatibility)
  --f0 F0               Custom bit-0 carrier frequency (Hz)
  --f1 F1               Custom bit-1 carrier frequency (Hz)
  --sample-rate SAMPLE_RATE
                        Sample rate for DSP loopback check (default: 48000)
  --bit-ms BIT_MS       Bit duration in ms for DSP loopback check (default: 50)
  --no-self-test        Skip offline v1/v2 DSP roundtrip check
  --no-live-probe       Skip live speaker-to-mic calibration tone level check
  --strict              Exit 1 on warnings as well as failures
  --json                Output JSON report
```

## `airgap pregen`

Generate a ready-to-play offline WAV classroom/stage deck

```text
usage: airgap pregen [-h] [--config CONFIG] [--verbose] [--out-dir OUT_DIR]
                     [--sample-rate SAMPLE_RATE] [--profile {fast,robust,standard}]
                     [--bit-ms BIT_MS] [--volume VOLUME] [--no-fec] [--dropout-ms DROPOUT_MS]
                     [--message MESSAGE] [--band {audible,normal,mid,ultrasonic,high}]
                     [--mode {audible,high,mid}] [--f0 F0] [--f1 F1] [--json]

SonicShield Lab — Offline Demo WAV Deck Pre-Generator

options:
  -h, --help            show this help message and exit
  --config CONFIG       Path to TOML configuration file
  --verbose             Enable structured debug logging
  --out-dir OUT_DIR     Output directory (default: ./pregen_deck)
  --sample-rate SAMPLE_RATE
  --profile {fast,robust,standard}
                        Reliability preset: 'fast' (30ms v1), 'standard' (50ms v2 FEC), 'robust'
                        (100ms v2 FEC)
  --bit-ms BIT_MS
  --volume VOLUME
  --no-fec              Skip generating v2 FEC sample WAVs
  --dropout-ms DROPOUT_MS
                        Dropout length in ms for FEC demo WAV (0 disables; default: 120)
  --message MESSAGE     Optional extra custom message WAV
  --band {audible,normal,mid,ultrasonic,high}
                        Frequency band preset: 'audible' (alias 'normal', 1.8/2.6 kHz), 'mid'
                        (7.2/8.1 kHz), 'ultrasonic' (alias 'high', 16.2/17.2 kHz)
  --mode {audible,high,mid}
                        Legacy frequency selector alias for --band (kept for backward
                        compatibility)
  --f0 F0               Custom bit-0 carrier frequency (Hz)
  --f1 F1               Custom bit-1 carrier frequency (Hz)
  --json                Print manifest JSON to stdout
```

## `airgap sweep`

Run Monte Carlo simulated channel reliability benchmarks

```text
usage: airgap sweep [-h] [--trials TRIALS] [--profile {fast,robust,standard}] [--bit-ms BIT_MS]
                    [--snr SNR] [--fec]
                    [--band {audible,normal,mid,ultrasonic,high,auto} [{audible,normal,mid,ultrasonic,high,auto} ...]]
                    [--modes {audible,high,mid} [{audible,high,mid} ...]] [--f0 F0] [--f1 F1]
                    [--hard] [--seed SEED] [--json JSON] [--markdown [MARKDOWN]]
                    [--check-thresholds CHECK_THRESHOLDS] [--workers WORKERS]

Channel stress sweep benchmark for SonicShield Lab.

options:
  -h, --help            show this help message and exit
  --trials TRIALS
  --profile {fast,robust,standard}
                        Optional reliability preset overriding default bit-ms and FEC
  --bit-ms BIT_MS       Bit duration in ms (default: 50 or --profile default)
  --snr SNR             receiver sync SNR threshold
  --fec                 transmit v2 frames (Reed-Solomon + CRC-16)
  --band {audible,normal,mid,ultrasonic,high,auto} [{audible,normal,mid,ultrasonic,high,auto} ...]
                        Band(s) to evaluate ('audible', 'mid', 'ultrasonic', or 'auto' for all
                        presets)
  --modes {audible,high,mid} [{audible,high,mid} ...]
  --f0 F0               Custom bit-0 carrier frequency (Hz)
  --f1 F1               Custom bit-1 carrier frequency (Hz)
  --hard                venue-realistic stress set
  --seed SEED           Deterministic RNG seed (default: 2026)
  --json JSON           Write structured JSON results to PATH
  --markdown [MARKDOWN]
                        Write Markdown benchmark table to PATH (or print to stdout if no PATH)
  --check-thresholds CHECK_THRESHOLDS
                        Verify results against threshold JSON; exit 1 on regression
  --workers WORKERS
```

## `airgap web`

Launch the local-only FastAPI + React live web dashboard

```text
usage: airgap web [-h] [--config CONFIG] [--verbose] [--host HOST] [--port PORT]
                  [--band {audible,normal,mid,ultrasonic,high,auto}]
                  [--mode {audible,high,mid,auto}] [--f0 F0] [--f1 F1]
                  [--profile {fast,robust,standard}] [--bit-ms BIT_MS] [--fec]
                  [--sample-rate SAMPLE_RATE] [--snr SNR] [--scan {all,audible,mid,ultrasonic}]
                  [--confidence CONFIDENCE] [--mic] [--source SOURCE] [--backend BACKEND]
                  [--wav WAV] [--open] [--key KEY] [--key-file KEY_FILE]

Launch the local-only SonicShield Lab FastAPI + React web dashboard.

options:
  -h, --help            show this help message and exit
  --config CONFIG       Path to TOML configuration file
  --verbose             Enable structured debug logging
  --host HOST           Bind address (default loopback 127.0.0.1; avoid exposing on untrusted
                        networks)
  --port PORT           TCP listen port (default: 8765)
  --band {audible,normal,mid,ultrasonic,high,auto}
                        Frequency band preset: 'audible' (alias 'normal', 1.8/2.6 kHz), 'mid'
                        (7.2/8.1 kHz), 'ultrasonic' (alias 'high', 16.2/17.2 kHz), or 'auto' (scan
                        all)
  --mode {audible,high,mid,auto}
                        Legacy frequency selector alias for --band (kept for backward
                        compatibility)
  --f0 F0               Custom bit-0 carrier frequency (Hz)
  --f1 F1               Custom bit-1 carrier frequency (Hz)
  --profile {fast,robust,standard}
                        Reliability preset: 'fast' (30ms v1), 'standard' (50ms v2 FEC), 'robust'
                        (100ms v2 FEC)
  --bit-ms BIT_MS       Bit duration in milliseconds (20..500)
  --fec                 Default TX payloads to v2 FEC
  --sample-rate SAMPLE_RATE
                        DSP sample rate in Hz (default: 48000)
  --snr SNR             Demodulator SNR lock threshold (default: 2.2)
  --scan {all,audible,mid,ultrasonic}
                        IDS monitor frequency scope (default: all)
  --confidence CONFIDENCE
                        IDS monitor alert confidence threshold (default: 0.62)
  --mic                 Automatically begin live microphone capture on startup
  --source SOURCE       Audio capture source identifier
  --backend BACKEND     Audio capture backend name
  --wav WAV             Pre-analyze a WAV file at startup
  --open                Attempt to open default browser to dashboard URL
  --key KEY             Pre-shared key string for v3 HMAC-SHA256 frames (prefer --key-file or
                        SONICSHIELD_PSK)
  --key-file KEY_FILE   Read pre-shared key bytes from file for v3 authenticated frames
```

## `airgap doctor`

Collect a redacted diagnostics support bundle (no keys or audio by default)

```text
usage: airgap doctor [-h] [--config CONFIG] [--verbose]
                     [--band {audible,normal,mid,ultrasonic,high,auto}]
                     [--mode {audible,high,mid,auto}] [--f0 F0] [--f1 F1] [--out OUT] [--json]
                     [--no-self-test] [--attach-wav ATTACH_WAV]

Collect a redacted SonicShield Lab diagnostics bundle (excludes keys and audio by default).

options:
  -h, --help            show this help message and exit
  --config CONFIG       Path to TOML configuration file
  --verbose             Enable structured debug logging
  --band {audible,normal,mid,ultrasonic,high,auto}
                        Frequency band preset: 'audible' (alias 'normal', 1.8/2.6 kHz), 'mid'
                        (7.2/8.1 kHz), 'ultrasonic' (alias 'high', 16.2/17.2 kHz), or 'auto' (scan
                        all)
  --mode {audible,high,mid,auto}
                        Legacy frequency selector alias for --band (kept for backward
                        compatibility)
  --f0 F0               Custom bit-0 carrier frequency (Hz)
  --f1 F1               Custom bit-1 carrier frequency (Hz)
  --out OUT             Write zipped diagnostics bundle to PATH (.zip)
  --json                Print full diagnostics JSON to stdout
  --no-self-test        Skip DSP loopback self-test
  --attach-wav ATTACH_WAV
                        Optionally include one WAV sample (<= 10 MiB) inside the support bundle
```
