#!/usr/bin/env python3
"""Generate `docs/CLI_REFERENCE.md` deterministically from live argparse definitions."""

from __future__ import annotations

import contextlib
import io
import os
import sys
from pathlib import Path


def build_cli_reference(root: Path) -> str:
    sys.path.insert(0, str(root / "src"))
    old_cols = os.environ.get("COLUMNS")
    old_argv0 = sys.argv[0]
    os.environ["COLUMNS"] = "100"
    try:
        from sonicshield_lab import __version__
        from sonicshield_lab.cli import SUBCOMMANDS, main

        sections: list[str] = [
            f"# SonicShield Lab CLI Reference (`v{__version__}`)",
            "",
            "*Auto-generated from live `argparse` definitions via `scripts/generate_cli_docs.py`.*",
            "",
            "## Top-Level Entrypoint (`airgap`)",
            "",
            "| Subcommand | Purpose | Legacy Compatibility Alias |",
            "|---|---|---|",
        ]
        legacy_map = {
            "tx": "`python3 airgap_tx.py ...`",
            "rx": "`python3 airgap_rx.py ...`",
            "check": "`python3 airgap_rx.py --check ...`",
            "preflight": "`python3 preflight.py ...`",
            "pregen": "`python3 pregen.py ...`",
            "sweep": "`python3 sweep_channel.py ...`",
        }
        for name, desc in SUBCOMMANDS.items():
            alias = legacy_map.get(name, "—")
            sections.append(f"| [`airgap {name}`](#airgap-{name}) | {desc} | {alias} |")

        sections.extend(
            [
                "",
                "Global pre-subcommand options:",
                "- `airgap --version` — print installed version string and exit.",
                "- `airgap --config PATH <subcommand>` — load explicit TOML defaults.",
                "- `airgap --verbose <subcommand>` — enable structured DEBUG logs.",
                "",
            ]
        )

        # Render help text cleanly for top-level + every subcommand
        top_buf = io.StringIO()
        with contextlib.redirect_stdout(top_buf), contextlib.suppress(SystemExit):
            main(["--help"])
        sections.extend(["```text", top_buf.getvalue().strip(), "```", ""])

        for name, desc in SUBCOMMANDS.items():
            sections.append(f"## `airgap {name}`")
            sections.append("")
            sections.append(desc)
            sections.append("")
            if name == "check":
                sections.append("`airgap check [args...]` is an alias forwarding directly to `airgap rx --check [args...]`.")
                sections.append("")
                continue
            buf = io.StringIO()
            sys.argv[0] = f"airgap {name}"
            with contextlib.redirect_stdout(buf), contextlib.suppress(SystemExit):
                main([name, "--help"])
            sections.extend(["```text", buf.getvalue().strip(), "```", ""])
            if name == "tx":
                sections.extend(
                    [
                        "### Interactive Prompt Commands (`airgap tx` with no payload)",
                        "- `:band <name>` / `:audible` / `:mid` / `:ultrasonic` / `:high` — switch band (clears manual `--f0`/`--f1` overrides)",
                        "- `:fec on` / `:fec off` — toggle Reed-Solomon + CRC-16 frames (`v2`)",
                        "- `:cal` — emit two-tone calibration sweep for `airgap check`",
                        "- `:status` — print mode, baud rate, FEC, volume, last airtime estimate",
                        "- `:clear` — clear session transmission log and redraw panel",
                        "- `:help` / `:quit` — show commands / exit",
                        "",
                    ]
                )
        return "\n".join(sections)
    finally:
        sys.argv[0] = old_argv0
        if old_cols is None:
            os.environ.pop("COLUMNS", None)
        else:
            os.environ["COLUMNS"] = old_cols


def main_script() -> int:
    root = Path(__file__).resolve().parent.parent
    out = root / "docs" / "CLI_REFERENCE.md"
    content = build_cli_reference(root)
    if "--check" in sys.argv:
        existing = out.read_text(encoding="utf-8") if out.exists() else ""
        if existing != content:
            print("docs/CLI_REFERENCE.md is out of date; run python scripts/generate_cli_docs.py", file=sys.stderr)
            return 1
        print("docs/CLI_REFERENCE.md matches live argparse definitions.")
        return 0
    out.write_text(content, encoding="utf-8")
    print(f"Wrote {out} ({len(content)} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main_script())
