"""TOML configuration loading, validation, and environment-variable overrides."""

from __future__ import annotations

import contextlib
import logging
import math
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python 3.10 fallback
    import tomli as tomllib  # type: ignore[no-redef]

from sonicshield_lab.core.bands import (
    AUDIBLE_MAX_HZ,
    Band,
    band_from_frequency_mode,
    canonical_band_name,
    resolve_band,
    resolve_rx_bands,
)
from sonicshield_lab.core.modem import MODE_PRESETS, PROFILE_PRESETS

logger = logging.getLogger(__name__)

APP_CONFIG_DIR_NAME = "sonicshield-lab"
DEFAULT_CONFIG_FILENAME = "config.toml"
CONFIG_ENV_VAR = "SONICSHIELD_CONFIG"


@dataclass
class ModemConfig:
    """Modem signal and carrier defaults."""

    mode: str = "audible"
    band: str = ""
    f0: float | None = None
    f1: float | None = None
    sample_rate: int = 48000
    bit_ms: int = 50
    fec: bool = False
    profile: str = ""


@dataclass
class TxConfig:
    """Transmitter default parameters."""

    volume: float = 0.85
    delay: int = 0
    gap: float = 1.5
    playback_backend: str = "auto"


@dataclass
class RxConfig:
    """Receiver default parameters."""

    snr: float = 2.2
    capture_backend: str = "auto"
    source: str = ""
    check_seconds: int = 20


@dataclass
class UiConfig:
    """Terminal and presentation defaults."""

    no_color: bool = False


@dataclass
class MonitorConfig:
    """Defensive acoustic FSK monitor defaults."""

    scan: str = "all"
    confidence: float = 0.62
    cooldown: float = 2.0
    decode: bool = True
    log_jsonl: str = ""


@dataclass
class WebConfig:
    """Optional local web dashboard defaults."""

    host: str = "127.0.0.1"
    port: int = 8765


