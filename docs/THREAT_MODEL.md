# Threat Model (STRIDE) — SonicShield Lab

## 1. System Scope & Trust Boundaries

SonicShield Lab operates across four explicit trust boundaries:
1. **Host Operator Plane (`Trusted Local User`):** Runs CLI (`airgap tx`, `rx`, `monitor`, `web`), supplies TOML configs, WAV files, custom `--band` / `--f0` / `--f1` parameters, and optional v3 Pre-Shared Keys (PSKs).
2. **Acoustic Air Channel (`Untrusted Physical Medium`):** Open air between speaker and microphone. Any nearby source can inject noise, replay prior audio recordings, spoof unauthenticated v1/v2 frames, or emit ultrasonic tones in non-SonicShield FSK formats. Because frames contain zero in-band band/frequency negotiation metadata, untrusted audio cannot coerce a receiver into retuning to arbitrary frequencies.
3. **Local Web Plane (`Loopback 127.0.0.1:8765`, Optional `[web]` Extra):** Local FastAPI + WebSocket server intended strictly for local loopback presentation UI access (`POST /api/profile`, `/api/tx`, `/api/check` accept band/frequency JSON payloads verified by Pydantic v2 `@model_validator` before DSP execution). Assumes local multi-user workstations or untrusted local scripts may probe `127.0.0.1`, or an operator may mistakenly override `--host`.
4. **External Integration Boundary (`Disabled by Default`):** Local-only JSONL alert file or explicit opt-in webhook URL (`--webhook`), plus offline WAV uploads (`<= 10 MiB`). No cloud API, analytics endpoint, or automatic update check exists at runtime.

---

## 2. Primary Assets

- **Pre-Shared Authentication Key (PSK):** HMAC-SHA256 signing/verification secret for v3 frames.
- **Anti-Replay Monotonic Counter (`ReplayGuard`):** Ensures captured v3 audio recordings cannot be replayed indefinitely inside a session.
- **Host Filesystem & Terminal Integrity:** Integrity of terminal ANSI rendering, local log files, WAV inputs, and user TOML configuration.
- **Local Machine Confidentiality & Compute Availability:** Preventing accidental network exposure, memory exhaustion (`CWE-770`), or code execution (`CWE-78`/`CWE-502`).

---

## 3. STRIDE Threat Analysis & Controls

| Category | Asset / Component | Threat Scenario | Implemented Mitigation | Residual Risk / Operational Control |
|---|---|---|---|---|
| **Spoofing** | Acoustic Channel (`v1`/`v2`) | Attacker plays crafted audio matching `1.8/2.6 kHz` or `16.2/17.2 kHz` to display fake messages on projector | Optional `v3` frame format (`--key-file` / `SONICSHIELD_PSK`) authenticates payloads with HMAC-SHA256 truncated tag (`V3_TAG_LEN = 8`); receiver marks missing/bad HMAC as `UNVERIFIED` | `v1` and `v2` intentionally remain unauthenticated for backward compatibility and classroom baseline demos |
| **Spoofing** | Acoustic Channel (`v3` Replay) | Attacker records legitimate `v3` audio and replays it later | Big-endian uint32 counter checked via constant-time `hmac.compare_digest` + `ReplayGuard`; duplicates flagged as `REPLAY` in HUD & alerts | Counter state is session-scoped in memory unless persisted externally; restart resets baseline to `1` |
| **Tampering** | Terminal HUD / Web UI / JSONL | Hostile sender embeds ANSI escape sequences (`ESC [2J`), HTML tags, or newlines in decoded payload | `printable_text()` strips C0/DEL/ANSI escape sequences before HUD display or logging; React renders plain text nodes (`React.createElement`) without `dangerouslySetInnerHTML`; CSP forbids inline scripts (`script-src 'self'`) | Downstream custom scripts ingesting raw JSONL should escape terminal sequences if re-printing raw strings |
| **Tampering** | Uploaded or CLI WAV Input | Crafted RIFF header declares massive `nframes` or invalid sample format | `web/app.py` caps uploads at `10 MiB` before full parse; `web/service.py` & `core/modem.py:read_wav` validate `1..8` channels, `8000..192000` Hz, `<= 600s` duration before reading frames | Very large valid 600s WAVs still decode synchronously on host CPU |
| **Tampering / DoS** | Custom Band & `f0`/`f1` Input Surface (`CLI`, `TOML`, `ENV`, `Web JSON`) | User, script, or local client supplies `NaN`/`Inf`, negative/zero Hz, aliasing `>= 0.45 * fs`, sub-resolution tone spacing, or ambiguous `--band` + `--f0/--f1` mixing | Single registry `core/bands.py:resolve_band` enforces `[500, 22500]` Hz, `f0 != f1`, `< 0.45 * fs`, `sep >= max(160, ceil(9000/bit_ms))` Hz; `config.py` validates finite floats & rejects ambiguous overrides; Web API validates via Pydantic v2 `@model_validator` returning `HTTP 422`; Semgrep `sonicshield-bypass-band-registry` blocks direct `FrequencyMode(...)` bypassing `resolve_band` | Custom pairs near `> 18 kHz` depend on host hardware response (non-fatal rolloff warnings emitted) |
| **Repudiation** | Operator Actions / IDS Alerts | Ambiguity over whether alert was local TX vs physical rogue signal, or hidden ultrasonic TX | Transmit is strictly explicit user-triggered with visible HUD/log entry (`TRANSMITTING band=...` on CLI & persistent `TX ACTIVE` banner on TUI/Web, never silent for ultrasonic); IDS alerts log ISO-8601 timestamps, detected band, `f0`/`f1`, SNR dB, source (`generic_fsk` vs `protocol_decode`), and `auth_status` | Local timestamps depend on host OS clock |
| **Information Disclosure** | PSK Secret & User Config | Another OS user reads config file or inspects `/proc/<pid>/cmdline` for `--key` | `save_config` enforces `0o600` POSIX permissions; `resolve_auth_key` warns if `--key` is used on CLI or `--key-file` is readable by group/others; keys are never serialized into config TOML or diagnostics | Operators using shared terminals must still avoid passing secrets on CLI argv and prefer `--key-file` with `chmod 600` |
| **Information Disclosure** | Local Web Service (`airgap web`) | Operator binds `--host 0.0.0.0` exposing microphone spectrum / message history to LAN | Defaults strictly to `127.0.0.1` with explicit warning log if non-loopback host is requested; zero wildcard CORS (`allow_origins=["*"]`) | Because the local dashboard has no login layer, binding to LAN IP exposes live UI to LAN peers |
| **Denial of Service** | DSP Demodulator & Assembler | Continuous noise spikes, `NaN`/`Inf` samples, `LEN=255` bursts, or `msg_id` multi-frame flood | `StreamDemodulator.feed` & `AcousticMonitor.feed` sanitize non-finite values; `_consume_locked_bit` caps frame bit buffers at `4096` bits; `MessageAssembler` enforces bounded LRU (`max_active=16`) | Continuous high-amplitude acoustic jamming can saturate SNR and block real decoding until signal clears |
| **Elevation / RCE** | Subprocess Audio & Deserialization | Crafted device `--source` injects shell metacharacters, or malicious payload triggers `eval`/`pickle` | All subprocess invocations (`pw-play`, `paplay`, `aplay`, `parecord`, `pw-record`, `arecord`, `pactl`) pass fixed argument lists with `shell=False`; zero `eval`, `exec`, `pickle`, `marshal`, or `yaml.load`; enforced by Semgrep & AST CI tests | Host audio tool vulnerabilities outside SonicShield Lab remain dependent on OS packages |
