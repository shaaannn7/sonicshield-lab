# Third-Party Notices & Attributions

**SonicShield Lab** builds on the following open-source projects and standards. Only `NumPy` is required for the core package; all other components are optional extras or development/evaluation tools.

## Required Core Runtime Dependency
- **NumPy** (`numpy`) — *BSD 3-Clause License*  
  Array FFT and numerical signal processing (`https://numpy.org`).

## Optional Audio Extra (`pip install "sonicshield-lab[audio]"`)
- **python-sounddevice** (`sounddevice`) — *MIT License*  
  Cross-platform Python bindings for PortAudio (`https://python-sounddevice.readthedocs.io`).
- **PortAudio** (bundled binary in wheel / system library) — *MIT License*  
  Cross-platform audio I/O (`https://www.portaudio.com`).

## Optional Python < 3.11 Runtime Extra (`tomli`, auto-selected only below Python 3.11)
- **tomli** — *MIT License* (`python_version < "3.11"` compatibility for TOML reading; Python 3.11+ uses stdlib `tomllib`).

## Linux System Audio Utilities (Invoked via subprocess if installed on OS `PATH`)
- **PipeWire (`pw-play`, `pw-record`, `wpctl`)** — *MIT License*
- **PulseAudio (`paplay`, `parecord`, `pactl`)** — *LGPL-2.1-or-later*
- **ALSA Utilities (`aplay`, `arecord`)** — *GPL-2.0-or-later*

## Optional Web Dashboard (`pip install "sonicshield-lab[web]"`)
- **FastAPI** — *MIT License* (`https://fastapi.tiangolo.com`)
- **Uvicorn** — *BSD 3-Clause License* (`https://www.uvicorn.org`)
- **React & ReactDOM (`v18.3.1`, bundled locally under `sonicshield_lab/web/static/`)** — *MIT License*  
  Copyright (c) Meta Platforms, Inc. and affiliates. (`https://react.dev`)

## Optional Evaluation & Dev Dependencies (Not Required by Core)
- **Matplotlib** (*PSF / BSD-compatible*) — Optional evaluation plotting (`[eval]`).
- **pytest**, **hypothesis**, **ruff**, **mypy**, **semgrep** — Development & verification toolchain only.
