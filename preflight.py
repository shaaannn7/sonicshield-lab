#!/usr/bin/env python3
"""Backward-compatible root script wrapper for ``sonicshield_lab.tools.preflight``."""

from __future__ import annotations

from pathlib import Path
import sys

_SRC = Path(__file__).resolve().parent / "src"
if _SRC.is_dir() and str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from sonicshield_lab.tools.preflight import (  # noqa: E402, F401
    PreflightCheck,
    format_preflight_report,
    main,
    run_preflight_checks,
)

if __name__ == "__main__":
    raise SystemExit(main())
