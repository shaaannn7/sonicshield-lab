# Contributing to SonicShield Lab

Thank you for contributing to safe cyber-safety education and acoustic defense tooling!

## Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[audio,web,eval,dev]"
```

## Non-Negotiable Architecture Rules
1. **Backward Compatibility:** `v1` on-air framing (`0xAA 0xAA 0xD5`, `LEN`, payload, `CRC-8`) must continue decoding without modification.
2. **Core Dependency Minimalism:** `src/sonicshield_lab/core/`, `cli/`, `tui/`, and `audio/` default paths must remain runnable with `stdlib + numpy` (and `tomli` on Python 3.10) only. Optional dependencies (`sounddevice`, `fastapi`, `uvicorn`, `matplotlib`) must remain lazily isolated behind extras.
3. **Offline First:** Zero telemetry, zero external runtime CDNs, and zero automatic network calls.
4. **Defensive & Educational Positioning:** Contributions adding hidden persistence, unprompted transmission, stealth bypasses, or exploitative tooling will be rejected per [docs/ETHICS_AND_ACCEPTABLE_USE.md](docs/ETHICS_AND_ACCEPTABLE_USE.md).

## Quality & Security Checks Before Opening a PR

Run every gate cleanly:
```bash
ruff check src/ tests/ scripts/ fsk_modem.py
mypy src/
pytest -v tests test_fsk_modem.py
python scripts/generate_cli_docs.py --check
airgap sweep --seed 2026 --trials 10 --hard --profile standard --check-thresholds benchmarks/thresholds.json
```
If CLI arguments change, regenerate `docs/CLI_REFERENCE.md` via `python scripts/generate_cli_docs.py`.
