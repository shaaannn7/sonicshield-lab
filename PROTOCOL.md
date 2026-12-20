# SonicShield Lab — Acoustic FSK Protocol Specification (`v1`, `v2`, `v2-MF`, `v3`)

Status: Authoritative Phase 2 Wire Protocol & Reliability Contract  
Applies to: `sonicshield-lab >= 0.2.0` (`airgap` CLI and compatibility tools)

---

## 1. Physical Layer & Timing Model

### Modulation & Waveform
- **Scheme:** Continuous-phase binary Audio Frequency-Shift Keying (2-FSK) at MSB-first bit order within each byte.
- **Bit mapping:** Bit `0` transmits frequency $f_0$; bit `1` transmits frequency $f_1$.
- **Inter-bit transitions:** Smooth raised-cosine frequency glide across $\min(\lfloor N_{\text{bit}} / 4 \rfloor, \max(1, \text{round}(0.003 f_s)))$ samples ($\approx 3\text{ ms}$) at bit boundaries to eliminate spectral splatter and speaker clicks.
- **Carrier envelope:** 20 ms raised-cosine fade-in on the `warmup_ms` carrier pre-charge (default `400 ms` at $f_0$), 20 ms raised-cosine fade-out at frame completion, plus `tail_ms` zero guard padding (default `120 ms`).

### Timing & FFT Grid (`STEPS_PER_BIT = 10`)
Given sample rate $f_s$ (default `48000` Hz, supported `8000..192000` Hz) and bit period $T_b \in [20, 500]\text{ ms}$:

$$
\text{raw\_bit} = \max(100, \text{round}(f_s \cdot T_b / 1000))
$$
$$
\text{step\_samples} = \max(10, \text{round}(\text{raw\_bit} / 10)), \quad
\text{bit\_samples} = 10 \cdot \text{step\_samples}, \quad
\text{win\_samples} = \max(4 \cdot \text{step\_samples}, \text{round}(0.6 \cdot \text{bit\_samples}))
$$

### Frequency Plans (`MODE_PRESETS`)
| Band ID | Human Label | $f_0$ (`0` bit) | $f_1$ (`1` bit) | Minimum $f_s$ Constraint | Operational Role |
|---|---|---:|---:|---|---|
| `audible` | Audible Modem (1.8 / 2.6 kHz) | `1800 Hz` | `2600 Hz` | `>= 8000 Hz` | Primary noisy-hall / speaker-safe demo band |
| `high` | High-Freq Stage (16.2 / 17.2 kHz) | `16200 Hz` | `17200 Hz` | `>= 40000 Hz` | High-band stage demo (most adult listeners cannot hear `17.2 kHz`) |
| `custom` | User override `--f0` / `--f1` | `>= 250 Hz` sep. | $< 0.47 f_s$ | Nyquist margin | Custom RF/DSP classroom experiments |

---

## 2. Synchronization & Frame Version Multiplexing

Every frame begins with the exact 3-byte sync header (`24 bits`), transmitted MSB first:

| Field | Bytes | Purpose |
|---|---:|---|
| `SYNC_PREAMBLE` | `0xAA 0xAA` | Alternating `10101010` square-pattern training tones allowing per-band $f_1/f_0$ amplitude tilt equalization (`[0.35, 3.0]`) and 10x sub-bit phase selection |
| `SYNC_SFD` | `1 byte` | Start-of-Frame Delimiter identifying the frame version |

### Start-of-Frame Delimiter Codebook (Minimum Mutual Hamming Distance = 4 Bits)
| Frame Type | SFD Hex | Binary | Mutual Distances | Description |
|---|---|---|---:|---|
| **v1** | `0xD5` | `1101_0101` | vs v2: `8`, vs v3: `4`, vs v2-MF: `4` | Legacy lightweight plain frame (`CRC-8`), preserved forever |
| **v2** | `0x2A` | `0010_1010` | vs v1: `8`, vs v3: `4`, vs v2-MF: `4` | Error-corrected single frame (`RS + CRC-16`) |
| **v2-MF** | `0xB3` | `1011_0011` | vs v1: `4`, vs v2: `4`, vs v3: `8` | Unkeyed multi-frame FEC chunk (`RS + CRC-16` per chunk + `msg_crc16`) |
| **v3** | `0x4C` | `0100_1100` | vs v1: `4`, vs v2: `4`, vs v2-MF: `8` | Authenticated & anti-replay FEC frame (`RS + CRC-16 + HMAC-SHA256[:8]`) |