@dataclass
class SonicShieldConfig:
    """Resolved runtime configuration for SonicShield Lab."""

    modem: ModemConfig = field(default_factory=ModemConfig)
    tx: TxConfig = field(default_factory=TxConfig)
    rx: RxConfig = field(default_factory=RxConfig)
    ui: UiConfig = field(default_factory=UiConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    web: WebConfig = field(default_factory=WebConfig)

    def validate(self) -> SonicShieldConfig:
        """Validate configuration field types and safe bounds."""
        if self.modem.mode not in ("audible", "mid", "high", "auto"):
            raise ValueError(
                f"modem.mode must be 'audible', 'mid', 'high', or 'auto' (got {self.modem.mode!r})"
            )
        if isinstance(self.modem.sample_rate, bool) or not 8000 <= self.modem.sample_rate <= 192000:
            raise ValueError(f"modem.sample_rate must be 8000..192000 (got {self.modem.sample_rate})")
        if isinstance(self.modem.bit_ms, bool) or not 20 <= self.modem.bit_ms <= 500:
            raise ValueError(f"modem.bit_ms must be 20..500 (got {self.modem.bit_ms})")
        has_f0 = self.modem.f0 is not None
        has_f1 = self.modem.f1 is not None
        raw_band = self.modem.band.strip().lower() if isinstance(self.modem.band, str) else ""
        if not isinstance(self.modem.band, str):
            raise ValueError(f"modem.band must be a string (got {self.modem.band!r})")
        if raw_band and raw_band != "custom" and (has_f0 or has_f1):
            raise ValueError("modem.band preset cannot be combined with modem.f0/modem.f1")
        if raw_band == "custom" and not (has_f0 and has_f1):
            raise ValueError("modem.band='custom' requires both modem.f0 and modem.f1")
        if has_f0 or has_f1:
            resolve_band(
                name=None,
                f0=self.modem.f0,
                f1=self.modem.f1,
                sample_rate=self.modem.sample_rate,
                bit_ms=self.modem.bit_ms,
                emit_warnings=False,
            )
        elif raw_band:
            canon = canonical_band_name(raw_band)
            if canon == "auto":
                resolve_rx_bands(
                    "auto",
                    sample_rate=self.modem.sample_rate,
                    bit_ms=self.modem.bit_ms,
                    emit_warnings=False,
                )
            else:
                resolve_band(
                    canon,
                    sample_rate=self.modem.sample_rate,
                    bit_ms=self.modem.bit_ms,
                    emit_warnings=False,
                )
        if self.modem.profile not in ("", *PROFILE_PRESETS):
            raise ValueError(
                f"modem.profile must be '' or one of {sorted(PROFILE_PRESETS)} (got {self.modem.profile!r})"
            )
        if not 0.01 <= self.tx.volume <= 1.0:
            raise ValueError(f"tx.volume must be 0.01..1.0 (got {self.tx.volume})")
        if not 0 <= self.tx.delay <= 3600:
            raise ValueError(f"tx.delay must be 0..3600 (got {self.tx.delay})")
        if not 0.0 <= self.tx.gap <= 3600.0:
            raise ValueError(f"tx.gap must be 0.0..3600.0 (got {self.tx.gap})")
        if not 1.0 <= self.rx.snr <= 20.0:
            raise ValueError(f"rx.snr must be 1.0..20.0 (got {self.rx.snr})")
        if not 3 <= self.rx.check_seconds <= 300:
            raise ValueError(f"rx.check_seconds must be 3..300 (got {self.rx.check_seconds})")
        if self.monitor.scan not in ("all", "audible", "mid", "ultrasonic"):
            raise ValueError(
                f"monitor.scan must be 'all', 'audible', 'mid', or 'ultrasonic' (got {self.monitor.scan!r})"
            )
        if not 0.2 <= self.monitor.confidence <= 0.99:
            raise ValueError(f"monitor.confidence must be 0.20..0.99 (got {self.monitor.confidence})")
        if not 0.2 <= self.monitor.cooldown <= 60.0:
            raise ValueError(f"monitor.cooldown must be 0.2..60.0 (got {self.monitor.cooldown})")
        if not self.web.host.strip():
            raise ValueError("web.host must not be empty")
        if not 1 <= self.web.port <= 65535:
            raise ValueError(f"web.port must be 1..65535 (got {self.web.port})")
        return self

    def resolved_band_defaults(self, *, for_rx: bool = False) -> tuple[str | None, float | None, float | None]:
        """Return effective ``(band_name, f0, f1)`` defaults from config."""
        if self.modem.f0 is not None or self.modem.f1 is not None:
            return None, self.modem.f0, self.modem.f1
        raw_band = self.modem.band.strip().lower()
        if raw_band and raw_band != "custom":
            return raw_band, None, None
        raw_mode = self.modem.mode.strip().lower()
        if raw_mode == "auto":
            return ("auto" if for_rx else "audible"), None, None
        if raw_mode in MODE_PRESETS:
            b: Band = band_from_frequency_mode(MODE_PRESETS[raw_mode])
            return b.name, None, None
        return ("auto" if for_rx else "audible"), None, None

    @property
    def modem_is_audible_default(self) -> bool:
        """Return whether resolved default config band is audible (< 14 kHz)."""
        bname, f0, f1 = self.resolved_band_defaults(for_rx=False)
        if f0 is not None and f1 is not None:
            return max(f0, f1) < AUDIBLE_MAX_HZ
        return bname not in ("high", "ultrasonic")


def default_config_dir() -> Path:
    """Return platform-standard user configuration directory."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / APP_CONFIG_DIR_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_CONFIG_DIR_NAME
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / APP_CONFIG_DIR_NAME


def default_config_path() -> Path:
    """Return full default TOML config file path (honors ``SONICSHIELD_CONFIG``)."""
    env_path = os.environ.get(CONFIG_ENV_VAR)
    if env_path:
        return Path(env_path).expanduser()
    return default_config_dir() / DEFAULT_CONFIG_FILENAME


def _parse_bool(raw: Any, field_name: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in ("1", "true", "yes", "on"):
            return True
        if val in ("0", "false", "no", "off"):
            return False
    raise ValueError(f"{field_name} must be a boolean, got {raw!r}")


def _parse_int(raw: Any, field_name: str) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"{field_name} must be an integer, got {raw!r}")
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be an integer, got {raw!r}") from exc


def _parse_float(raw: Any, field_name: str) -> float:
    if isinstance(raw, bool):
        raise ValueError(f"{field_name} must be a number, got {raw!r}")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a number, got {raw!r}") from exc
    if not math.isfinite(val):
        raise ValueError(f"{field_name} must be finite, got {raw!r}")
    return val


def _apply_toml_mapping(cfg: SonicShieldConfig, data: dict[str, Any]) -> None:
    modem = data.get("modem", {})
    if isinstance(modem, dict):
        toml_has_band = "band" in modem
        toml_has_f0 = "f0" in modem
        toml_has_f1 = "f1" in modem
        if toml_has_band:
            band_raw = modem["band"]
            if not isinstance(band_raw, str):
                raise ValueError(f"modem.band must be a string (got {band_raw!r})")
            cfg.modem.band = band_raw.strip().lower()
        if toml_has_f0:
            cfg.modem.f0 = _parse_float(modem["f0"], "modem.f0")
        if toml_has_f1:
            cfg.modem.f1 = _parse_float(modem["f1"], "modem.f1")
        if "mode" in modem:
            cfg.modem.mode = str(modem["mode"]).strip().lower()
        if "sample_rate" in modem:
            cfg.modem.sample_rate = _parse_int(modem["sample_rate"], "modem.sample_rate")
        if "bit_ms" in modem:
            cfg.modem.bit_ms = _parse_int(modem["bit_ms"], "modem.bit_ms")
        if "fec" in modem:
            cfg.modem.fec = _parse_bool(modem["fec"], "modem.fec")
        if "profile" in modem:
            cfg.modem.profile = str(modem["profile"]).strip().lower()

    tx = data.get("tx", {})
    if isinstance(tx, dict):
        if "volume" in tx:
            cfg.tx.volume = _parse_float(tx["volume"], "tx.volume")
        if "delay" in tx:
            cfg.tx.delay = _parse_int(tx["delay"], "tx.delay")
        if "gap" in tx:
            cfg.tx.gap = _parse_float(tx["gap"], "tx.gap")
        if "playback_backend" in tx:
            cfg.tx.playback_backend = str(tx["playback_backend"]).strip()

    rx = data.get("rx", {})
    if isinstance(rx, dict):
        if "snr" in rx:
            cfg.rx.snr = _parse_float(rx["snr"], "rx.snr")
        if "capture_backend" in rx:
            cfg.rx.capture_backend = str(rx["capture_backend"]).strip()
        if "source" in rx:
            cfg.rx.source = str(rx["source"]).strip()
        if "check_seconds" in rx:
            cfg.rx.check_seconds = _parse_int(rx["check_seconds"], "rx.check_seconds")

    ui = data.get("ui", {})
    if isinstance(ui, dict) and "no_color" in ui:
        cfg.ui.no_color = _parse_bool(ui["no_color"], "ui.no_color")

    mon = data.get("monitor", {})
    if isinstance(mon, dict):
        if "scan" in mon:
            cfg.monitor.scan = str(mon["scan"]).strip().lower()
        if "confidence" in mon:
            cfg.monitor.confidence = _parse_float(mon["confidence"], "monitor.confidence")
        if "cooldown" in mon:
            cfg.monitor.cooldown = _parse_float(mon["cooldown"], "monitor.cooldown")
        if "decode" in mon:
            cfg.monitor.decode = _parse_bool(mon["decode"], "monitor.decode")
        if "log_jsonl" in mon:
            cfg.monitor.log_jsonl = str(mon["log_jsonl"]).strip()

    web = data.get("web", {})
    if isinstance(web, dict):
        if "host" in web:
            cfg.web.host = str(web["host"]).strip()
        if "port" in web:
            cfg.web.port = _parse_int(web["port"], "web.port")


def _apply_env_overrides(cfg: SonicShieldConfig) -> None:
    env = os.environ
    env_band = "SONICSHIELD_BAND" in env
    env_mode = "SONICSHIELD_MODE" in env
    env_f0 = "SONICSHIELD_F0" in env
    env_f1 = "SONICSHIELD_F1" in env

    if env_band:
        raw_band = env["SONICSHIELD_BAND"].strip().lower()
        if not raw_band:
            raise ValueError("SONICSHIELD_BAND must not be empty")
        if raw_band != "custom" and (env_f0 or env_f1):
            raise ValueError("SONICSHIELD_BAND preset cannot be combined with SONICSHIELD_F0/SONICSHIELD_F1")
        cfg.modem.band = raw_band
        if raw_band != "custom":
            cfg.modem.f0 = None
            cfg.modem.f1 = None
    elif env_f0 or env_f1:
        cfg.modem.band = "custom"
    elif env_mode:
        cfg.modem.band = ""
        cfg.modem.f0 = None
        cfg.modem.f1 = None

    if env_f0:
        cfg.modem.f0 = _parse_float(env["SONICSHIELD_F0"], "SONICSHIELD_F0")
    if env_f1:
        cfg.modem.f1 = _parse_float(env["SONICSHIELD_F1"], "SONICSHIELD_F1")
    if env_mode:
        cfg.modem.mode = env["SONICSHIELD_MODE"].strip().lower()
    if "SONICSHIELD_SAMPLE_RATE" in env:
        cfg.modem.sample_rate = _parse_int(env["SONICSHIELD_SAMPLE_RATE"], "SONICSHIELD_SAMPLE_RATE")
    if "SONICSHIELD_BIT_MS" in env:
        cfg.modem.bit_ms = _parse_int(env["SONICSHIELD_BIT_MS"], "SONICSHIELD_BIT_MS")
    if "SONICSHIELD_FEC" in env:
        cfg.modem.fec = _parse_bool(env["SONICSHIELD_FEC"], "SONICSHIELD_FEC")
    if "SONICSHIELD_PROFILE" in env:
        cfg.modem.profile = env["SONICSHIELD_PROFILE"].strip().lower()
    if "SONICSHIELD_VOLUME" in env:
        cfg.tx.volume = _parse_float(env["SONICSHIELD_VOLUME"], "SONICSHIELD_VOLUME")
    if "SONICSHIELD_DELAY" in env:
        cfg.tx.delay = _parse_int(env["SONICSHIELD_DELAY"], "SONICSHIELD_DELAY")
    if "SONICSHIELD_GAP" in env:
        cfg.tx.gap = _parse_float(env["SONICSHIELD_GAP"], "SONICSHIELD_GAP")
    if "SONICSHIELD_PLAYBACK_BACKEND" in env:
        cfg.tx.playback_backend = env["SONICSHIELD_PLAYBACK_BACKEND"].strip()
    if "SONICSHIELD_SNR" in env:
        cfg.rx.snr = _parse_float(env["SONICSHIELD_SNR"], "SONICSHIELD_SNR")
    if "SONICSHIELD_CAPTURE_BACKEND" in env:
        cfg.rx.capture_backend = env["SONICSHIELD_CAPTURE_BACKEND"].strip()
    if "SONICSHIELD_CAPTURE_SOURCE" in env:
        cfg.rx.source = env["SONICSHIELD_CAPTURE_SOURCE"].strip()
    if "SONICSHIELD_CHECK_SECONDS" in env:
        cfg.rx.check_seconds = _parse_int(env["SONICSHIELD_CHECK_SECONDS"], "SONICSHIELD_CHECK_SECONDS")
    if "SONICSHIELD_NO_COLOR" in env:
        cfg.ui.no_color = _parse_bool(env["SONICSHIELD_NO_COLOR"], "SONICSHIELD_NO_COLOR")
    if "SONICSHIELD_MONITOR_SCAN" in env:
        cfg.monitor.scan = env["SONICSHIELD_MONITOR_SCAN"].strip().lower()
    if "SONICSHIELD_MONITOR_CONFIDENCE" in env:
        cfg.monitor.confidence = _parse_float(env["SONICSHIELD_MONITOR_CONFIDENCE"], "SONICSHIELD_MONITOR_CONFIDENCE")
    if "SONICSHIELD_MONITOR_COOLDOWN" in env:
        cfg.monitor.cooldown = _parse_float(env["SONICSHIELD_MONITOR_COOLDOWN"], "SONICSHIELD_MONITOR_COOLDOWN")
    if "SONICSHIELD_MONITOR_DECODE" in env:
        cfg.monitor.decode = _parse_bool(env["SONICSHIELD_MONITOR_DECODE"], "SONICSHIELD_MONITOR_DECODE")
    if "SONICSHIELD_MONITOR_LOG_JSONL" in env:
        cfg.monitor.log_jsonl = env["SONICSHIELD_MONITOR_LOG_JSONL"].strip()
    if "SONICSHIELD_WEB_HOST" in env:
        cfg.web.host = env["SONICSHIELD_WEB_HOST"].strip()
    if "SONICSHIELD_WEB_PORT" in env:
        cfg.web.port = _parse_int(env["SONICSHIELD_WEB_PORT"], "SONICSHIELD_WEB_PORT")


def load_config(config_path: Path | None = None, *, apply_env: bool = True) -> SonicShieldConfig:
    """Load config from TOML file (if present) and apply environment overrides."""
    cfg = SonicShieldConfig()
    resolved = config_path.expanduser() if config_path is not None else default_config_path()

    if resolved.exists():
        logger.debug("Loading TOML configuration from %s", resolved)
        with resolved.open("rb") as fh:
            data = tomllib.load(fh)
        if isinstance(data, dict):
            _apply_toml_mapping(cfg, data)
    elif config_path is not None:
        raise FileNotFoundError(f"Configuration file not found: {resolved}")

    if apply_env:
        _apply_env_overrides(cfg)

    return cfg.validate()


def _toml_quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def dump_config_toml(cfg: SonicShieldConfig) -> str:
    """Serialize configuration to TOML text using stdlib only."""
    cfg.validate()
    raw = asdict(cfg)
    lines: list[str] = ["# SonicShield Lab configuration"]
    for section, mapping in raw.items():
        lines.append("")
        lines.append(f"[{section}]")
        for key, value in mapping.items():
            if value is None:
                continue
            if isinstance(value, bool):
                encoded = "true" if value else "false"
            elif isinstance(value, (int, float)):
                encoded = repr(value)
            else:
                encoded = _toml_quote(str(value))
            lines.append(f"{key} = {encoded}")
    lines.append("")
    return "\n".join(lines)


def save_config(cfg: SonicShieldConfig, config_path: Path | None = None) -> Path:
    """Write validated configuration as TOML to ``config_path`` (or default path)."""
    target = config_path.expanduser() if config_path is not None else default_config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(dump_config_toml(cfg), encoding="utf-8")
    if sys.platform != "win32":
        with contextlib.suppress(OSError):
            os.chmod(target, 0o600)
    logger.info("Saved configuration to %s", target)
    return target
