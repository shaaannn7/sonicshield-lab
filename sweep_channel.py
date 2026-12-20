#!/usr/bin/env python3
"""Backward-compatible wrapper over ``sonicshield_lab.tools.sweep``."""

from __future__ import annotations

from pathlib import Path
import sys

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from sonicshield_lab.tools.sweep import (  # noqa: E402, F401
    PAYLOAD,
    SR,
    build_hard_scenarios,
    build_scenarios,
    main,
    make_channel,
    one_trial,
    resample_linear,
)

if __name__ == "__main__":
    raise SystemExit(main())