All four SFD delimiters differ from one another in **at least 4 bits** and are simultaneously monitored by `StreamDemodulator`.

---

## 3. Error Correction & Integrity Primitives

- **CRC-8 (`v1`):** Polynomial `0x07`, initial `0x00`, no final XOR. Computed over `[LEN] || payload`.
- **CRC-16/CCITT-FALSE (`v2`, `v2-MF`, `v3`):** Polynomial `0x1021`, initial `0xFFFF`, no final XOR. Test vector: `crc16_ccitt(b"123456789") == 0x29B1`.
- **Reed-Solomon over $\text{GF}(2^8)$ (`v2`, `v2-MF`, `v3`):**
  - Primitive polynomial `0x11D`, consecutive roots $\alpha^0 \dots \alpha^{n_{\text{sym}}-1}$.
  - Protected **Length Header**: `RS(3, 1)` (`FEC_HEADER_PARITY = 2`), encoding `[len_byte]` into 3 bytes (corrects any 1 corrupted header byte). Valid decoded length range: `1..FEC_MAX_PAYLOAD` (`202` bytes).
  - Protected **Body Parity Count**: $n_{\text{par}}(L) = \max(6, \lfloor (L + 5) / 4 \rfloor)$ parity bytes appended to `data[L] || CRC-16[2B]`. Corrects up to $\lfloor n_{\text{par}} / 2 \rfloor$ byte errors ($\ge 3$ corrupted bytes minimum).

---

## 4. Frame Layouts & Size Limits

### 4.1 Frame Type v1 (`SFD = 0xD5`) — Forever Backward Compatible
```text
+------------+--------+--------+------------------+-----------+
| PRE [2B]   | SFD    | LEN    | PAYLOAD [1..255B]| CRC-8 [1B]|
| AA AA      | D5     | 01..FF | UTF-8 bytes      | crc8(...) |
+------------+--------+--------+------------------+-----------+
```
- **Max payload:** `255` bytes (recommended interactive chunk size `<= 240` bytes).

### 4.2 Frame Type v2 (`SFD2 = 0x2A`) — Forward Error Corrected
```text
+----------+-------+---------------+------------------------------+
| PRE [2B] | SFD2  | RS_HDR [3B]   | RS_BODY [L + 2 + par(L)]     |
| AA AA    | 2A    | RS(LEN, 2)    | RS(PAYLOAD[L] || CRC16, par) |
+----------+-------+---------------+------------------------------+
```
- **Length range:** $L \in [1, 202]$ bytes (`FEC_MAX_PAYLOAD = 202`, because $202 + 2 + 51 = 255$).

### 4.3 Frame Type v2-MF (`SFD_MF = 0xB3`) — Unkeyed Multi-Frame Chunk
Used for messages spanning multiple frames when FEC is active and no authentication key is supplied:
```text
RS_HDR encodes INNER_LEN = 6 + len(chunk_payload)   (max INNER_LEN = 202 -> max chunk_payload = 196B)

INNER_BODY:
+-------------+---------------+-----------------+----------------+--------------------+
| msg_id [2B] | chunk_idx [1B]| chunk_total [1B]| msg_crc16 [2B] | chunk_payload [LB] |
| uint16 BE   | 0..total-1    | 2..255          | CRC-16(full)   | UTF-8 chunk bytes  |
+-------------+---------------+-----------------+----------------+--------------------+

Wire: AA AA B3 | RS(INNER_LEN, 2) | RS(INNER_BODY || CRC16(INNER_BODY), par(INNER_LEN))
```
- Every chunk is independently Reed-Solomon error-corrected (`RS_BODY`) and `CRC-16` verified before entering the receiver's bounded reassembly buffer (`max 16` concurrent incomplete messages to bound memory).
- When all indices `0 .. chunk_total - 1` arrive for `(mode, msg_id)`, segments are concatenated and verified against `msg_crc16 == crc16_ccitt(reassembled)`.

### 4.4 Frame Type v3 (`SFD3 = 0x4C`) — Authenticated & Anti-Replay Frame
Designed explicitly for red/blue training and defensive lab verification of **spoofing** and **audio replay** risks over physical air gaps.

