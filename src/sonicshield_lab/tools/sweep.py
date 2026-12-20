"""Channel stress sweep benchmark for SonicShield Lab."""

from __future__ import annotations

import argparse
import json
import math
import platform
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from sonicshield_lab.cli.common import bounded_arg
from sonicshield_lab.core.bands import Band, resolve_band, resolve_rx_bands
from sonicshield_lab.core.modem import (
    MODE_PRESETS,
    PROFILE_PRESETS,
    StreamDemodulator,
    estimate_airtime_sec,
    synthesize_fsk_samples,
)

SR = 48000
PAYLOAD = b"SANTA_KEY_2026"


def resample_linear(samples: np.ndarray, factor: float) -> np.ndarray:
    """Resample ``samples`` linearly by ``factor`` to simulate clock-rate mismatch."""
    out_len = int(round(samples.size * factor))
    x_new = np.linspace(0.0, samples.size - 1, out_len)
    return np.asarray(np.interp(x_new, np.arange(samples.size, dtype=np.float64), samples), dtype=np.float64)


def make_channel(
    clean: np.ndarray,
    rng: np.random.Generator,
    *,
    snr_db: float | None,
    echo: float,
    drift_ppm: float,
    gain: float,
    hum: float,
    sigma: float = 0.0,
    rt60: float = 0.0,
    drr_db: float = 0.0,
    speech_db: float | None = None,
    bursts_per_s: float = 0.0,
    burst_amp: float = 0.0,
    agc_db: float = 0.0,
    dropouts: int = 0,
    dropout_ms: int = 0,
) -> np.ndarray:
    """Apply gain, clock drift, multipath echo, hall reverb, chatter, bursts, AGC, and noise."""
    sig = clean * gain
    if drift_ppm:
        sig = resample_linear(sig, 1.0 + drift_ppm * 1e-6)
    if echo > 0.0:
        delays = [int(0.012 * SR), int(0.025 * SR), int(0.047 * SR)]
        weights = [0.55 * echo, 0.35 * echo, 0.2 * echo]
        out = np.zeros(sig.size + max(delays) + 1, dtype=np.float64)
        out[: sig.size] += sig
        for d, w in zip(delays, weights, strict=True):
            out[d : d + sig.size] += w * sig
        sig = out
    if rt60 > 0.0:
        n = int(rt60 * SR)
        t = np.arange(n) / SR
        tail = rng.normal(size=n) * (10.0 ** (-3.0 * t / rt60))
        tail *= math.sqrt(10.0 ** (-drr_db / 10.0) / float(np.sum(tail**2)))
        h = np.zeros(n + int(0.005 * SR), dtype=np.float64)
        h[0] = 1.0
        h[int(0.005 * SR) :] += tail
        size = 1 << int(math.ceil(math.log2(sig.size + h.size)))
        sig = np.fft.irfft(np.fft.rfft(sig, size) * np.fft.rfft(h, size), size)[: sig.size + h.size - 1]
    if agc_db > 0.0:
        t = np.arange(sig.size) / SR
        sig = sig * (10.0 ** ((agc_db / 20.0) * np.sin(2 * math.pi * 0.7 * t)))
    lead = np.zeros(int(rng.integers(0, SR // 2)), dtype=np.float64)
    tail = np.zeros(SR // 2, dtype=np.float64)
    sig = np.concatenate([lead, sig, tail])
    body = slice(len(lead), sig.size - len(tail))
    p_body = float(np.mean(sig[body][np.abs(sig[body]) > 1e-6] ** 2))
    if dropouts > 0:
        span = sig.size - len(lead) - len(tail)
        for _ in range(dropouts):
            a = len(lead) + int(rng.integers(span // 6, span - span // 6))
            sig[a : a + int(dropout_ms * SR / 1000)] = 0.0
    if speech_db is not None:
        white = rng.normal(size=sig.size)
        spec = np.fft.rfft(white)
        fr = np.fft.rfftfreq(sig.size, 1.0 / SR)
        spec[(fr < 100.0) | (fr > 4000.0)] = 0.0
        band = np.fft.irfft(spec, sig.size)
        band *= math.sqrt(p_body / (10.0 ** (speech_db / 10.0)) / float(np.mean(band**2)))
        sig = sig + band
    if bursts_per_s > 0.0:
        n_bursts = max(1, int(round(bursts_per_s * (sig.size / SR))))
        b_len = int(0.015 * SR)
        for c in rng.integers(0, sig.size - b_len, size=n_bursts):
            t_b = np.arange(b_len) / SR
            sig[c : c + b_len] += burst_amp * rng.normal(size=b_len) * np.exp(-t_b / 0.004)
    if hum > 0.0:
        t = np.arange(sig.size) / SR
        sig = sig + hum * (0.6 * np.sin(2 * math.pi * 1000.0 * t) + 0.4 * np.sin(2 * math.pi * 3100.0 * t))
    noise_sigma = sigma if snr_db is None else math.sqrt(p_body / (10.0 ** (snr_db / 10.0)))
    if noise_sigma > 0.0:
        sig = sig + rng.normal(0.0, noise_sigma, size=sig.size)
    return np.asarray(sig, dtype=np.float64)


def _sweep_mode_from_spec(mode_spec: str) -> Any:
    if mode_spec.startswith("custom:"):
        _, f0_s, f1_s = mode_spec.split(":", 2)
        return resolve_band(
            None, f0=float(f0_s), f1=float(f1_s), sample_rate=SR, emit_warnings=False
        ).to_frequency_mode()
    if mode_spec in MODE_PRESETS:
        return MODE_PRESETS[mode_spec]
    b: Band = resolve_band(mode_spec, sample_rate=SR, emit_warnings=False)
    return b.to_frequency_mode(legacy_high_name=False)


def one_trial(job: tuple[Any, ...]) -> tuple[str, str, int, str]:
    """Run one Monte Carlo acoustic channel decode trial."""
    mode_name, label, trial, params, bit_ms, snr_thresh, seed, fec = job
    rng = np.random.default_rng(seed)
    mode = _sweep_mode_from_spec(str(mode_name))
    clean = synthesize_fsk_samples(PAYLOAD, mode, sample_rate=SR, bit_ms=bit_ms, fec=fec)
    sig = make_channel(clean, rng, **params)
    demod_modes = [MODE_PRESETS["high"], MODE_PRESETS["audible"]]
    if mode.name not in ("high", "audible"):
        demod_modes = [MODE_PRESETS["high"], MODE_PRESETS["mid"], MODE_PRESETS["audible"]]
        if all(
            abs(dm.f0 - mode.f0) > 1.0 or abs(dm.f1 - mode.f1) > 1.0
            for dm in demod_modes
        ):
            demod_modes = [*demod_modes, mode]
    demod = StreamDemodulator(
        demod_modes,
        sample_rate=SR,
        bit_ms=bit_ms,
        snr_threshold=snr_thresh,
    )
    events = demod.feed(sig) + demod.flush()
    ok = [e for e in events if e.kind == "frame_ok" and e.payload_bytes == PAYLOAD]
    if ok:
        return str(mode_name), label, trial, "ok"
    if any(e.kind == "frame_ok" for e in events):
        return str(mode_name), label, trial, "false_ok"
    if any(e.kind == "frame_crc_err" for e in events):
        return str(mode_name), label, trial, "crc_err"
    if any(e.kind == "sync_locked" for e in events):
        return str(mode_name), label, trial, "sync_lost"
    return str(mode_name), label, trial, "missed"


def build_scenarios() -> list[tuple[str, dict[str, Any]]]:
    """Return baseline channel stress sweep scenarios."""
    base: dict[str, Any] = dict(snr_db=None, echo=0.0, drift_ppm=0.0, gain=1.0, hum=0.0, sigma=0.0)
    scenarios: list[tuple[str, dict[str, Any]]] = []
    for snr in (20, 10, 5, 0, -3, -6, -9):
        scenarios.append((f"noise SNR {snr:+d} dB", {**base, "snr_db": float(snr)}))
    for echo in (0.5, 1.0, 1.5):
        scenarios.append((f"echo x{echo:.1f} + SNR 10 dB", {**base, "echo": echo, "snr_db": 10.0}))
    for ppm in (1200, 4000):
        scenarios.append((f"clock drift {ppm} ppm + SNR 10 dB", {**base, "drift_ppm": float(ppm), "snr_db": 10.0}))
    for gain in (0.25, 0.08, 0.03):
        scenarios.append((f"weak signal gain {gain} + noise 0.01", {**base, "gain": gain, "sigma": 0.01}))
    scenarios.append(("hum 1k+3.1k tones (-6 dB) + SNR 10", {**base, "hum": 0.25, "snr_db": 10.0}))
    scenarios.append(("echo x1.0 + drift 1200ppm + SNR 5", {**base, "echo": 1.0, "drift_ppm": 1200.0, "snr_db": 5.0}))
    return scenarios


def build_hard_scenarios() -> list[tuple[str, dict[str, Any]]]:
    """Return venue-realistic harsh acoustic scenarios (reverb, chatter, claps, AGC, dropouts)."""
    base: dict[str, Any] = dict(snr_db=None, echo=0.0, drift_ppm=0.0, gain=1.0, hum=0.0, sigma=0.0)
    sc: list[tuple[str, dict[str, Any]]] = []
    for snr in (-12, -15, -18):
        sc.append((f"white noise SNR {snr:+d} dB", {**base, "snr_db": float(snr)}))
    for rt60, drr in ((0.4, 0.0), (0.8, 0.0), (0.8, -6.0), (1.2, -6.0)):
        sc.append((f"hall reverb RT60 {rt60}s, tail {-drr:+.0f} dB over direct", {**base, "rt60": rt60, "drr_db": drr, "snr_db": 15.0}))
    for sdb in (0, -6, -12):
        sc.append((f"crowd chatter 0.1-4k, signal/noise {sdb:+d} dB", {**base, "speech_db": float(sdb)}))
    for rate in (1.0, 3.0):
        sc.append((f"claps {rate:.0f}/s amp 0.8 + SNR 15", {**base, "bursts_per_s": rate, "burst_amp": 0.8, "snr_db": 15.0}))
    sc.append(("AGC pumping +/-6 dB @0.7 Hz + SNR 10", {**base, "agc_db": 6.0, "snr_db": 10.0}))
    sc.append(("AGC pumping +/-12 dB @0.7 Hz + SNR 10", {**base, "agc_db": 12.0, "snr_db": 10.0}))
    for ms in (60, 150):
        sc.append((f"one {ms} ms dropout mid-frame + SNR 15", {**base, "dropouts": 1, "dropout_ms": ms, "snr_db": 15.0}))
    sc.append(("reverb RT60 0.8s + chatter 0 dB + claps 1/s", {**base, "rt60": 0.8, "drr_db": -3.0, "speech_db": 0.0, "bursts_per_s": 1.0, "burst_amp": 0.5, "snr_db": 15.0}))
    return sc


def run_sweep(
    *,
    trials: int = 12,
    bit_ms: int = 50,
    snr: float = 2.2,
    fec: bool = False,
    modes: list[str] | None = None,
    hard: bool = False,
    seed: int = 2026,
    profile: str | None = None,
    workers: int | None = None,
) -> dict[str, Any]:
    """Run deterministic Monte Carlo acoustic channel benchmark and return structured report."""
    mode_list = list(modes) if modes is not None else ["high", "audible"]
    scenarios = build_hard_scenarios() if hard else build_scenarios()
    jobs = []
    for mode_name in mode_list:
        for si, (label, params) in enumerate(scenarios):
            for t in range(trials):
                trial_seed = ((int(seed) & 0xFFFFFFFF) * 1000003 + 1000 * si + t) & 0xFFFFFFFF
                jobs.append((mode_name, label, t, params, bit_ms, snr, trial_seed, fec))

    with ProcessPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one_trial, jobs, chunksize=4))

    table: dict[str, dict[str, int]] = {}
    for mode_name, label, _, outcome in results:
        key = f"{mode_name}|{label}"
        table.setdefault(key, {}).setdefault(outcome, 0)
        table[key][outcome] += 1

    total_per_mode = len(scenarios) * trials
    summary: dict[str, Any] = {}
    false_ok = 0
    for mode_name in mode_list:
        ok_sum = 0
        for label, _ in scenarios:
            cell = table.get(f"{mode_name}|{label}", {})
            ok_sum += cell.get("ok", 0)
            false_ok += cell.get("false_ok", 0)
        summary[mode_name] = {
            "ok": ok_sum,
            "total": total_per_mode,
            "rate": round(ok_sum / max(1, total_per_mode), 4),
        }

    return {
        "metadata": {
            "seed": seed,
            "profile": profile or "custom",
            "bit_ms": bit_ms,
            "fec": fec,
            "snr": snr,
            "trials": trials,
            "hard": hard,
            "modes": mode_list,
            "airtime_40b_sec": round(estimate_airtime_sec(40, bit_ms=bit_ms, fec=fec), 2),
            "python_version": platform.python_version(),
            "numpy_version": np.__version__,
        },
        "summary": {
            "modes": summary,
            "false_ok": false_ok,
        },
        "scenario_order": [label for label, _ in scenarios],
        "scenarios": table,
    }


def format_sweep_markdown(report: dict[str, Any]) -> str:
    """Format a structured benchmark report as a reproducible Markdown table."""
    meta = report["metadata"]
    modes: list[str] = meta["modes"]
    trials = int(meta["trials"])
    scenarios: dict[str, dict[str, int]] = report["scenarios"]
    order: list[str] = report.get("scenario_order") or []
    summary = report["summary"]

    lines = [
        f"### Acoustic Channel Benchmark (`profile={meta['profile']}`, `bit_ms={meta['bit_ms']}`, `fec={meta['fec']}`, `seed={meta['seed']}`, `trials={trials}`, `hard={meta['hard']}`)",
        "",
        f"- **40-byte single-frame airtime (`48 kHz`):** `{meta['airtime_40b_sec']:.2f} s` (`{1000.0 / meta['bit_ms']:.1f} bps`)",
        f"- **Environment:** Python `{meta['python_version']}`, NumPy `{meta['numpy_version']}`, SNR threshold `{meta['snr']}`",
        "",
        "| Scenario | " + " | ".join(f"{m} (`/{trials}`)" for m in modes) + " |",
        "|---|" + "|".join("---:" for _ in modes) + "|",
    ]
    for label in order:
        cells = []
        for m in modes:
            c = scenarios.get(f"{m}|{label}", {})
            ok = c.get("ok", 0)
            pct = 100.0 * ok / max(1, trials)
            cells.append(f"{ok}/{trials} ({pct:.0f}%)")
        lines.append(f"| {label} | " + " | ".join(cells) + " |")

    tot_cells = []
    for m in modes:
        ms = summary["modes"][m]
        tot_cells.append(f"**{ms['ok']}/{ms['total']} ({ms['rate'] * 100:.1f}%)**")
    lines.append("| **TOTAL** | " + " | ".join(tot_cells) + " |")
    lines.append("")
    lines.append(f"- **Undetected corrupted CRC (`false_ok`):** `{summary['false_ok']}`")
    return "\n".join(lines) + "\n"


def evaluate_thresholds(report: dict[str, Any], threshold_cfg: dict[str, Any]) -> list[str]:
    """Check ``report`` against ``threshold_cfg``; return human-readable regression failures."""
    failures: list[str] = []
    meta = report["metadata"]
    summary = report["summary"]

    target = threshold_cfg
    if "profiles" in threshold_cfg:
        prof = str(meta.get("profile", ""))
        if prof not in threshold_cfg["profiles"]:
            return [f"Threshold config has no entry for profile {prof!r}"]
        target = threshold_cfg["profiles"][prof]

    max_false_ok = int(target.get("max_false_ok", 0))
    if int(summary.get("false_ok", 0)) > max_false_ok:
        failures.append(
            f"false_ok={summary['false_ok']} exceeds max_false_ok={max_false_ok}"
        )

    for mode_name, min_rate in dict(target.get("min_rate", {})).items():
        mode_summary = summary["modes"].get(mode_name)
        if mode_summary is None:
            failures.append(f"Missing mode {mode_name!r} in benchmark summary")
            continue
        actual_rate = float(mode_summary["rate"])
        if actual_rate < float(min_rate):
            failures.append(
                f"Mode {mode_name!r} pass rate {actual_rate:.4f} < threshold {float(min_rate):.4f}"
            )

    trials = max(1, int(meta.get("trials", 1)))
    scenarios = report.get("scenarios", {})
    for scen_key, min_rate in dict(target.get("scenario_min_rate", {})).items():
        cell = scenarios.get(scen_key, {})
        actual_rate = cell.get("ok", 0) / float(trials)
        if actual_rate < float(min_rate):
            failures.append(
                f"Scenario {scen_key!r} rate {actual_rate:.4f} < threshold {float(min_rate):.4f}"
            )
    return failures


def _print_console_table(report: dict[str, Any]) -> None:
    meta = report["metadata"]
    modes: list[str] = meta["modes"]
    trials = int(meta["trials"])
    order: list[str] = report["scenario_order"]
    table: dict[str, dict[str, int]] = report["scenarios"]
    summary = report["summary"]

    width = max(len(label) for label in order)
    print(
        f"Benchmark profile={meta['profile']} bit_ms={meta['bit_ms']} fec={meta['fec']} "
        f"seed={meta['seed']} trials={trials} hard={meta['hard']}"
    )
    print(f"{'scenario':<{width}}  " + "  ".join(f"{m:>16}" for m in modes))
    for label in order:
        cells = []
        for m in modes:
            c = table.get(f"{m}|{label}", {})
            ok = c.get("ok", 0)
            extra = "".join(f" {k}:{v}" for k, v in sorted(c.items()) if k != "ok")
            cells.append(f"{ok:>2}/{trials}{extra}".rjust(16))
        print(f"{label:<{width}}  " + "  ".join(cells))
    print("-" * (width + 18 * len(modes)))
    print(
        f"{'TOTAL':<{width}}  "
        + "  ".join(
            f"{summary['modes'][m]['ok']:>3}/{summary['modes'][m]['total']}".rjust(16)
            for m in modes
        )
    )
    if summary["false_ok"]:
        print(f"WARNING: {summary['false_ok']} frames passed CRC with WRONG data (undetected errors)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Channel stress sweep benchmark for SonicShield Lab.")
    ap.add_argument("--trials", type=bounded_arg(int, 1, 200, "--trials"), default=12)
    ap.add_argument(
        "--profile",
        choices=sorted(PROFILE_PRESETS.keys()),
        default=None,
        help="Optional reliability preset overriding default bit-ms and FEC",
    )
    ap.add_argument(
        "--bit-ms",
        type=bounded_arg(int, 20, 500, "--bit-ms"),
        default=None,
        help="Bit duration in ms (default: 50 or --profile default)",
    )
    ap.add_argument("--snr", type=bounded_arg(float, 1.0, 20.0, "--snr"), default=2.2, help="receiver sync SNR threshold")
    ap.add_argument("--fec", action="store_true", default=None, help="transmit v2 frames (Reed-Solomon + CRC-16)")
    ap.add_argument(
        "--band",
        nargs="+",
        choices=["audible", "normal", "mid", "ultrasonic", "high", "auto"],
        default=None,
        help="Band(s) to evaluate ('audible', 'mid', 'ultrasonic', or 'auto' for all presets)",
    )
    ap.add_argument("--modes", nargs="+", default=None, choices=sorted(MODE_PRESETS))
    ap.add_argument("--f0", type=float, default=None, help="Custom bit-0 carrier frequency (Hz)")
    ap.add_argument("--f1", type=float, default=None, help="Custom bit-1 carrier frequency (Hz)")
    ap.add_argument("--hard", action="store_true", help="venue-realistic stress set")
    ap.add_argument("--seed", type=int, default=2026, help="Deterministic RNG seed (default: 2026)")
    ap.add_argument("--json", type=Path, default=None, help="Write structured JSON results to PATH")
    ap.add_argument(
        "--markdown",
        nargs="?",
        const="-",
        default=None,
        help="Write Markdown benchmark table to PATH (or print to stdout if no PATH)",
    )
    ap.add_argument(
        "--check-thresholds",
        type=Path,
        default=None,
        help="Verify results against threshold JSON; exit 1 on regression",
    )
    ap.add_argument("--workers", type=int, default=None)
    args = ap.parse_args(argv)

    preset = PROFILE_PRESETS[args.profile] if args.profile else None
    bit_ms = (preset.bit_ms if preset is not None else 50) if args.bit_ms is None else args.bit_ms
    fec = (preset.fec if preset is not None else False) if args.fec is None else bool(args.fec)

    if args.band is not None and args.modes is not None:
        ap.error("Pass either --band or legacy --modes, not both")
    if (args.band is not None or args.modes is not None) and (args.f0 is not None or args.f1 is not None):
        ap.error("Specify either --band/--modes preset OR custom --f0/--f1, not both")

    try:
        if args.f0 is not None or args.f1 is not None:
            custom = resolve_band(None, f0=args.f0, f1=args.f1, sample_rate=SR, bit_ms=bit_ms, emit_warnings=False)
            selected_modes: list[str] = [f"custom:{custom.f0:.0f}:{custom.f1:.0f}"]
        elif args.band is not None:
            seen_bands: list[str] = []
            for raw_b in args.band:
                for b_obj in resolve_rx_bands(raw_b, sample_rate=SR, bit_ms=bit_ms, emit_warnings=False):
                    if b_obj.name not in seen_bands:
                        seen_bands.append(b_obj.name)
            selected_modes = seen_bands
        elif args.modes is not None:
            selected_modes = list(args.modes)
        else:
            selected_modes = ["high", "audible"]
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    report = run_sweep(
        trials=args.trials,
        bit_ms=bit_ms,
        snr=args.snr,
        fec=fec,
        modes=selected_modes,
        hard=args.hard,
        seed=args.seed,
        profile=args.profile,
        workers=args.workers,
    )
    _print_console_table(report)

    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if args.markdown is not None:
        md = format_sweep_markdown(report)
        if args.markdown == "-":
            print()
            print(md, end="")
        else:
            md_path = Path(args.markdown)
            md_path.parent.mkdir(parents=True, exist_ok=True)
            md_path.write_text(md, encoding="utf-8")

    if args.check_thresholds is not None:
        cfg = json.loads(args.check_thresholds.read_text(encoding="utf-8"))
        failures = evaluate_thresholds(report, cfg)
        if failures:
            for msg in failures:
                print(f"BENCHMARK REGRESSION: {msg}", file=sys.stderr)
            return 1
        print("Benchmark threshold gate: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
