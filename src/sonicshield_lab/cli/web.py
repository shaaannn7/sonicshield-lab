#!/usr/bin/env python3
"""SonicShield Lab — CLI launcher for the optional local-only Web Dashboard."""

from __future__ import annotations

import argparse
import logging
import sys
import webbrowser
from pathlib import Path

from sonicshield_lab.audio.backends import AudioBackendError, AudioBackendUnavailable
from sonicshield_lab.cli.common import (
    add_auth_args,
    add_band_args,
    add_profile_arg,
    bounded_arg,
    preparse_config,
    resolve_auth_key,
    resolve_cli_bands,
    resolve_profile_args,
)
from sonicshield_lab.config import SonicShieldConfig
from sonicshield_lab.core.bands import collect_band_warnings
from sonicshield_lab.core.modem import read_wav
from sonicshield_lab.logging_config import configure_logging

logger = logging.getLogger(__name__)


def build_parser(cfg: SonicShieldConfig) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="airgap web",
        description="Launch the local-only SonicShield Lab FastAPI + React web dashboard.",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to TOML configuration file")
    parser.add_argument("--verbose", action="store_true", help="Enable structured debug logging")
    parser.add_argument(
        "--host",
        default=cfg.web.host,
        help=f"Bind address (default loopback {cfg.web.host}; avoid exposing on untrusted networks)",
    )
    parser.add_argument(
        "--port",
        type=bounded_arg(int, 1, 65535, "--port"),
        default=cfg.web.port,
        help=f"TCP listen port (default: {cfg.web.port})",
    )
    add_band_args(parser, allow_auto=True)
    add_profile_arg(parser, cfg)
    parser.add_argument(
        "--bit-ms",
        type=bounded_arg(int, 20, 500, "--bit-ms"),
        default=None,
        help="Bit duration in milliseconds (20..500)",
    )
    parser.add_argument("--fec", action="store_true", default=None, help="Default TX payloads to v2 FEC")
    parser.add_argument(
        "--sample-rate",
        type=bounded_arg(int, 8000, 192000, "--sample-rate"),
        default=cfg.modem.sample_rate,
        help=f"DSP sample rate in Hz (default: {cfg.modem.sample_rate})",
    )
    parser.add_argument(
        "--snr",
        type=bounded_arg(float, 1.0, 20.0, "--snr"),
        default=cfg.rx.snr,
        help=f"Demodulator SNR lock threshold (default: {cfg.rx.snr})",
    )
    parser.add_argument(
        "--scan",
        choices=["all", "audible", "mid", "ultrasonic"],
        default=cfg.monitor.scan,
        help=f"IDS monitor frequency scope (default: {cfg.monitor.scan})",
    )
    parser.add_argument(
        "--confidence",
        type=bounded_arg(float, 0.2, 0.99, "--confidence"),
        default=cfg.monitor.confidence,
        help=f"IDS monitor alert confidence threshold (default: {cfg.monitor.confidence})",
    )
    parser.add_argument("--mic", action="store_true", help="Automatically begin live microphone capture on startup")
    parser.add_argument("--source", default=cfg.rx.source, help="Audio capture source identifier")
    parser.add_argument("--backend", default=cfg.rx.capture_backend, help="Audio capture backend name")
    parser.add_argument("--wav", type=Path, default=None, help="Pre-analyze a WAV file at startup")
    parser.add_argument("--open", action="store_true", help="Attempt to open default browser to dashboard URL")
    add_auth_args(parser, for_tx=False)
    return parser


def parse_args(
    argv: list[str] | None = None,
    *,
    cfg: SonicShieldConfig | None = None,
) -> argparse.Namespace:
    known, resolved_cfg = preparse_config(argv, cfg=cfg)
    parser = build_parser(resolved_cfg)
    args = parser.parse_args(argv)
    args.config = known.config
    args.resolved_config = resolved_cfg
    resolve_profile_args(args, resolved_cfg, include_fec=True)
    bands, legacy_high = resolve_cli_bands(args, resolved_cfg, allow_auto=True, emit_warnings=False)
    args._resolved_bands = bands
    args._legacy_high = legacy_high
    args._band_warnings = [
        msg for b in bands for msg in collect_band_warnings(b, sample_rate=args.sample_rate)
    ]
    if len(bands) > 1:
        args.band = "auto"
        args.mode = "auto"
    elif bands[0].name == "custom":
        args.band = "custom"
        args.mode = "custom"
        args.f0 = bands[0].f0
        args.f1 = bands[0].f1
    else:
        args.band = bands[0].name
        args.mode = (
            "high"
            if bands[0].name == "ultrasonic"
            else ("audible" if bands[0].name == "audible" else "auto")
        )
    return args


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    configure_logging(verbose=bool(args.verbose))
    from sonicshield_lab.web.service import DashboardEngine, is_loopback_host, require_web_deps

    try:
        _, uvicorn = require_web_deps()
    except AudioBackendUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    from sonicshield_lab.web.app import create_app

    try:
        auth_key = resolve_auth_key(args)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if not is_loopback_host(args.host):
        logger.warning(
            "Binding dashboard to non-loopback host %r; SonicShield web dashboard has no built-in auth",
            args.host,
        )

    cust = getattr(args, "_resolved_bands", [])
    cust_f0 = cust[0].f0 if (len(cust) == 1 and cust[0].name == "custom") else None
    cust_f1 = cust[0].f1 if (len(cust) == 1 and cust[0].name == "custom") else None
    engine = DashboardEngine(
        sample_rate=args.sample_rate,
        band=getattr(args, "band", "auto"),
        mode=args.mode,
        f0=cust_f0,
        f1=cust_f1,
        profile=args.profile,
        bit_ms=args.bit_ms,
        fec=args.fec,
        snr=args.snr,
        scan=args.scan,
        confidence=args.confidence,
        auth_key=auth_key,
        host=args.host,
    )

    if args.wav is not None:
        if not args.wav.exists():
            print(f"error: WAV file not found: {args.wav}", file=sys.stderr)
            return 2
        wav_sr, samples = read_wav(args.wav)
        if wav_sr != args.sample_rate:
            print(
                f"error: WAV sample rate {wav_sr} Hz does not match --sample-rate {args.sample_rate}",
                file=sys.stderr,
            )
            return 2
        engine.process_pcm(samples, broadcast=False, flush_after=True)

    if args.mic:
        try:
            engine.start_capture(source=args.source or None, backend=args.backend)
        except (AudioBackendUnavailable, AudioBackendError) as exc:
            print(f"warning: could not start live mic capture: {exc}", file=sys.stderr)

    app = create_app(engine)
    url = f"http://{args.host}:{args.port}"
    print(f"SonicShield Lab web dashboard listening on {url}")
    if args.open:
        webbrowser.open(url)

    uvicorn.run(
        app,
        host=args.host,
        port=args.port,
        log_level="info" if args.verbose else "warning",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
