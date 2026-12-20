"""Tests for monitor evaluation metrics calculation, markdown output, and plotting."""

from __future__ import annotations

import json
from pathlib import Path

from sonicshield_lab.tools.eval_monitor import (
    build_labeled_dataset,
    evaluate_monitor_dataset,
    format_eval_markdown,
    generate_evaluation_plots,
)


def test_eval_monitor_slice_metrics_and_plotting(tmp_path: Path) -> None:
    """Verify labeled dataset generation, TPR/FPR metrics, and headless matplotlib plotting."""
    dataset = build_labeled_dataset(seed=2026)
    pos_sample = next(s for s in dataset if s.clip_id == "ss_high_v2_50ms")
    neg_sample = next(s for s in dataset if s.clip_id == "benign_coil_2")
    speech_sample = next(s for s in dataset if s.clip_id == "benign_speech_1")
    ultra_sample = next(s for s in dataset if s.clip_id == "unseen_ultra_18500_19300_40ms")

    report = evaluate_monitor_dataset(
        [pos_sample, ultra_sample, neg_sample, speech_sample],
        confidence_threshold=0.62,
    )
    assert report["summary"]["positives"] == 2
    assert report["summary"]["negatives"] == 2
    assert report["summary"]["tp"] == 2
    assert report["summary"]["fp"] == 0
    assert report["summary"]["tpr"] == 1.0

    md = format_eval_markdown(report)
    assert "True Positive Rate" in md
    assert "`coil_whine`" in md

    plots = generate_evaluation_plots(dataset, report, tmp_path / "plots")
    assert len(plots) == 3
    for p in plots:
        assert p.exists() and p.stat().st_size > 1000

    # Committed evaluation artifact checks
    repo_root = Path(__file__).resolve().parent.parent
    eval_json = repo_root / "benchmarks" / "monitor_eval.json"
    if eval_json.exists():
        data = json.loads(eval_json.read_text(encoding="utf-8"))
        assert data["summary"]["positives"] >= 20
        assert data["summary"]["negatives"] >= 30