```text
Wire: AA AA 4C | RS(INNER_LEN, 2) | RS(INNER_BODY || CRC16(INNER_BODY), par(INNER_LEN))

INNER_BODY (single-frame, flags & 0x01 == 0):
+------------+--------------+------------------+--------------+
| flags [1B] | counter [4B] | payload [1..189B]| hmac_tag [8B]|
| 0x00       | uint32 BE    | UTF-8 bytes      | HMAC[:8]     |
+------------+--------------+------------------+--------------+

INNER_BODY (multi-frame, flags & 0x01 == 1):
+------------+--------------+-------------+-------------+---------------+---------------+------------------+--------------+
| flags [1B] | counter [4B] | msg_id [2B] | chunk_idx   | chunk_total   | msg_crc16 [2B]| chunk_payload    | hmac_tag [8B]|
| 0x01       | uint32 BE    | uint16 BE   | [1B]        | [1B]          | uint16 BE     | [1..183B]        | HMAC[:8]     |
+------------+--------------+-------------+-------------+---------------+---------------+------------------+--------------+
```
- **Reserved flag bits (`0xFE`):** Must be `0` in `v3`. Non-zero reserved flags are rejected.
- **HMAC-SHA256 Input Construction:**
  ```text
  mac_input = b"SONICSHIELD-V3\x00" + bytes([3, flags]) + counter_be4 + optional_mf_header_6 + payload_bytes
  hmac_tag  = HMAC_SHA256(key=psk_bytes, msg=mac_input)[:8]
  ```
- **Key Management Rules:**
  - PSK MUST be supplied by the user (`--key`, `--key-file`, or `SONICSHIELD_PSK`). No default or hard-coded fallback key exists anywhere in the package or repository.
  - Verification always uses constant-time `hmac.compare_digest`.
- **Anti-Replay & Spoofing Semantics (HUD Statuses):**
  1. `UNVERIFIED`: No key was loaded on the receiver, **or** `hmac.compare_digest` failed (attacker forged/altered frame or wrong key). **Crucial invariant:** `ReplayGuard` state MUST NOT advance on `UNVERIFIED` frames so unauthenticated blasts cannot desynchronize future legitimate counters.
  2. `REPLAY`: HMAC tag is valid under the configured key, **but** `counter <= highest_accepted_counter` (an attacker recorded an earlier genuine transmission and replayed the audio). Frame payload is blocked from accepted execution/reassembly.
  3. `AUTHENTIC`: HMAC tag is valid **and** `counter > highest_accepted_counter`. Receiver advances `highest_accepted_counter = counter`.
- **Defensive Teaching Context:** Without cryptographic framing (`v1`/`v2`), any person with a phone speaker can spoof commands or record-and-replay an authorization phrase over the room PA. Showing `UNVERIFIED` when tampered/forged and `REPLAY` when replaying a valid recording makes cryptographic authentication vs replay defense visually concrete for students and security teams.

---

## 5. Adaptive Operational Profiles (`--profile`)

Profiles bundle verified baud rates and FEC choices across TX, RX, Pregen, and Sweep tools:

| Profile | Bit Period | Baud Rate | Frame Integrity | 40-Byte Single Frame Airtime (`48 kHz`) | Seed `2026` Hard Sweep (`high` / `audible`) | Undetected CRC Collisions (`false_ok`) | Intended Venue |
|---|---:|---:|---|---:|---:|---:|---|
| `fast` | `30 ms` | `33.3 bps` | `v1` (`CRC-8`) | `11.32 s` | `54.7%` (`93/170`) / `41.8%` (`71/170`) | `1` *(at `-15 dB` white noise)* | Quiet desk / classroom `< 2 m` |
| `standard` | `50 ms` | `20.0 bps` | `v2` (`RS ~25% + CRC-16`) | `24.12 s` | `77.6%` (`132/170`) / `74.7%` (`127/170`) | `0` | Default stage demo (`1–3 m`) |
| `robust` | `100 ms` | `10.0 bps` | `v2` (`RS ~25% + CRC-16`) | `47.72 s` | `88.8%` (`151/170`) / `88.8%` (`151/170`) | `0` | Echoey gymnasiums, dropouts, noisy crowds |

### Benchmark Regression Thresholds (`sweep --seed 2026 --trials 10 --hard`)
Measured in simulation (`48 kHz`, payload `b"SANTA_KEY_2026"`, 17 harsh acoustic stress scenarios including `-18 dB` noise, `RT60 <= 1.2s` hall reverb, `-12 dB` chatter, `3/s` claps, `+/-12 dB` AGC pumping, and `60/150 ms` complete dropouts; enforced via `airgap sweep --check-thresholds benchmarks/thresholds.json` and `.github/workflows/benchmark.yml`):

