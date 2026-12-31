"""Tests for TOML configuration loading, validation, overrides, and structured logging."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from sonicshield_lab.config import (
    SonicShieldConfig,
    default_config_path,
    dump_config_toml,
    load_config,
    save_config,
)
from sonicshield_lab.logging_config import PACKAGE_LOGGER_NAME, configure_logging


def test_config_roundtrip_and_env_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg_file = tmp_path / "custom.toml"
    cfg = SonicShieldConfig()
    cfg.modem.mode = "high"
    cfg.modem.bit_ms = 100
    cfg.modem.fec = True
    cfg.tx.volume = 0.65
    cfg.rx.snr = 3.5
    cfg.ui.no_color = True

    saved_path = save_config(cfg, cfg_file)
    assert saved_path == cfg_file
    assert "[modem]" in dump_config_toml(cfg)

    monkeypatch.setenv("SONICSHIELD_CONFIG", str(cfg_file))
    assert default_config_path() == cfg_file

    loaded = load_config(apply_env=False)
    assert loaded.modem.mode == "high"
    assert loaded.modem.bit_ms == 100
    assert loaded.modem.fec is True
    assert loaded.tx.volume == pytest.approx(0.65)
    assert loaded.rx.snr == pytest.approx(3.5)
    assert loaded.ui.no_color is True

    monkeypatch.setenv("SONICSHIELD_MODE", "audible")
    monkeypatch.setenv("SONICSHIELD_BIT_MS", "75")
    monkeypatch.setenv("SONICSHIELD_FEC", "false")
    overridden = load_config(cfg_file, apply_env=True)
    assert overridden.modem.mode == "audible"
    assert overridden.modem.bit_ms == 75
    assert overridden.modem.fec is False

    # Band & custom f0/f1 TOML roundtrip, 0o600 permissions, and SONICSHIELD_BAND/F0/F1 precedence.
    import os
    import stat

    band_cfg = SonicShieldConfig()
    band_cfg.modem.band = "mid"
    band_path = save_config(band_cfg, tmp_path / "band.toml")
    if os.name != "nt":
        assert stat.S_IMODE(os.stat(band_path).st_mode) == 0o600
    loaded_band = load_config(band_path, apply_env=False)
    assert loaded_band.resolved_band_defaults() == ("mid", None, None)

    monkeypatch.delenv("SONICSHIELD_MODE", raising=False)
    monkeypatch.setenv("SONICSHIELD_F0", "4200")
    monkeypatch.setenv("SONICSHIELD_F1", "5100")
    env_custom = load_config(band_path, apply_env=True)
    assert env_custom.resolved_band_defaults() == (None, 4200.0, 5100.0)

    monkeypatch.delenv("SONICSHIELD_F0")
    monkeypatch.delenv("SONICSHIELD_F1")
    custom_cfg = SonicShieldConfig()
    custom_cfg.modem.band = "custom"
    custom_cfg.modem.f0 = 4200.0
    custom_cfg.modem.f1 = 5100.0
    custom_path = save_config(custom_cfg, tmp_path / "custom_tones.toml")
    monkeypatch.setenv("SONICSHIELD_BAND", "ultrasonic")
    env_ultra = load_config(custom_path, apply_env=True)
    assert env_ultra.resolved_band_defaults() == ("ultrasonic", None, None)


def test_config_validation_rejects_bad_values(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[tx]\nvolume = 9.0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="tx.volume"):
        load_config(bad_toml, apply_env=False)

    with pytest.raises(FileNotFoundError):
        load_config(tmp_path / "missing.toml", apply_env=False)

    # Malformed band / f0 / f1 TOML & env fuzz inputs never crash or hang
    malformed_tomls = [
        '[modem]\nband = "unknown_band"\n',
        '[modem]\nband = "mid"\nf0 = 4200.0\nf1 = 5100.0\n',
        '[modem]\nband = "custom"\nf0 = 4200.0\n',
        '[modem]\nf0 = "not_a_number"\nf1 = 5100.0\n',
        '[modem]\nf0 = nan\nf1 = 5100.0\n',
        '[modem]\nf0 = 1800.0\nf1 = 1900.0\nbit_ms = 50\n',
        '[modem]\nband = "ultrasonic"\nsample_rate = 22050\n',
    ]
    for idx, content in enumerate(malformed_tomls):
        p = tmp_path / f"bad_{idx}.toml"
        p.write_text(content, encoding="utf-8")
        with pytest.raises(ValueError):
            load_config(p, apply_env=False)

    bad_envs = [
        {"SONICSHIELD_BAND": ""},
        {"SONICSHIELD_BAND": "bogus"},
        {"SONICSHIELD_BAND": "audible", "SONICSHIELD_F0": "4000", "SONICSHIELD_F1": "5000"},
        {"SONICSHIELD_F0": "notfloat", "SONICSHIELD_F1": "5000"},
        {"SONICSHIELD_F0": "inf", "SONICSHIELD_F1": "5000"},
        {"SONICSHIELD_F0": "4000"},
    ]
    monkeypatch.setenv("SONICSHIELD_CONFIG", str(tmp_path / "no_user_cfg.toml"))
    for env_map in bad_envs:
        for k, v in env_map.items():
            monkeypatch.setenv(k, v)
        with pytest.raises(ValueError):
            load_config(None, apply_env=True)
        for k in env_map:
            monkeypatch.delenv(k, raising=False)


def test_logging_configuration_and_zero_library_prints() -> None:
    pkg_logger = configure_logging(verbose=False)
    assert pkg_logger.name == PACKAGE_LOGGER_NAME
    assert pkg_logger.level == logging.WARNING

    pkg_logger_dbg = configure_logging(verbose=True)
    assert pkg_logger_dbg.level == logging.DEBUG

    src_root = Path(__file__).resolve().parent.parent / "src" / "sonicshield_lab"
    library_files = [
        src_root / "config.py",
        src_root / "logging_config.py",
        src_root / "core" / "modem.py",
        src_root / "audio" / "backends.py",
        src_root / "tui" / "ui_kit.py",
    ]
    for path in library_files:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"\bprint\s*\(", text), f"Unexpected print() in library module {path}"
