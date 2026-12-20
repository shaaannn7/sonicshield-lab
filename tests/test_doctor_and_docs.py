"""Tests for `airgap doctor` support bundle redaction and CLI/doc synchronization (Phase 6)."""

from __future__ import annotations

import contextlib
import io
import json
import zipfile
from pathlib import Path

import pytest

from sonicshield_lab.cli import SUBCOMMANDS
from sonicshield_lab.cli import main as cli_main
from sonicshield_lab.core.modem import MODE_PRESETS, synthesize_fsk_samples, write_wav


def test_doctor_redacts_secrets_and_excludes_audio_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    secret_val = "TOP-SECRET-STAGE-PSK-DO-NOT-LEAK"
    monkeypatch.setenv("SONICSHIELD_PSK", secret_val)

    # JSON stdout mode
    out_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf):
        rc = cli_main(["doctor", "--json", "--no-self-test"])
    assert rc in (0, 1)
    json_text = out_buf.getvalue()
    assert secret_val not in json_text
    parsed = json.loads(json_text)
    assert parsed["audio_included"] is False
    assert parsed["env_summary"]["SONICSHIELD_PSK"] == f"<REDACTED len={len(secret_val)}>"
    assert "devices" in parsed

    # ZIP bundle mode (redacted default)
    bundle = tmp_path / "support_bundle.zip"
    rc2 = cli_main(["doctor", "--out", str(bundle), "--no-self-test"])
    assert rc2 in (0, 1)
    assert bundle.is_file()
    with zipfile.ZipFile(bundle, "r") as zf:
        names = set(zf.namelist())
        assert {"diagnostics.json", "summary.txt", "config_resolved.toml"} <= names
        assert not any(n.startswith("opt_in_audio/") for n in names)
        for member in names:
            raw_content = zf.read(member).decode("utf-8", errors="replace")
            assert secret_val not in raw_content


def test_doctor_optional_attach_wav_opt_in(tmp_path: Path) -> None:
    wav_path = tmp_path / "sample.wav"
    sig = synthesize_fsk_samples(b"DIAG", MODE_PRESETS["audible"], bit_ms=50)
    write_wav(wav_path, sig, 48000)

    bundle = tmp_path / "with_wav.zip"
    rc = cli_main(["doctor", "--out", str(bundle), "--attach-wav", str(wav_path)])
    assert rc in (0, 1)
    with zipfile.ZipFile(bundle, "r") as zf:
        assert "opt_in_audio/sample.wav" in zf.namelist()
        diag = json.loads(zf.read("diagnostics.json"))
        assert diag["audio_included"] is True
        assert diag["attached_wav"]["filename"] == "sample.wav"


def test_cli_reference_and_phase6_docs_complete() -> None:
    root = Path(__file__).resolve().parent.parent
    cli_ref = (root / "docs" / "CLI_REFERENCE.md").read_text(encoding="utf-8")
    for subcmd in SUBCOMMANDS:
        assert f"airgap {subcmd}" in cli_ref

    required_files = [
        "README.md",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "CHANGELOG.md",
        "PROTOCOL.md",
        "sbom.cdx.json",
        "docs/CLI_REFERENCE.md",
        "docs/API_REFERENCE.md",
        "docs/TUTORIALS.md",
        "docs/VENUE_PRESETS.md",
        "docs/TROUBLESHOOTING.md",
        "docs/FAQ.md",
        "docs/LIMITATIONS.md",
        "docs/ETHICS_AND_ACCEPTABLE_USE.md",
        "docs/THREAT_MODEL.md",
        "docs/SECURITY_REVIEW.md",
        "docs/REPRODUCIBLE_BUILDS.md",
        "docs/classroom/LESSON_PLAN_45MIN.md",
        "docs/classroom/WORKSHEET_AND_QUIZ.md",
        "docs/classroom/ANSWER_KEY.md",
        "docs/classroom/PARENT_TEACHER_INFO_SHEET.md",
        "docs/startup/PRODUCT_OVERVIEW.md",
        "docs/startup/PRICING_PROPOSAL.md",
        "docs/startup/COMPETITOR_SCAN.md",
        "docs/startup/DEMO_SCRIPT.md",
        "docs/startup/ROADMAP_90D.md",
        "docs/startup/SonicShield_Lab_Deck.pptx",
        ".github/workflows/ci.yml",
        ".github/workflows/benchmark.yml",
    ]
    for rel in required_files:
        path = root / rel
        assert path.is_file(), f"Missing documentation/release artifact: {rel}"
        assert path.stat().st_size > 100, f"Documentation/release artifact appears empty: {rel}"

    with zipfile.ZipFile(root / "docs" / "startup" / "SonicShield_Lab_Deck.pptx", "r") as pptx_zip:
        slides = [n for n in pptx_zip.namelist() if n.startswith("ppt/slides/slide") and n.endswith(".xml")]
        assert len(slides) == 10


def test_cli_docs_generator_in_sync() -> None:
    from scripts.generate_cli_docs import build_cli_reference

    root = Path(__file__).resolve().parent.parent
    expected = build_cli_reference(root)
    actual = (root / "docs" / "CLI_REFERENCE.md").read_text(encoding="utf-8")
    assert actual == expected
