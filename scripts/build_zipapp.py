#!/usr/bin/env python3
"""Build a single-file offline zipapp (``dist/sonicshield-lab-<version>.pyz``)."""

from __future__ import annotations

import shutil
import sys
import tempfile
import zipapp
from pathlib import Path


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    src_pkg = root / "src" / "sonicshield_lab"
    sys.path.insert(0, str(root / "src"))
    from sonicshield_lab import __version__

    dist_dir = root / "dist"
    dist_dir.mkdir(parents=True, exist_ok=True)
    out_pyz = dist_dir / f"sonicshield-lab-{__version__}.pyz"

    with tempfile.TemporaryDirectory() as tmp:
        stage = Path(tmp) / "stage"
        stage.mkdir()
        shutil.copytree(src_pkg, stage / "sonicshield_lab")
        zipapp.create_archive(
            stage,
            target=out_pyz,
            interpreter="/usr/bin/env python3",
            main="sonicshield_lab.cli:main",
            compressed=True,
        )
    print(f"Built offline zipapp: {out_pyz} ({out_pyz.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
