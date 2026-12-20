"""Offline classroom & stage WAV deck pre-generator for SonicShield Lab."""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np

from sonicshield_lab.cli.common import (
    add_band_args,
    add_profile_arg,
    bounded_arg,
    preparse_config,
    resolve_cli_bands,
    resolve_profile_args,
)
from sonicshield_lab.config import SonicShieldConfig
from sonicshield_lab.core.bands import Band, collect_band_warnings
from sonicshield_lab.core.modem import (
    MODE_PRESETS,
    FrequencyMode,
    crc8,
    crc16_ccitt,
    synthesize_calibration_samples,
    synthesize_fsk_samples,
    write_wav,
)
from sonicshield_lab.logging_config import configure_logging

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PregenItem:
    """Metadata describing one pre-generated WAV clip."""

    filename: str
    kind: str  # "calibration" or "frame"
    mode: str
    fec: bool
    payload_text: str
    checksum_hex: str
    duration_sec: float
    dropout_injected_ms: int = 0
    note: str = ""


def _inject_midframe_dropout(samples: np.ndarray, sample_rate: int, dropout_ms: int) -> np.ndarray:
    """Zero a short slice mid-frame so instructors can demo Reed-Solomon recovery."""
    out = np.array(samples, dtype=np.float64, copy=True)
    cut = int(round(sample_rate * dropout_ms / 1000.0))
    if cut <= 0 or out.size <= cut:
        return out
    mid = out.size // 2
    lo = max(0, mid - (cut // 2))
    out[lo : lo + cut] = 0.0
    return out


def generate_deck(
    out_dir: Path,
    *,
    sample_rate: int = 48000,
    bit_ms: int = 50,
    volume: float = 0.85,
    include_fec: bool = True,
    dropout_ms: int = 120,
    custom_message: str | None = None,
    custom_mode: str = "audible",
    selected_band: Band | None = None,
) -> list[PregenItem]:
    """Generate a curated offline WAV deck, ``MANIFEST.json``, and ``DECK.txt``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    items: list[PregenItem] = []

    if selected_band is not None:
        sel_mode = selected_band.to_frequency_mode()
        cal_pairs: list[tuple[str, FrequencyMode, str]] = [
            (selected_band.name, sel_mode, f"00_cal_{selected_band.name}.wav"),
        ]
        clips_ext: list[tuple[str, FrequencyMode, str, bool, str, int, str]] = [
            (
                f"01_{selected_band.name}_hello.wav",
                sel_mode,
                selected_band.name,
                False,
                f"SONICSHIELD_{selected_band.name.upper()}_2026",
                0,
                f"{selected_band.description} v1 demo",
            ),
        ]
        if include_fec:
            clips_ext.append(
                (
                    f"02_{selected_band.name}_fec.wav",
                    sel_mode,
                    selected_band.name,
                    True,
                    "REED_SOLOMON_FIXED_2026",
                    0,
                    f"{selected_band.description} v2 FEC",
                )
            )
            if dropout_ms > 0:
                clips_ext.append(
                    (
                        f"03_{selected_band.name}_dropout_recovery.wav",
                        sel_mode,
                        selected_band.name,
                        True,
                        "DROPOUT_REPAIRED_BY_FEC",
                        dropout_ms,
                        f"{dropout_ms} ms mid-frame dropout repaired cleanly by RS",
                    )
                )
        if custom_message:
            clips_ext.append(
                ("04_custom_message.wav", sel_mode, selected_band.name, include_fec, custom_message, 0, "Custom message")
            )
    else:
        cal_pairs = [
            ("audible", MODE_PRESETS["audible"], "00_cal_audible.wav"),
            ("high", MODE_PRESETS["high"], "00_cal_high.wav"),
        ]
        clips_ext = [
            ("01_audible_hello.wav", MODE_PRESETS["audible"], "audible", False, "SONICSHIELD_DEMO_2026", 0, "Audible R2-D2 style demo"),
            ("02_high_silent.wav", MODE_PRESETS["high"], "high", False, "AIRGAP_SIGNAL_VERIFIED", 0, "16.2/17.2 kHz high-band demo"),
        ]
        if include_fec:
            clips_ext.append(
                ("03_fec_resilient.wav", MODE_PRESETS["audible"], "audible", True, "REED_SOLOMON_FIXED_2026", 0, "Clean v2 FEC frame")
            )
            if dropout_ms > 0:
                clips_ext.append(
                    (
                        "04_fec_dropout_recovery.wav",
                        MODE_PRESETS["audible"],
                        "audible",
                        True,
                        "DROPOUT_REPAIRED_BY_FEC",
                        dropout_ms,
                        f"{dropout_ms} ms mid-frame dropout repaired mathematically by RS",
                    )
                )
        if custom_message:
            cmode = MODE_PRESETS.get(custom_mode, MODE_PRESETS["audible"])
            clips_ext.append(
                ("05_custom_message.wav", cmode, cmode.name, include_fec, custom_message, 0, "Custom message")
            )

    for mode_name, mode_obj, fname in cal_pairs:
        sig = synthesize_calibration_samples(mode_obj, sample_rate=sample_rate, tone_ms=1500, volume=volume)
        write_wav(out_dir / fname, sig, sample_rate=sample_rate)
        items.append(
            PregenItem(
                filename=fname,
                kind="calibration",
                mode=mode_name,
                fec=False,
                payload_text="",
                checksum_hex="--",
                duration_sec=round(sig.size / float(sample_rate), 3),
                note=f"2-tone check ({mode_obj.f0:.0f}/{mode_obj.f1:.0f} Hz)",
            )
        )

    lead = np.zeros(int(sample_rate * 0.20), dtype=np.float64)
    tail = np.zeros(int(sample_rate * 0.20), dtype=np.float64)
    for fname, mode_obj, mode_name, fec, text, drop_ms, note in clips_ext:
        raw = text.encode("utf-8")
        frame_sig = synthesize_fsk_samples(
            raw, mode_obj, sample_rate=sample_rate, bit_ms=bit_ms, volume=volume, fec=fec
        )
        if drop_ms > 0:
            frame_sig = _inject_midframe_dropout(frame_sig, sample_rate, drop_ms)
        full = np.concatenate([lead, frame_sig, tail])
        write_wav(out_dir / fname, full, sample_rate=sample_rate)
        csum = f"0x{crc16_ccitt(raw):04X}" if fec else f"0x{crc8(bytes([len(raw)]) + raw):02X}"
        items.append(
            PregenItem(
                filename=fname,
                kind="frame",
                mode=mode_name,
                fec=fec,
                payload_text=text,
                checksum_hex=csum,
                duration_sec=round(full.size / float(sample_rate), 3),
                dropout_injected_ms=drop_ms,
                note=note,
            )
        )

    manifest = {
        "sample_rate": sample_rate,
        "bit_ms": bit_ms,
        "volume": volume,
        "items": [asdict(item) for item in items],
    }
    (out_dir / "MANIFEST.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    deck_lines = [
        "SONICSHIELD LAB — OFFLINE STAGE / CLASSROOM WAV DECK",
        f"Settings: {sample_rate} Hz | {bit_ms} ms/bit ({1000.0 / bit_ms:.1f} bps) | volume={volume:.2f}",
        "",
    ]
    for item in items:
        label = item.payload_text if item.payload_text else "[CALIBRATION TONES]"
        deck_lines.append(
            f"- {item.filename:<28} {item.mode:<8} {'v2+FEC' if item.fec else 'v1':<7} "
            f"{item.duration_sec:5.2f}s  {item.checksum_hex:<7} {label}"
        )
        if item.note:
            deck_lines.append(f"    {item.note}")
    deck_lines.extend(
        [
            "",
            "Replay without speakers:",
            f"  airgap rx --wav {out_dir / '01_audible_hello.wav'} --bit-ms {bit_ms} --realtime",
        ]
    )
    (out_dir / "DECK.txt").write_text("\n".join(deck_lines) + "\n", encoding="utf-8")
    logger.info("Generated %d WAV deck items in %s", len(items), out_dir)
    return items


def parse_args(argv: list[str] | None = None, *, cfg: SonicShieldConfig | None = None) -> argparse.Namespace:
    known, resolved_cfg = preparse_config(argv, cfg=cfg)
    ap = argparse.ArgumentParser(description="SonicShield Lab — Offline Demo WAV Deck Pre-Generator")
    ap.add_argument("--config", type=Path, default=known.config, help="Path to TOML configuration file")
    ap.add_argument("--verbose", action="store_true", help="Enable structured debug logging")
    ap.add_argument("--out-dir", type=Path, default=Path("pregen_deck"), help="Output directory (default: ./pregen_deck)")
    ap.add_argument(
        "--sample-rate",
        type=bounded_arg(int, 8000, 192000, "--sample-rate"),
        default=resolved_cfg.modem.sample_rate,
    )
    add_profile_arg(ap, resolved_cfg)
    ap.add_argument(
        "--bit-ms",
        type=bounded_arg(int, 20, 500, "--bit-ms"),
        default=None,
    )
    ap.add_argument(
        "--volume",
        type=bounded_arg(float, 0.01, 1.0, "--volume"),
        default=resolved_cfg.tx.volume,
    )
    ap.add_argument("--no-fec", action="store_true", help="Skip generating v2 FEC sample WAVs")
    ap.add_argument(
        "--dropout-ms",
        type=bounded_arg(int, 0, 400, "--dropout-ms"),
        default=120,
        help="Dropout length in ms for FEC demo WAV (0 disables; default: 120)",
    )
    ap.add_argument("--message", type=str, default=None, help="Optional extra custom message WAV")
    add_band_args(ap, allow_auto=False)
    ap.add_argument("--json", action="store_true", help="Print manifest JSON to stdout")
    args = ap.parse_args(argv)
    resolve_profile_args(args, resolved_cfg, include_fec=False)
    has_explicit_band = any(
        getattr(args, attr, None) is not None for attr in ("band", "f0", "f1")
    )
    if has_explicit_band or getattr(args, "mode", None) is not None:
        bands, legacy_high = resolve_cli_bands(args, resolved_cfg, allow_auto=False, emit_warnings=False)
        sel = bands[0]
        args._band_warnings = collect_band_warnings(sel, sample_rate=args.sample_rate)
        args._selected_band = sel if (args.band is not None or args.f0 is not None or args.f1 is not None or sel.name == "mid") else None
        args.mode = "high" if (legacy_high and sel.name == "ultrasonic") else sel.name
    else:
        args._selected_band = None
        args._band_warnings = []
        args.mode = "audible"
    return args


def main(argv: list[str] | None = None) -> int:
    try:
        args = parse_args(argv)
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    configure_logging(verbose=args.verbose)
    for warn_msg in getattr(args, "_band_warnings", ()):
        print(f"warning: {warn_msg}", file=sys.stderr)
    items = generate_deck(
        args.out_dir,
        sample_rate=args.sample_rate,
        bit_ms=args.bit_ms,
        volume=args.volume,
        include_fec=not args.no_fec,
        dropout_ms=args.dropout_ms,
        custom_message=args.message,
        custom_mode=args.mode,
        selected_band=getattr(args, "_selected_band", None),
    )
    if args.json:
        print(json.dumps({"out_dir": str(args.out_dir), "items": [asdict(i) for i in items]}, indent=2))
    else:
        print((args.out_dir / "DECK.txt").read_text(encoding="utf-8"), end="")
    return 0
