"""Unified ``airgap`` command-line interface for SonicShield Lab."""

from __future__ import annotations

import argparse
import sys

from sonicshield_lab import __version__

SUBCOMMANDS: dict[str, str] = {
    "tx": "Transmit words/sentences or calibration tones acoustically",
    "rx": "Launch the projector-ready receiver HUD / decoder",
    "monitor": "Scan audible & ultrasonic bands for suspicious FSK transmissions",
    "check": "Listen for calibration tones and grade per-band microphone link",
    "preflight": "Verify audio backends, hardware devices, config, and DSP loopback",
    "pregen": "Generate a ready-to-play offline WAV classroom/stage deck",
    "sweep": "Run Monte Carlo simulated channel reliability benchmarks",
    "web": "Launch the local-only FastAPI + React live web dashboard",
    "doctor": "Collect a redacted diagnostics support bundle (no keys or audio by default)",
}


def _build_top_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="airgap",
        description="SonicShield Lab — Educational & defensive acoustic air-gap signaling toolkit.",
        epilog="Run `airgap <command> --help` for full command options.",
    )
    parser.add_argument("--version", action="version", version=f"sonicshield-lab {__version__}")
    parser.add_argument("--config", type=str, default=None, help="Path to TOML configuration file")
    parser.add_argument("--verbose", action="store_true", help="Enable structured debug logging")
    parser.add_argument(
        "command",
        nargs="?",
        choices=sorted(SUBCOMMANDS.keys()),
        help="Subcommand to execute",
    )
    return parser


def _print_overview() -> None:
    print(f"SonicShield Lab v{__version__} (`airgap`)")
    print("Safe hands-on lab showing how sound can carry data, and how to detect/defend it.\n")
    print("Commands:")
    for cmd, desc in SUBCOMMANDS.items():
        print(f"  {cmd:<10}  {desc}")
    print("\nRun `airgap <command> --help` for command options.")


def main(argv: list[str] | None = None) -> int:
    """Dispatch ``airgap <subcommand>`` invocations."""
    raw_args = list(sys.argv[1:] if argv is None else argv)

    # Extract top-level options occurring BEFORE the subcommand without swallowing subcommand flags.
    pre_flags: list[str] = []
    idx = 0
    while idx < len(raw_args):
        tok = raw_args[idx]
        if tok in ("--version", "-h", "--help"):
            _build_top_parser().parse_args(raw_args[: idx + 1])
            return 0
        if tok == "--verbose":
            pre_flags.append(tok)
            idx += 1
            continue
        if tok == "--config" and idx + 1 < len(raw_args):
            pre_flags.extend([tok, raw_args[idx + 1]])
            idx += 2
            continue
        if tok.startswith("--config="):
            pre_flags.append(tok)
            idx += 1
            continue
        break

    if idx >= len(raw_args):
        _print_overview()
        return 0

    subcmd = raw_args[idx]
    rest = raw_args[idx + 1 :]
    if subcmd not in SUBCOMMANDS:
        print(f"error: unknown command {subcmd!r} (valid: {', '.join(SUBCOMMANDS)})", file=sys.stderr)
        return 2

    forwarded = rest + [f for f in pre_flags if f not in rest]
    if subcmd == "tx":
        from sonicshield_lab.cli import tx

        return tx.main(forwarded)
    if subcmd == "rx":
        from sonicshield_lab.cli import rx

        return rx.main(forwarded)
    if subcmd == "monitor":
        from sonicshield_lab.cli import monitor

        return monitor.main(forwarded)
    if subcmd == "check":
        from sonicshield_lab.cli import rx

        return rx.main(["--check", *forwarded])
    if subcmd == "web":
        from sonicshield_lab.cli import web

        return web.main(forwarded)
    if subcmd == "doctor":
        from sonicshield_lab.tools import doctor

        return doctor.main(forwarded)
    if subcmd == "preflight":
        from sonicshield_lab.tools import preflight

        return preflight.main(forwarded)
    if subcmd == "pregen":
        from sonicshield_lab.tools import pregen

        return pregen.main(forwarded)
    if subcmd == "sweep":
        from sonicshield_lab.tools import sweep

        return sweep.main(rest)
    return 2
