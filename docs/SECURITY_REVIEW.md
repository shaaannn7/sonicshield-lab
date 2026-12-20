# Security Review & Hardening Report (Phases 1–5)

## 1. Review Scope
Differential security review, static analysis, dependency supply-chain evaluation, and fuzz testing covering all components introduced or modified across Phases 1–4 (`core/`, `audio/`, `cli/`, `tools/`, `web/`, `config.py`, `scripts/`).

---

## 2. Static Analysis & Custom Semgrep Rule Set
Five single-rule Semgrep definitions with positive (`# ruleid:`) and negative (`# ok:`) unit tests were maintained under `security/semgrep/`:
- `no-shell-subprocess.yaml` (`CWE-78`): `shell=True`, `os.system`, `os.popen`
- `unsafe-deserialization.yaml` (`CWE-502`): `pickle`, `marshal`, `yaml.load`, `eval`, `exec`
- `insecure-tempfile-mktemp.yaml` (`CWE-377`): `tempfile.mktemp`, hardcoded `/tmp/` writes
- `unsafe-network-defaults.yaml` (`CWE-1188`): `uvicorn.run(..., host="0.0.0.0")`, wildcard `CORSMiddleware(allow_origins=["*"])`, `urllib.request.urlopen`
- `bypass-band-registry.yaml` (`CWE-20`, added in `0.3.0`): forbids direct `FrequencyMode(...)` construction outside `core/bands.py` so custom/user-supplied `f0`/`f1` always pass Nyquist, finite, range, and separation validation.

Verification runs observed on workspace:
- `semgrep --disable-version-check --test security/semgrep/` -> **5/5 rule tests passed**.
- `semgrep --disable-version-check --no-git-ignore --config security/semgrep/ src/ scripts/ fsk_modem.py airgap_tx.py airgap_rx.py` -> **0 findings**.
- Complementary AST invariant test (`test_source_ast_security_invariants` in `tests/test_fuzz_and_hardening.py`) runs in standard `pytest` CI even without `semgrep` installed.

---

## 3. Genuine Findings Fixed & Verified

1. **[MEDIUM / CWE-770] Unbounded WAV header allocation in `core/modem.py:read_wav`**
   - **Root Cause:** `wf.readframes(wf.getnframes())` trusted the RIFF `nframes` header field without bounds checks, allowing a tiny crafted WAV file declaring billions of frames to attempt multi-gigabyte memory allocation before downstream validation.
   - **Fix:** Validated `1 <= channels <= 8`, `sampwidth == 2`, `8000 <= sample_rate <= 192000`, and `0 <= nframes <= sample_rate * 600` before `wf.readframes(...)`.
   - **Regression Test:** `test_read_wav_rejects_crafted_oversized_or_malformed_headers`.

2. **[MEDIUM / CWE-20 & CWE-400] Non-finite sample handling & locked bit-buffer upper bound in `core/modem.py`**
   - **Root Cause:** `StreamDemodulator.feed` passed `NaN`/`Inf` floats straight into FFT/Goertzel scoring, and `BandDemodulator._consume_locked_bit` lacked an unconditional upper safety cap against corrupt internal frame states.
   - **Fix:** Added finite-value sanitization (`np.nan_to_num`) on incoming samples and enforced an explicit `4096`-bit hard ceiling resetting demodulator state safely.
   - **Regression Tests:** `test_demodulator_and_monitor_survive_nan_inf_clipped_and_random_noise`, `test_fuzz_demodulator_bit_level_and_bounded_memory`.

3. **[LOW / CWE-732] Default POSIX permissions on saved TOML configuration (`config.py:save_config`)**
   - **Root Cause:** `Path.write_text` relied on process umask (`0o644` typically), leaving user config files readable by other local OS users.
   - **Fix:** Enforced `os.chmod(target, 0o600)` on non-Windows platforms.
   - **Regression Test:** `test_config_file_permissions_and_key_exposure_warnings`.

4. **[LOW / CWE-214] CLI PSK argument and file permission hygiene (`cli/common.py:resolve_auth_key`)**
   - **Fix:** Added explicit `WARNING` logs whenever `--key` exposes a PSK via process arguments or when a `--key-file` has group/world permissions (`mode & 0o077`).
   - **Regression Test:** `test_config_file_permissions_and_key_exposure_warnings`.

