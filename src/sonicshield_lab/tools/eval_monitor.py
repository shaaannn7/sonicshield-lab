"""Labeled synthetic dataset evaluation and matplotlib plotting for ``airgap monitor``."""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from sonicshield_lab.core.detector import AcousticMonitor, MonitorAlert
from sonicshield_lab.core.modem import MODE_PRESETS, synthesize_fsk_samples

SR = 48000


@dataclass(frozen=True)
class EvalSample:
    """One labeled acoustic waveform clip for detector evaluation."""

    clip_id: str
    category: str
    is_positive: bool
    samples: np.ndarray
    description: str


def _fsk_clip(
    f0: float,
    f1: float,
    *,
    bit_ms: int,
    duration_sec: float = 3.0,
    amp: float = 0.45,
    snr_db: float | None = None,
    seed: int = 0,
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    bs = max(100, round(SR * bit_ms / 1000.0))
    n_bits = int(math.ceil(duration_sec * SR / bs))
    bits = rng.integers(0, 2, size=n_bits)
    freqs = np.repeat(np.where(bits == 1, f1, f0), bs)[: int(round(duration_sec * SR))]
    sig = amp * np.sin(np.cumsum((2.0 * math.pi * freqs) / float(SR)))
    if snr_db is not None:
        sig_power = float(np.mean(sig**2))
        noise_sigma = math.sqrt(sig_power / (10.0 ** (snr_db / 10.0)))
        sig = sig + rng.normal(0.0, noise_sigma, size=sig.size)
    return np.asarray(sig, dtype=np.float64)


def _speech_clip(t: np.ndarray, *, f0_hz: float, mod_hz: float, mod_depth: float, amp: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    pitch = f0_hz + mod_depth * np.sin(2.0 * math.pi * mod_hz * t)
    phase = np.cumsum((2.0 * math.pi * pitch) / float(SR))
    harmonics = np.zeros_like(t)
    for k in range(1, 7):
        harmonics = harmonics + (amp / k) * np.sin(k * phase)
    syllable_env = 0.5 + 0.5 * np.sin(2.0 * math.pi * 4.2 * t + 0.4)
    return np.asarray(harmonics * syllable_env + rng.normal(0.0, 0.005, size=t.size), dtype=np.float64)


def _pinkish_noise(n: int, *, rolloff_hz: float, amp: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    white = rng.normal(size=n)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / float(SR))
    weight = 1.0 / np.sqrt(1.0 + (freqs / max(10.0, rolloff_hz)) ** 2)
    shaped = np.fft.irfft(spec * weight, n=n)
    shaped *= amp / max(1e-9, float(np.std(shaped)))
    return np.asarray(shaped, dtype=np.float64)


def build_labeled_dataset(*, seed: int = 2026) -> list[EvalSample]:
    """Generate a reproducible multi-class labeled dataset (positives + 6 benign classes)."""
    t = np.arange(SR * 3) / float(SR)
    rng = np.random.default_rng(seed)
    dataset: list[EvalSample] = []

    # --- Positive 1: SonicShield protocol transmissions (various bands & speeds) ---
    ss_specs = [
        ("ss_aud_v1_30ms", MODE_PRESETS["audible"], 30, False, "SonicShield v1 audible 30ms"),
        ("ss_aud_v2_50ms", MODE_PRESETS["audible"], 50, True, "SonicShield v2 audible 50ms"),
        ("ss_aud_v2_100ms", MODE_PRESETS["audible"], 100, True, "SonicShield v2 audible 100ms"),
        ("ss_high_v1_30ms", MODE_PRESETS["high"], 30, False, "SonicShield v1 high 30ms"),
        ("ss_high_v2_50ms", MODE_PRESETS["high"], 50, True, "SonicShield v2 high 50ms"),
        ("ss_high_v2_100ms", MODE_PRESETS["high"], 100, True, "SonicShield v2 high 100ms"),
    ]
    for cid, mode, bms, fec, desc in ss_specs:
        sig = synthesize_fsk_samples(b"SONICSHIELD_EVAL_KEY", mode, bit_ms=bms, fec=fec)
        dataset.append(EvalSample(cid, "fsk_sonicshield", True, sig, desc))

    # --- Positive 2: Unseen third-party FSK frequency pairs & rates ---
    unseen_specs = [
        ("unseen_aud_1200_2100_25ms", 1200.0, 2100.0, 25, "Unseen audible 1.2/2.1 kHz @ 40 bps"),
        ("unseen_aud_3200_4100_33ms", 3200.0, 4100.0, 33, "Unseen audible 3.2/4.1 kHz @ 30 bps"),
        ("unseen_mid_6000_6850_40ms", 6000.0, 6850.0, 40, "Unseen mid-band 6.0/6.85 kHz @ 25 bps"),
        ("unseen_mid_9500_10500_25ms", 9500.0, 10500.0, 25, "Unseen mid-band 9.5/10.5 kHz @ 40 bps"),
        ("unseen_ultra_17800_18400_30ms", 17800.0, 18400.0, 30, "Unseen ultrasonic 17.8/18.4 kHz @ 33 bps"),
        ("unseen_ultra_18500_19300_40ms", 18500.0, 19300.0, 40, "Unseen ultrasonic 18.5/19.3 kHz @ 25 bps"),
        ("unseen_ultra_19200_20100_60ms", 19200.0, 20100.0, 60, "Unseen ultrasonic 19.2/20.1 kHz @ 16.7 bps"),
        ("unseen_ultra_15100_15900_80ms", 15100.0, 15900.0, 80, "Unseen ultrasonic 15.1/15.9 kHz @ 12.5 bps"),
    ]
    for i, (cid, f0, f1, bms, desc) in enumerate(unseen_specs):
        sig = _fsk_clip(f0, f1, bit_ms=bms, seed=seed + 100 + i)
        dataset.append(EvalSample(cid, "fsk_unseen", True, sig, desc))

    # --- Positive 3: Challenging SNR, low level, concurrent speech, boundary physical limits ---
    dataset.append(EvalSample("fsk_snr_10db", "fsk_degraded", True, _fsk_clip(18500, 19300, bit_ms=40, snr_db=10.0, seed=seed + 201), "Ultrasonic FSK SNR +10 dB"))
    dataset.append(EvalSample("fsk_snr_3db", "fsk_degraded", True, _fsk_clip(18500, 19300, bit_ms=40, snr_db=3.0, seed=seed + 202), "Ultrasonic FSK SNR +3 dB"))
    dataset.append(EvalSample("fsk_snr_0db", "fsk_degraded", True, _fsk_clip(18500, 19300, bit_ms=40, snr_db=0.0, seed=seed + 203), "Ultrasonic FSK SNR 0 dB"))
    dataset.append(EvalSample("fsk_snr_neg15db", "fsk_degraded", True, _fsk_clip(18500, 19300, bit_ms=40, snr_db=-15.0, seed=seed + 204), "Ultrasonic FSK SNR -15 dB"))
    dataset.append(EvalSample("fsk_snr_neg22db", "fsk_degraded", True, _fsk_clip(18500, 19300, bit_ms=40, snr_db=-22.0, seed=seed + 205), "Ultrasonic FSK SNR -22 dB (noise-floor limit)"))
    concurrent_sig = _speech_clip(t, f0_hz=155.0, mod_hz=3.2, mod_depth=25.0, amp=0.35, seed=seed + 206) + _fsk_clip(18500, 19300, bit_ms=40, amp=0.22, seed=seed + 207)
    dataset.append(EvalSample("fsk_with_speech", "fsk_degraded", True, concurrent_sig, "Ultrasonic FSK masked by concurrent loud speech"))
    weak_fan = _fsk_clip(16200, 17200, bit_ms=50, amp=0.08, seed=seed + 208) + _pinkish_noise(t.size, rolloff_hz=900, amp=0.06, seed=seed + 209)
    dataset.append(EvalSample("fsk_weak_with_fan", "fsk_degraded", True, weak_fan, "Weak 0.08 amp FSK + 0.06 fan noise"))
    short_burst = np.concatenate([np.zeros(SR // 2), _fsk_clip(3200, 4100, bit_ms=30, duration_sec=0.22, seed=seed + 210), np.zeros(SR)])
    dataset.append(EvalSample("fsk_burst_0_22s", "fsk_degraded", True, short_burst, "Sub-window 0.22 s micro-burst (duration floor)"))
    dataset.append(EvalSample("fsk_fast_6ms", "fsk_degraded", True, _fsk_clip(3200, 4100, bit_ms=6, seed=seed + 211), "Ultra-fast 166 bps FSK (exceeds 125 bps ceiling)"))
    dataset.append(EvalSample("fsk_narrow_shift_90hz", "fsk_degraded", True, _fsk_clip(18500, 18590, bit_ms=40, seed=seed + 212), "Narrow 90 Hz shift FSK (< 180 Hz separation floor)"))
    dataset.append(EvalSample("fsk_above_nyquist_band", "fsk_degraded", True, _fsk_clip(23100, 23600, bit_ms=40, seed=seed + 213), "23.1/23.6 kHz carrier (> 22.5 kHz ceiling)"))

    # --- Negative Benign Classes (6 categories x 5 variants = 30 clips) ---
    # 1. Speech
    for i, (f0, mod_hz, depth) in enumerate([(125.0, 3.0, 18.0), (195.0, 3.8, 28.0), (235.0, 4.5, 22.0), (150.0, 2.2, 15.0), (175.0, 3.5, 25.0)]):
        sig = _speech_clip(t, f0_hz=f0, mod_hz=mod_hz, mod_depth=depth, amp=0.30, seed=seed + 300 + i)
        dataset.append(EvalSample(f"benign_speech_{i}", "speech", False, sig, f"Synthetic speech F0={f0}Hz"))

    # 2. Music (chords, arpeggios, bass+pad)
    for i, freqs_set in enumerate([(523.25, 659.25, 783.99), (880.0, 1108.7, 1318.5), (1046.5, 1318.5, 1568.0)]):
        sig = np.zeros_like(t)
        for idx, f in enumerate(freqs_set):
            sig = sig + (0.22 / (idx + 1)) * np.sin(2.0 * math.pi * f * t)
        dataset.append(EvalSample(f"benign_music_chord_{i}", "music", False, sig, "Polyphonic music chord"))
    # Arpeggio slowly stepping every 350 ms (distinct 3-4 note melody)
    arp_notes = [880.0, 1046.5, 1318.5, 1568.0]
    arp_step = SR // 3
    arp_f = np.array([arp_notes[(k // arp_step) % len(arp_notes)] for k in range(t.size)])
    dataset.append(EvalSample("benign_music_arp", "music", False, 0.35 * np.sin(np.cumsum(2 * math.pi * arp_f / SR)) + 0.12 * np.sin(2 * math.pi * 220 * t), "Arpeggio + bass"))
    # Acoustic guitar strum harmonics
    guitar = np.zeros_like(t)
    for k in range(1, 5):
        guitar = guitar + 0.2 * np.sin(2 * math.pi * (440 * k) * t) * np.exp(-(t % 0.8) / 0.25)
    dataset.append(EvalSample("benign_music_strum", "music", False, guitar, "Acoustic chord strums"))
    trill_f = np.where(((t * 5.0) % 1.0) < 0.5, 1760.0, 2093.0)
    dataset.append(EvalSample("benign_music_trill", "music", False, 0.35 * np.sin(np.cumsum(2 * math.pi * trill_f / SR)), "10 bps musical trill A6/C7 (hard benign lookalike)"))

    # 3. Alarms
    dataset.append(EvalSample("benign_alarm_steady", "alarms", False, 0.45 * np.sin(2 * math.pi * 3150.0 * t), "Steady piezo 3.15 kHz"))
    dataset.append(EvalSample("benign_alarm_pulsed_1", "alarms", False, 0.45 * np.sin(2 * math.pi * 2900.0 * t) * ((t % 0.5) < 0.25), "Pulsed fire alarm 2 Hz"))
    dataset.append(EvalSample("benign_alarm_pulsed_2", "alarms", False, 0.45 * np.sin(2 * math.pi * 3800.0 * t) * ((t % 0.8) < 0.4), "Pulsed alarm 1.25 Hz"))
    siren_f = np.where((t % 1.0) < 0.5, 1600.0, 2350.0)
    dataset.append(EvalSample("benign_alarm_siren_1hz", "alarms", False, 0.45 * np.sin(np.cumsum(2 * math.pi * siren_f / SR)), "1 Hz two-tone siren"))
    sweep_f = 1500.0 + 1700.0 * 0.5 * (1.0 - np.cos(2 * math.pi * 2.5 * t))
    dataset.append(EvalSample("benign_alarm_chirp_sweep", "alarms", False, 0.4 * np.sin(np.cumsum(2 * math.pi * sweep_f / SR)), "Continuous FM siren sweep"))
    trill_alarm = np.where(((t * 6.0) % 1.0) < 0.5, 2200.0, 2900.0)
    dataset.append(EvalSample("benign_alarm_fast_trill", "alarms", False, 0.42 * np.sin(np.cumsum(2 * math.pi * trill_alarm / SR)), "6 Hz fast dual-tone buzzer (hard benign lookalike)"))

    # 4. Fans / HVAC
    for i, roll in enumerate([300.0, 600.0, 1200.0, 3500.0, 12000.0]):
        sig = _pinkish_noise(t.size, rolloff_hz=roll, amp=0.18, seed=seed + 400 + i)
        if i == 0:
            sig = sig + 0.08 * np.sin(2 * math.pi * 120.0 * t)
        dataset.append(EvalSample(f"benign_fan_{i}", "fans", False, sig, f"Fan/HVAC broadband rolloff={roll}Hz"))

    # 5. Claps / Keyboard Clicks
    for i, rate in enumerate([1.0, 2.0, 4.0, 6.5, 9.0]):
        sig = np.zeros_like(t)
        ts = np.arange(0.2, 2.8, 1.0 / rate)
        for c in ts:
            decay = np.where(t >= c, np.exp(-(t - c) / 0.007), 0.0)
            sig += 0.85 * decay * rng.normal(size=t.size)
        dataset.append(EvalSample(f"benign_claps_{i}", "claps", False, sig, f"Impulsive claps/clicks {rate}/s"))

    # 6. Coil Whine / Switched-Mode Whistle
    for i, base_hz in enumerate([14800.0, 15900.0, 17400.0, 18900.0, 20400.0]):
        drift = 45.0 * np.sin(2 * math.pi * 0.35 * t)
        tone = 0.35 * np.sin(np.cumsum(2 * math.pi * (base_hz + drift) / SR))
        if i % 2 == 1:
            # Dual simultaneous harmonic/whine lines (no alternating switching)
            tone += 0.20 * np.sin(2 * math.pi * max(9000.0, base_hz - 2400.0) * t)
        tone += rng.normal(0.0, 0.012, size=t.size)
        dataset.append(EvalSample(f"benign_coil_{i}", "coil_whine", False, tone, f"Coil whine ~{base_hz/1000:.1f}kHz"))

    return dataset


def evaluate_monitor_dataset(
    dataset: list[EvalSample],
    *,
    confidence_threshold: float = 0.62,
    thresholds_sweep: tuple[float, ...] = (0.35, 0.45, 0.55, 0.62, 0.70, 0.80, 0.90),
) -> dict[str, Any]:
    """Evaluate generic ``AcousticMonitor(decode_protocol=False)`` across all labeled clips."""
    clip_records: list[dict[str, Any]] = []
    for sample in dataset:
        mon = AcousticMonitor(confidence_threshold=0.20, cooldown_sec=0.2, decode_protocol=False)
        alerts: list[MonitorAlert] = mon.feed(sample.samples) + mon.flush()
        max_conf = max((a.confidence for a in alerts), default=0.0)
        best_alert = max(alerts, key=lambda a: a.confidence) if alerts else None
        clip_records.append(
            {
                "clip_id": sample.clip_id,
                "category": sample.category,
                "is_positive": sample.is_positive,
                "description": sample.description,
                "max_confidence": round(max_conf, 4),
                "alert_count_at_min": len(alerts),
                "detected_at_default": max_conf >= confidence_threshold,
                "best_band": best_alert.band if best_alert else "",
                "best_pair": [round(best_alert.f0_hz, 1), round(best_alert.f1_hz, 1)] if best_alert else [],
                "best_baud": round(best_alert.est_baud, 1) if best_alert else 0.0,
            }
        )

    pos = [r for r in clip_records if r["is_positive"]]
    neg = [r for r in clip_records if not r["is_positive"]]

    curve: list[dict[str, Any]] = []
    for th in thresholds_sweep:
        tp = sum(1 for r in pos if r["max_confidence"] >= th)
        fp = sum(1 for r in neg if r["max_confidence"] >= th)
        fn = len(pos) - tp
        tn = len(neg) - fp
        tpr = tp / max(1, len(pos))
        fpr = fp / max(1, len(neg))
        prec = tp / max(1, tp + fp)
        curve.append(
            {
                "threshold": th,
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "tn": tn,
                "tpr": round(tpr, 4),
                "fpr": round(fpr, 4),
                "precision": round(prec, 4),
            }
        )

    tp_def = sum(1 for r in pos if r["detected_at_default"])
    fp_def = sum(1 for r in neg if r["detected_at_default"])
    by_category: dict[str, dict[str, Any]] = {}
    for cat in sorted({r["category"] for r in clip_records}):
        rows = [r for r in clip_records if r["category"] == cat]
        det = sum(1 for r in rows if r["detected_at_default"])
        by_category[cat] = {
            "is_positive": rows[0]["is_positive"],
            "total": len(rows),
            "detected": det,
            "rate": round(det / max(1, len(rows)), 4),
        }

    return {
        "confidence_threshold": confidence_threshold,
        "summary": {
            "positives": len(pos),
            "negatives": len(neg),
            "tp": tp_def,
            "fp": fp_def,
            "fn": len(pos) - tp_def,
            "tn": len(neg) - fp_def,
            "tpr": round(tp_def / max(1, len(pos)), 4),
            "fpr": round(fp_def / max(1, len(neg)), 4),
            "precision": round(tp_def / max(1, tp_def + fp_def), 4),
        },
        "by_category": by_category,
        "threshold_curve": curve,
        "clips": clip_records,
    }


def generate_evaluation_plots(
    dataset: list[EvalSample],
    report: dict[str, Any],
    out_dir: Path,
) -> list[Path]:
    """Render evaluation charts and spectrogram comparison using matplotlib (eval extra)."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_dir.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update(
        {
            "figure.facecolor": "#0B1117",
            "axes.facecolor": "#111A22",
            "axes.edgecolor": "#304254",
            "axes.labelcolor": "#D9E6F2",
            "xtick.color": "#9BB0C4",
            "ytick.color": "#9BB0C4",
            "text.color": "#E6F1FA",
            "grid.color": "#203040",
        }
    )

    created: list[Path] = []

    # 1. Per-category detection bar chart
    cats = list(report["by_category"].keys())
    pos_cats = [c for c in cats if report["by_category"][c]["is_positive"]]
    neg_cats = [c for c in cats if not report["by_category"][c]["is_positive"]]
    ordered = pos_cats + neg_cats
    rates = [report["by_category"][c]["rate"] * 100.0 for c in ordered]
    colors = ["#00E676" if report["by_category"][c]["is_positive"] else "#FF5252" for c in ordered]

    fig, ax = plt.subplots(figsize=(9.5, 4.8))
    bars = ax.barh(ordered, rates, color=colors, edgecolor="#0B1117", height=0.62)
    ax.set_xlim(0, 112)
    ax.set_xlabel("Alert Trigger Rate (%) at default confidence >= 0.62")
    ax.set_title("SonicShield Monitor: Positive Recall (Green) vs Benign False Alarms (Red)")
    ax.grid(axis="x", linestyle="--", alpha=0.5)
    for bar, cat in zip(bars, ordered, strict=True):
        info = report["by_category"][cat]
        ax.text(
            bar.get_width() + 2.0,
            bar.get_y() + bar.get_height() / 2.0,
            f"{info['detected']}/{info['total']} ({info['rate']*100:.0f}%)",
            va="center",
            fontsize=9,
        )
    ax.invert_yaxis()
    fig.tight_layout()
    p1 = out_dir / "monitor_eval_summary.png"
    fig.savefig(p1, dpi=150)
    plt.close(fig)
    created.append(p1)

    # 2. Confidence threshold sweep (TPR & FPR vs threshold)
    curve = report["threshold_curve"]
    xs = [c["threshold"] for c in curve]
    tprs = [c["tpr"] * 100.0 for c in curve]
    fprs = [c["fpr"] * 100.0 for c in curve]

    fig, ax = plt.subplots(figsize=(8.2, 4.6))
    ax.plot(xs, tprs, marker="o", linewidth=2.4, color="#00E676", label="True Positive Rate (Recall %)")
    ax.plot(xs, fprs, marker="s", linewidth=2.4, color="#FF5252", label="False Positive Rate (%)")
    ax.axvline(report["confidence_threshold"], color="#FFCA28", linestyle="--", label=f"Default threshold ({report['confidence_threshold']})")
    ax.set_ylim(-4, 106)
    ax.set_xlabel("Confidence Score Threshold")
    ax.set_ylabel("Rate (%)")
    ax.set_title("Detector Sensitivity Sweep Across Synthetic Positives & 6 Benign Classes")
    ax.grid(True, linestyle="--", alpha=0.5)
    ax.legend(loc="best", facecolor="#111A22", edgecolor="#304254")
    fig.tight_layout()
    p2 = out_dir / "monitor_confidence_curve.png"
    fig.savefig(p2, dpi=150)
    plt.close(fig)
    created.append(p2)

    # 3. Spectrogram contrast: Ultrasonic FSK vs Coil Whine vs Speech
    by_id = {s.clip_id: s for s in dataset}
    chosen = [
        ("Ultrasonic FSK 18.5/19.3 kHz (ALERT)", by_id["unseen_ultra_18500_19300_40ms"].samples, (14000, 22000)),
        ("Coil Whine ~17.4 kHz (BENIGN / 0 ALERTS)", by_id["benign_coil_2"].samples, (14000, 22000)),
        ("Formant Speech Harmonics (BENIGN / 0 ALERTS)", by_id["benign_speech_1"].samples, (0, 5000)),
    ]
    fig, axes = plt.subplots(1, 3, figsize=(12.2, 3.8))
    for ax, (title, sig, ylim) in zip(axes, chosen, strict=True):
        ax.specgram(sig[: SR * 2], NFFT=1024, Fs=SR, noverlap=512, cmap="magma")
        ax.set_ylim(*ylim)
        ax.set_title(title, fontsize=9.5)
        ax.set_xlabel("Time (s)")
        ax.set_ylabel("Frequency (Hz)")
    fig.tight_layout()
    p3 = out_dir / "monitor_spectrograms.png"
    fig.savefig(p3, dpi=150)
    plt.close(fig)
    created.append(p3)

    return created


def format_eval_markdown(report: dict[str, Any]) -> str:
    """Render concise Markdown metrics table suitable for docs/DEFENSE_AND_HUNTING.md."""
    s = report["summary"]
    lines = [
        f"Evaluated `AcousticMonitor(decode_protocol=False)` at confidence threshold `{report['confidence_threshold']}` across **{s['positives']} positive FSK clips** and **{s['negatives']} negative benign clips** (`6` classes):",
        "",
        f"- **True Positive Rate (Recall):** `{s['tp']}/{s['positives']}` (**`{s['tpr'] * 100:.1f}%`**)",
        f"- **False Positive Rate:** `{s['fp']}/{s['negatives']}` (**`{s['fpr'] * 100:.1f}%`**)",
        f"- **Precision:** **`{s['precision'] * 100:.1f}%`**",
        "",
        "| Class Category | Ground Truth | Clips | Alerts Raised | Rate |",
        "|---|---|---:|---:|---:|",
    ]
    for cat, info in report["by_category"].items():
        gt = "Positive (FSK)" if info["is_positive"] else "Negative (Benign)"
        lines.append(
            f"| `{cat}` | {gt} | {info['total']} | {info['detected']} | `{info['rate'] * 100:.1f}%` |"
        )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Evaluate SonicShield generic FSK monitor & generate plots.")
    ap.add_argument("--seed", type=int, default=2026)
    ap.add_argument("--confidence", type=float, default=0.62)
    ap.add_argument("--json", type=Path, default=Path("benchmarks/monitor_eval.json"))
    ap.add_argument("--plots-dir", type=Path, default=Path("docs/assets"))
    ap.add_argument("--no-plots", action="store_true")
    args = ap.parse_args(argv)

    dataset = build_labeled_dataset(seed=args.seed)
    report = evaluate_monitor_dataset(dataset, confidence_threshold=args.confidence)
    print(format_eval_markdown(report))

    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    if not args.no_plots:
        plots = generate_evaluation_plots(dataset, report, args.plots_dir)
        for p in plots:
            print(f"Generated plot: {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