| Key Observation | `fast` (`v1`, 30ms) | `standard` (`v2`, 50ms) | `robust` (`v2`, 100ms) |
|---|---:|---:|---:|
| `white noise SNR -15 dB` (`high` / `audible`) | `20%` / `0%` | `100%` / `100%` | `100%` / `100%` |
| `one 150 ms dropout mid-frame` (`high` / `audible`) | `10%` / `0%` | `100%` / `100%` | `100%` / `100%` |
| `hall reverb RT60 0.4s` (`high` / `audible`) | `40%` / `40%` | `80%` / `100%` | `100%` / `100%` |
| `hall reverb RT60 0.8s +6 dB` (`high` / `audible`) | `0%` / `0%` | `10%` / `30%` | `60%` / `90%` |
| **CI Regression Floors (`min_rate` high / audible)** | `0.50` / `0.38` | `0.72` / `0.70` | `0.84` / `0.84` |

Notice empirically why `v2`/`v3` frames pair `Reed-Solomon` with `CRC-16`: under `-15 dB` harsh noise, `v1`'s 8-bit CRC had `1` random collision (`false_ok = 1`, theoretical false-accept rate $\approx 1/256$ on severely corrupted candidate headers), whereas `standard` and `robust` recorded **`0` undetected corrupted frames** across `680` harsh simulated trials combined. Real hardware (speakers, microphones, rooms) must still be verified locally via `airgap tx --calibrate` + `airgap check`.

---

## 6. Worked Byte-Level Test Vectors (Verified in Test Suite)

### Vector 1 — `v1` Plain Frame (`b"SANTA"`)
- Payload: `b"SANTA"` -> `53 41 4E 54 41` (`LEN = 0x05`)
- `CRC-8(05 53 41 4E 54 41)` = `0x6E`
- Wire bytes (`80 bits`):  
  `AA AA D5 05 53 41 4E 54 41 6E`

### Vector 2 — `v2` Single-Frame FEC (`b"OK"`)
- Payload: `b"OK"` -> `4F 4B` (`LEN = 0x02`)
- `RS_HDR = rs_encode(b"\x02", 2)` -> `02 06 04`
- `crc16_ccitt(b"OK")` = `0xF952`
- `fec_parity_len(2) = 6` -> `RS_BODY = rs_encode(4F 4B F9 52, 6)` = `4F 4B F9 52 2D 7B 48 07 0D BB`
- Wire bytes (`16 bytes = 128 bits`):  
  `AA AA 2A 02 06 04 4F 4B F9 52 2D 7B 48 07 0D BB`

### Vector 3 — `v3` Authenticated Single Frame (`b"AUTH_OK"`, PSK `b"classroom-demo-key"`, `counter = 7`)
- `flags = 0x00`, `counter = 00 00 00 07`, `payload = 41 55 54 48 5F 4F 4B`
- `mac_input = b"SONICSHIELD-V3\x00\x03\x00\x00\x00\x00\x07AUTH_OK"`
- `hmac_tag = HMAC_SHA256(b"classroom-demo-key", mac_input)[:8]` = `71 14 4D 29 6E 1D E0 BB`
- `INNER_BODY` (`20 bytes = 0x14`): `00 00 00 00 07 41 55 54 48 5F 4F 4B 71 14 4D 29 6E 1D E0 BB`
- `RS_HDR = rs_encode(b"\x14", 2)` = `14 3C 28`
- `crc16_ccitt(INNER_BODY)` = `0x622C`, `fec_parity_len(20) = 6`
- Wire bytes (`34 bytes = 272 bits`):  
  `AA AA 4C 14 3C 28 00 00 00 00 07 41 55 54 48 5F 4F 4B 71 14 4D 29 6E 1D E0 BB 62 2C BD 35 67 04 45 9D`

### Vector 4 — `v2-MF` Multi-Frame Chunk 0 of 2 (`full_msg = b"HELLO_WORLD!"`, `chunk = b"HELLO_"`, `msg_id = 0x1234`)
- `msg_crc16 = crc16_ccitt(b"HELLO_WORLD!")` = `0x769B`
- `INNER_BODY` (`12 bytes = 0x0C`): `12 34 00 02 76 9B 48 45 4C 4C 4F 5F`
- `RS_HDR = rs_encode(b"\x0C", 2)` = `0C 14 18`
- `crc16_ccitt(INNER_BODY)` = `0x90A9`, `fec_parity_len(12) = 6`
- Wire bytes (`26 bytes = 208 bits`):  
  `AA AA B3 0C 14 18 12 34 00 02 76 9B 48 45 4C 4C 4F 5F 90 A9 F1 A7 FA 82 DD 1E`
