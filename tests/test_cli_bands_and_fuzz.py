"""Tests for unified --band / --f0 / --f1 CLI, precedence, TX announcement, tools, and fuzzing."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sonicshield_lab.cli import main as airgap_main
from sonicshield_lab.core.modem import MODE_PRESETS, read_wav, synthesize_calibration_samples, write_wav

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_tx_announcement_banner_and_rx_auto_all_bands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("SONICSHIELD_CONFIG", str(tmp_path / "unset.toml"))
    cases = [
        (["--band", "normal"], "TRANSMITTING band=audible f0=1800 f1=2600 (audible)", "band=audible"),
        (["--band", "mid"], "TRANSMITTING band=mid f0=7200 f1=8100 (audible)", "band=mid"),
        (["--band", "ultrasonic"], "TRANSMITTING band=ultrasonic f0=16200 f1=17200 (near-inaudible)", "band=ultrasonic"),
        (["--f0", "4200", "--f1", "5100"], "TRANSMITTING band=custom f0=4200 f1=5100 (audible)", "band=custom"),
    ]
    for idx, (tx_flags, expected_tx, expected_rx_band) in enumerate(cases):
        wav_path = tmp_path / f"clip_{idx}.wav"
        msg = f"BAND_OK_{idx}"
        rc_tx = airgap_main(
            ["tx", msg, *tx_flags, "--bit-ms", "30", "--save-wav", str(wav_path), "--no-play", "--no-color"]
        )
        assert rc_tx == 0
        tx_out = capsys.readouterr().out
        assert expected_tx in tx_out

        rx_flags = ["--band", "auto"] if "--f0" not in tx_flags else ["--f0", "4200", "--f1", "5100"]
        rc_rx = airgap_main(["rx", *rx_flags, "--bit-ms", "30", "--wav", str(wav_path), "--plain"])
        assert rc_rx == 0
        rx_out = capsys.readouterr().out
        assert f"text='{msg}'" in rx_out
        assert expected_rx_band in rx_out


def test_cli_precedence_cli_over_env_over_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_path = tmp_path / "stage.toml"
    cfg_path.write_text('[modem]\nband = "mid"\nbit_ms = 30\n', encoding="utf-8")
    monkeypatch.setenv("SONICSHIELD_CONFIG", str(cfg_path))

    # Config alone -> mid
    w_cfg = tmp_path / "cfg.wav"
    assert airgap_main(["tx", "CFG_MID", "--save-wav", str(w_cfg), "--no-play", "--no-color"]) == 0
    assert "TRANSMITTING band=mid f0=7200 f1=8100" in capsys.readouterr().out

    # Env overrides config -> ultrasonic
    monkeypatch.setenv("SONICSHIELD_BAND", "ultrasonic")
    w_env = tmp_path / "env.wav"
    assert airgap_main(["tx", "ENV_ULTRA", "--save-wav", str(w_env), "--no-play", "--no-color"]) == 0
    assert "TRANSMITTING band=ultrasonic f0=16200 f1=17200" in capsys.readouterr().out

    # CLI custom overrides env -> custom 3500/4500
    w_cli = tmp_path / "cli.wav"
    assert (
        airgap_main(
            [
                "tx",
                "CLI_CUST",
                "--f0",
                "3500",
                "--f1",
                "4500",
                "--save-wav",
                str(w_cli),
                "--no-play",
                "--no-color",
            ]
        )
        == 0
    )
    assert "TRANSMITTING band=custom f0=3500 f1=4500" in capsys.readouterr().out


def test_root_wrappers_work_without_and_with_band_flags(tmp_path: Path) -> None:
    wav_default = tmp_path / "wrap_def.wav"
    tx_def = subprocess.run(
        [sys.executable, str(ROOT_DIR / "airgap_tx.py"), "WRAP_DEF", "--save-wav", str(wav_default), "--no-play"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "TRANSMITTING band=audible f0=1800 f1=2600" in tx_def.stdout

    rx_def = subprocess.run(
        [sys.executable, str(ROOT_DIR / "airgap_rx.py"), "--wav", str(wav_default), "--plain"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "text='WRAP_DEF'" in rx_def.stdout

    wav_mid = tmp_path / "wrap_mid.wav"
    tx_mid = subprocess.run(
        [
            sys.executable,
            str(ROOT_DIR / "airgap_tx.py"),
            "WRAP_MID",
            "--band",
            "mid",
            "--save-wav",
            str(wav_mid),
            "--no-play",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "TRANSMITTING band=mid f0=7200 f1=8100" in tx_mid.stdout

    rx_mid = subprocess.run(
        [sys.executable, str(ROOT_DIR / "airgap_rx.py"), "--band", "auto", "--wav", str(wav_mid), "--plain"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "text='WRAP_MID'" in rx_mid.stdout
    assert "band=mid" in rx_mid.stdout


def test_preflight_pregen_monitor_check_and_sweep_bands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Preflight on mid + simulated device probe (--no-live-probe path & fake device check path)
    assert airgap_main(["preflight", "--band", "mid", "--no-live-probe", "--json"]) == 0
    pf_mid = json.loads(capsys.readouterr().out)
    pf_map = {c["name"]: c for c in pf_mid["checks"]}
    assert pf_map["dsp_loopback"]["status"] == "PASS"
    assert "mid(" in pf_map["dsp_loopback"]["detail"]

    # Pregen mid deck
    mid_deck = tmp_path / "mid_deck"
    assert (
        airgap_main(
            ["pregen", "--band", "mid", "--out-dir", str(mid_deck), "--bit-ms", "40", "--json"]
        )
        == 0
    )
    manifest = json.loads(capsys.readouterr().out)
    assert manifest["items"][0]["filename"] == "00_cal_mid.wav"
    assert manifest["items"][0]["mode"] == "mid"

    # Link check against mid calibration WAV
    assert airgap_main(["check", "--band", "mid", "--wav", str(mid_deck / "00_cal_mid.wav")]) == 0
    chk_out = capsys.readouterr().out
    assert "MID" in chk_out
    assert "GOOD" in chk_out
    assert "--band mid" in chk_out

    # Monitor mid WAV
    assert (
        airgap_main(
            [
                "monitor",
                "--band",
                "mid",
                "--bit-ms",
                "40",
                "--wav",
                str(mid_deck / "01_mid_hello.wav"),
                "--plain",
            ]
        )
        == 0
    )
    mon_out = capsys.readouterr().out
    assert "SONICSHIELD_MID_2026" in mon_out

    # Sweep with --band mid (1 trial, 1 scenario patched via JSON verification)
    cal_wav = tmp_path / "sw.wav"
    write_wav(cal_wav, synthesize_calibration_samples(MODE_PRESETS["mid"], tone_ms=300), 48000)
    assert read_wav(cal_wav)[0] == 48000
    assert (
        airgap_main(
            ["sweep", "--band", "mid", "--trials", "1", "--workers", "1", "--json", str(tmp_path / "sw.json")]
        )
        == 0
    )
    capsys.readouterr()
    sw_report = json.loads((tmp_path / "sw.json").read_text(encoding="utf-8"))
    assert sw_report["metadata"]["modes"] == ["mid"]
    assert sw_report["summary"]["modes"]["mid"]["total"] > 0


def test_preflight_fake_live_tone_probe(tmp_path: Path) -> None:
    """Simulate speaker+mic hardware with fake pw-play and parecord feeding real mid cal PCM."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    cal_wav = tmp_path / "cal_mid.wav"
    write_wav(cal_wav, synthesize_calibration_samples(MODE_PRESETS["mid"], tone_ms=250), 48000)

    pw_play = bin_dir / "pw-play"
    pw_play.write_text("#!/usr/bin/env python3\nimport sys\nsys.exit(0)\n", encoding="utf-8")
    pw_play.chmod(0o755)

    parecord = bin_dir / "parecord"
    parecord.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys, wave\n"
        "with wave.open(os.environ['PROBE_WAV'], 'rb') as wf:\n"
        "    data = wf.readframes(wf.getnframes())\n"
        "sys.stdout.buffer.write(data)\n"
        "sys.stdout.buffer.flush()\n",
        encoding="utf-8",
    )
    parecord.chmod(0o755)

    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ.get('PATH', '')}", "PROBE_WAV": str(cal_wav)}
    proc = subprocess.run(
        [sys.executable, str(ROOT_DIR / "preflight.py"), "--band", "mid", "--json"],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    checks = {c["name"]: c for c in data["checks"]}
    assert checks["dsp_loopback"]["status"] == "PASS"
    assert checks["speaker_mic_tones"]["status"] in ("PASS", "WARN")


@pytest.mark.parametrize(
    "argv",
    [
        ["tx", "HI", "--band", "invalid_band", "--no-play"],
        ["tx", "HI", "--band", "auto", "--no-play"],
        ["tx", "HI", "--band", "audible", "--f0", "4000", "--f1", "5000", "--no-play"],
        ["tx", "HI", "--band", "mid", "--mode", "audible", "--no-play"],
        ["tx", "HI", "--f0", "nan", "--f1", "2600", "--no-play"],
        ["tx", "HI", "--f0", "1800", "--f1", "inf", "--no-play"],
        ["tx", "HI", "--f0", "400", "--f1", "2000", "--no-play"],
        ["tx", "HI", "--f0", "1800", "--f1", "1900", "--bit-ms", "50", "--no-play"],
        ["tx", "HI", "--f0", "1800", "--no-play"],
        ["rx", "--band", "ultrasonic", "--sample-rate", "22050", "--plain"],
        ["rx", "--f0", "abc", "--f1", "2600", "--plain"],
        ["preflight", "--band", "mid", "--f0", "4000", "--f1", "5000"],
        ["monitor", "--band", "bogus"],
    ],
)
def test_cli_malformed_band_fuzz_never_crashes_or_hangs(argv: list[str]) -> None:
    proc = subprocess.run(
        [sys.executable, "-m", "sonicshield_lab.cli", *argv],
        env={**os.environ, "PYTHONPATH": str(ROOT_DIR / "src")},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 2
    assert proc.stderr.strip()
