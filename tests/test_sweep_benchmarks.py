"""Tests for seeded channel benchmarks, Markdown export, and threshold regression gates."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sonicshield_lab.tools import sweep as sweep_mod
from sonicshield_lab.tools.sweep import (
    evaluate_thresholds,
    format_sweep_markdown,
    run_sweep,
)
from sonicshield_lab.tools.sweep import main as sweep_main


def test_evaluate_thresholds_and_markdown_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify threshold evaluator flags regressions and passes healthy reports cleanly."""
    report = {
        "metadata": {
            "seed": 2026,
            "profile": "standard",
            "bit_ms": 50,
            "fec": True,
            "snr": 2.2,
            "trials": 10,
            "hard": True,
            "modes": ["high", "audible"],
            "airtime_40b_sec": 24.12,
            "python_version": "3.14.0",
            "numpy_version": "2.0.0",
        },
        "summary": {
            "modes": {
                "high": {"ok": 120, "total": 150, "rate": 0.80},
                "audible": {"ok": 135, "total": 150, "rate": 0.90},
            },
            "false_ok": 0,
        },
        "scenario_order": ["white noise SNR -12 dB"],
        "scenarios": {
            "high|white noise SNR -12 dB": {"ok": 10},
            "audible|white noise SNR -12 dB": {"ok": 10},
        },
    }
    md = format_sweep_markdown(report)
    assert "| **TOTAL** |" in md
    assert "**120/150 (80.0%)**" in md
    assert "`24.12 s`" in md

    thresh_ok = {
        "profiles": {
            "standard": {
                "min_rate": {"high": 0.75, "audible": 0.85},
                "max_false_ok": 0,
            }
        }
    }
    assert evaluate_thresholds(report, thresh_ok) == []

    thresh_fail = {
        "profiles": {
            "standard": {
                "min_rate": {"high": 0.85, "audible": 0.85},
                "max_false_ok": 0,
            }
        }
    }
    errs = evaluate_thresholds(report, thresh_fail)
    assert len(errs) == 1
    assert "high" in errs[0]

    # Undetected false CRC pass must always trigger regression failure
    bad_crc_report = {
        **report,
        "summary": {**report["summary"], "false_ok": 1},
    }
    assert any("false_ok" in e for e in evaluate_thresholds(bad_crc_report, thresh_ok))

    # Determinism check on a 1-scenario fast slice so pytest finishes in seconds
    monkeypatch.setattr(
        sweep_mod,
        "build_scenarios",
        lambda: [("clean SNR +20 dB", dict(snr_db=20.0, echo=0.0, drift_ppm=0.0, gain=1.0, hum=0.0, sigma=0.0))],
    )
    r1 = run_sweep(trials=1, bit_ms=50, fec=False, modes=["audible"], hard=False, seed=2026, workers=1)
    r2 = run_sweep(trials=1, bit_ms=50, fec=False, modes=["audible"], hard=False, seed=2026, workers=1)
    assert r1["scenarios"] == r2["scenarios"]
    assert r1["scenarios"]["audible|clean SNR +20 dB"]["ok"] == 1

    # CLI exit-code regression check with synthetic threshold JSON
    json_out = tmp_path / "r.json"
    md_out = tmp_path / "r.md"
    th_pass = tmp_path / "pass.json"
    th_pass.write_text(json.dumps({"min_rate": {"audible": 0.1}, "max_false_ok": 0}), encoding="utf-8")
    rc_pass = sweep_main(
        [
            "--seed", "2026", "--trials", "1", "--modes", "audible",
            "--workers", "1", "--json", str(json_out), "--markdown", str(md_out),
            "--check-thresholds", str(th_pass),
        ]
    )
    assert rc_pass == 0
    assert json_out.exists() and md_out.exists()

    th_fail = tmp_path / "fail.json"
    th_fail.write_text(json.dumps({"min_rate": {"audible": 1.01}, "max_false_ok": 0}), encoding="utf-8")
    rc_fail = sweep_main(
        ["--seed", "2026", "--trials", "1", "--modes", "audible", "--workers", "1", "--check-thresholds", str(th_fail)]
    )
    assert rc_fail == 1

    # Verify committed benchmarks/thresholds.json schema is valid
    repo_thresh_path = Path(__file__).resolve().parent.parent / "benchmarks" / "thresholds.json"
    repo_thresh = json.loads(repo_thresh_path.read_text(encoding="utf-8"))
    assert set(repo_thresh["profiles"]) == {"fast", "standard", "robust"}
    for prof_name, prof_cfg in repo_thresh["profiles"].items():
        assert prof_cfg["min_rate"]["high"] > 0.0 and prof_cfg["min_rate"]["audible"] > 0.0
        assert evaluate_thresholds(
            {
                "metadata": {"profile": prof_name, "trials": 10},
                "summary": {
                    "modes": {
                        "high": {"ok": 170, "total": 170, "rate": 1.0},
                        "audible": {"ok": 170, "total": 170, "rate": 1.0},
                    },
                    "false_ok": 0,
                },
                "scenarios": {k: {"ok": 10} for k in prof_cfg.get("scenario_min_rate", {})},
            },
            repo_thresh,
        ) == []