5. **[LOW] WebSocket subscriber queue depth (`web/service.py:subscribe`)**
   - **Fix:** Expanded bounded per-client queue capacity from `48` to `256` frames so sustained offline simulation bursts deliver final `frame_ok` events cleanly without overflowing telemetry buffers, while retaining strict bounded memory.

---

## 4. False-Positive Triage (`fp-check`)

| Suspected Pattern | Component | Verdict | Evidence |
|---|---|---|---|
| `subprocess.Popen` command construction | `audio/backends.py` | **False Positive** | Executable path resolved via `shutil.which`, explicit argv list with `shell=False`, no user string reaches a shell interpreter; `--source` passes as single literal argument. |
| Outbound HTTP client `HTTPConnection` / `HTTPSConnection` | `cli/monitor.py` | **False Positive (Default-Safe)** | Webhook feature is disabled unless `--webhook` is set; `validate_webhook_url` enforces `http`/`https` and loopback-only (`localhost`, `127.0.0.1`, `::1`, `*.localhost`) unless `--allow-remote-webhook` is explicitly supplied. |
| Dynamic `UploadFile` handling | `web/app.py` | **False Positive** | Reads at most `MAX_WAV_UPLOAD_BYTES + 1` (`10 MiB + 1`), parses in-memory via `wave.open` without writing temp files from user filenames or accepting paths. |
| Arbitrary path execution via `airgap web` | `web/app.py` | **False Positive** | Static route serves a strict 4-key allowlist via `importlib.resources`; demo endpoint accepts only `Literal["audible_demo", "high_fec_demo", "attack_sim"]`. |

---

## 5. Supply-Chain & Dependency Risk Summary

| Component | Version / Bound | Role | License | Risk Assessment & Controls |
|---|---|---|---|---|
| `numpy` | `>=1.24,<3.0` (tested `2.4.6`) | Core DSP & FFT | BSD-3-Clause | Mature NumFOCUS org-backed core package; only required core runtime dep on Python 3.11+. |
| `tomli` | `>=2.0,<3.0` | Python 3.10 TOML parser | MIT | Stdlib replacement only below 3.11; well-known maintainer, zero native extensions. |
| `sounddevice` | `>=0.4.6,<1.0` | `[audio]` optional extra | MIT | PortAudio CFFI wrapper; isolated cleanly behind optional extra (`core` does not install it). |
| `fastapi`, `uvicorn`, `starlette`, `pydantic`, `python-multipart`, `websockets` | Tight `<next_major` bounds | `[web]` optional extra | MIT / BSD-3 / Apache-2.0 | Standard async Python web stack; isolated cleanly behind `[web]`, loopback-bound by default. Notice `python-multipart` (`0.0.34`) handles bounded upload parsing. |
| `react`, `react-dom` (UMD) | `18.3.1` | Bundled static UI | MIT | Vendored offline from Meta Platforms release (`SHA-256` recorded in `sbom.cdx.json`) so runtime never calls public CDNs. |
| `matplotlib` | `>=3.7,<4.0` (tested `3.10.9`) | `[eval]` plotting tool | PSF-2.0 / BSD | Optional benchmark report generation only; never imported at runtime by core/CLI/web. |

*Honest Verification Limitation:* Live online vulnerability database queries (such as `pip-audit` against PyPI/OSV) require network access and were NOT executed during this offline security review. Always run `pip-audit` in CI on tagged releases.

---

## 6. Fuzz Testing Evidence
Run via `.venv/bin/python -m pytest -v tests/test_fuzz_and_hardening.py` (`8 passed`):
- Non-finite (`NaN`, `+Inf`, `-Inf`), rail-to-rail clipped waveforms, and Gaussian noise bursts across `StreamDemodulator`, `AcousticMonitor`, and `DashboardEngine`.
- Random 512-bit locked demodulator streams across v1, v2, v2-MF, and v3 envelopes (`120` randomized trials, memory growth `< 5 MiB` verified under `tracemalloc`).
- Crafted RS blocks, invalid metadata, v3 reserved-flag spoofing, multi-frame ID floods (`200` rogue `msg_id` entries bounded to `max_active=8`), ANSI escape stripping, and WAV allocation bombs.
