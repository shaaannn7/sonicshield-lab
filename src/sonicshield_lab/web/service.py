"""Thread-safe DSP & audio engine backing the SonicShield Lab local web dashboard."""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import io
import ipaddress
import logging
import math
import tempfile
import threading
import time
import wave
from collections import deque
from pathlib import Path
from typing import Any

import numpy as np

from sonicshield_lab import __version__
from sonicshield_lab.audio.backends import (
    AudioBackendError,
    AudioBackendUnavailable,
    CaptureBackend,
    resolve_capture_backend,
    resolve_playback_backend,
)
from sonicshield_lab.core.bands import (
    AUDIBLE_MAX_HZ,
    BAND_PRESETS,
    NYQUIST_SAFETY_RATIO,
    WARN_ROLLOFF_HZ,
    Band,
    collect_band_warnings,
    min_tone_separation_hz,
    resolve_band,
    resolve_rx_bands,
)
from sonicshield_lab.core.detector import (
    DEFAULT_SCAN_BANDS,
    AcousticMonitor,
    BandScanSpec,
    MonitorAlert,
)
from sonicshield_lab.core.link import BandCheck, classify_link, pcm_levels
from sonicshield_lab.core.modem import (
    MODE_PRESETS,
    PROFILE_PRESETS,
    BandMetrics,
    FrequencyMode,
    ReceiverEvent,
    ReplayGuard,
    StreamDemodulator,
    encode_message_frames,
    estimate_airtime_sec,
    synthesize_calibration_samples,
    synthesize_fsk_samples,
    write_wav,
)
from sonicshield_lab.tui.ui_kit import printable_text

logger = logging.getLogger(__name__)

SPECTRUM_BINS = 80
SPECTRUM_MAX_HZ = 22500.0
MAX_WAV_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_WAV_DURATION_SEC = 60.0
MAX_TX_PAYLOAD_BYTES = 512
DEMO_PRESETS: tuple[str, ...] = ("audible_demo", "high_fec_demo", "attack_sim")


def is_loopback_host(host: str) -> bool:
    """Return True if ``host`` resolves statically to a loopback interface."""
    cleaned = host.strip().lower()
    if cleaned in ("localhost", "127.0.0.1", "::1"):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _now_hms() -> str:
    return datetime.datetime.now().strftime("%H:%M:%S")


def _select_modes(
    mode_name: str,
    *,
    sample_rate: int = 48000,
    bit_ms: int = 50,
    f0: float | None = None,
    f1: float | None = None,
) -> list[FrequencyMode]:
    if f0 is not None or f1 is not None:
        eff_name = None if mode_name in ("custom", "") else mode_name
        band = resolve_band(eff_name, f0=f0, f1=f1, sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)
        return [band.to_frequency_mode()]
    if mode_name == "auto":
        return [
            b.to_frequency_mode(legacy_high_name=True)
            for b in resolve_rx_bands("auto", sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)
        ]
    if mode_name == "high":
        return [resolve_band("ultrasonic", sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False).to_frequency_mode(legacy_high_name=True)]
    if mode_name in ("audible", "normal", "mid", "ultrasonic"):
        band = resolve_band(mode_name, sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)
        return [band.to_frequency_mode()]
    raise ValueError(
        f"Unsupported band/mode {mode_name!r}; expected 'auto', 'audible', 'mid', 'ultrasonic', 'high', or 'custom'"
    )


def _select_scan_bands(scan_name: str) -> tuple[BandScanSpec, ...]:
    if scan_name == "all":
        return DEFAULT_SCAN_BANDS
    matched = tuple(spec for spec in DEFAULT_SCAN_BANDS if spec.name == scan_name)
    if not matched:
        raise ValueError(f"Unsupported scan scope {scan_name!r}; expected 'all', 'audible', 'mid', or 'ultrasonic'")
    return matched


def compute_spectrum_bins(
    samples: np.ndarray,
    sample_rate: int,
    *,
    bins: int = SPECTRUM_BINS,
    max_hz: float = SPECTRUM_MAX_HZ,
) -> list[float]:
    """Compute bounded ``[-95.0, 0.0]`` dBFS peak bins across ``[0, max_hz]`` Hz."""
    if samples.size == 0:
        return [-95.0] * bins

    arr = np.asarray(samples, dtype=np.float64)
    arr = np.nan_to_num(arr, nan=0.0, posinf=0.0, neginf=0.0)
    nfft = max(2048, int(2 ** math.ceil(math.log2(max(arr.size, 512)))))
    if arr.size < nfft:
        windowed = np.zeros(nfft, dtype=np.float64)
        win = np.hanning(arr.size) if arr.size > 1 else np.ones(1, dtype=np.float64)
        windowed[: arr.size] = arr * win
        norm = max(float(np.sum(win)), 1.0)
    else:
        seg = arr[-nfft:]
        win = np.hanning(nfft)
        windowed = seg * win
        norm = max(float(np.sum(win)), 1.0)

    mag = (2.0 / norm) * np.abs(np.fft.rfft(windowed))
    freqs = np.fft.rfftfreq(nfft, d=1.0 / float(sample_rate))
    bin_edges = np.linspace(0.0, min(max_hz, sample_rate / 2.0), bins + 1)

    result: list[float] = []
    for idx in range(bins):
        lo = bin_edges[idx]
        hi = bin_edges[idx + 1]
        mask = (freqs >= lo) & (freqs <= hi if idx == bins - 1 else freqs < hi)
        if np.any(mask):
            peak = float(np.max(mag[mask]))
        else:
            nearest = int(np.argmin(np.abs(freqs - 0.5 * (lo + hi))))
            peak = float(mag[nearest])
        db = 20.0 * math.log10(max(peak, 1e-5))
        result.append(round(max(-95.0, min(0.0, db)), 2))
    return result


class DashboardEngine:
    """Central synchronous/thread-safe DSP state engine for the web UI and tests."""

    def __init__(
        self,
        *,
        sample_rate: int = 48000,
        mode: str = "auto",
        band: str | None = None,
        f0: float | None = None,
        f1: float | None = None,
        profile: str | None = None,
        bit_ms: int | None = None,
        fec: bool | None = None,
        snr: float = 2.2,
        scan: str = "all",
        confidence: float = 0.62,
        cooldown: float = 2.0,
        auth_key: bytes | None = None,
        host: str = "127.0.0.1",
    ) -> None:
        self._lock = threading.RLock()
        self.sample_rate = sample_rate
        self.snr = snr
        self.scan = scan
        self.confidence = confidence
        self.cooldown = cooldown
        self.auth_key = auth_key
        self.host = host
        self.loopback_only = is_loopback_host(host)

        if profile:
            if profile not in PROFILE_PRESETS:
                raise ValueError(f"Unknown profile {profile!r}")
            preset = PROFILE_PRESETS[profile]
            self.profile = profile
            self.bit_ms = preset.bit_ms if bit_ms is None else bit_ms
            self.fec = preset.fec if fec is None else fec
        else:
            self.profile = ""
            self.bit_ms = 50 if bit_ms is None else bit_ms
            self.fec = False if fec is None else fec

        if f0 is not None or f1 is not None:
            resolved = resolve_band(None, f0=f0, f1=f1, sample_rate=sample_rate, bit_ms=self.bit_ms, emit_warnings=False)
            self.band = "custom"
            self.mode = "custom"
            self.f0: float | None = resolved.f0
            self.f1: float | None = resolved.f1
        else:
            chosen = band if band is not None else mode
            norm = chosen.strip().lower()
            if norm == "high":
                self.band = "ultrasonic"
                self.mode = "high"
            elif norm == "normal":
                self.band = "audible"
                self.mode = "audible"
            elif norm == "auto":
                self.band = "auto"
                self.mode = "auto"
            else:
                b_obj = resolve_band(norm, sample_rate=sample_rate, bit_ms=self.bit_ms, emit_warnings=False)
                self.band = b_obj.name
                self.mode = b_obj.name
            self.f0 = None
            self.f1 = None

        self.level_db: float = -96.0
        self.peak_db: float = -96.0
        self.level_warn: str = ""
        self.spectrum_bins: list[float] = [-95.0] * SPECTRUM_BINS
        self.spectrum_hz: list[float] = [
            round((idx + 0.5) * (SPECTRUM_MAX_HZ / SPECTRUM_BINS), 1) for idx in range(SPECTRUM_BINS)
        ]

        self.status: str = "LISTENING"
        self.active_mode: str = ""
        self.partial_text: str = ""
        self.byte_index: int = 0
        self.expected_len: int = 0
        self.last_payload: str = ""
        self.last_integrity: str = ""
        self.last_badge: str = ""
        self.status_updated_mono: float = 0.0
        self.tx_active: bool = False
        self.tx_banner: str = ""

        self.messages: deque[dict[str, Any]] = deque(maxlen=100)
        self.alerts: deque[dict[str, Any]] = deque(maxlen=100)
        self.last_check: dict[str, Any] | None = None
        self.msg_seq: int = 0
        self.alert_seq: int = 0
        self.auth_counter: int = 1

        self.capture_running: bool = False
        self.capture_source: str = ""
        self.capture_error: str = ""
        self._capture_stop = threading.Event()
        self._capture_thread: threading.Thread | None = None

        self._subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()
        self._rebuild_dsp()

    def _active_bands_list(self) -> list[Band]:
        if self.band == "custom" and self.f0 is not None and self.f1 is not None:
            return [resolve_band(None, f0=self.f0, f1=self.f1, sample_rate=self.sample_rate, bit_ms=self.bit_ms, emit_warnings=False)]
        return resolve_rx_bands(self.band, sample_rate=self.sample_rate, bit_ms=self.bit_ms, emit_warnings=False)

    def _rebuild_dsp(self) -> None:
        legacy_high = self.mode in ("high", "auto")
        modes = [
            b.to_frequency_mode(legacy_high_name=legacy_high)
            for b in self._active_bands_list()
        ]
        bands = _select_scan_bands(self.scan)
        self.replay_guard = ReplayGuard()
        self.demod = StreamDemodulator(
            modes,
            sample_rate=self.sample_rate,
            bit_ms=self.bit_ms,
            snr_threshold=self.snr,
            spectrum_bars=16,
            exclusive_lock=True,
            auth_key=self.auth_key,
            replay_guard=self.replay_guard,
            assemble_multiframe=True,
        )
        self.band_checks = [BandCheck(mode=d.mode) for d in self.demod.demodulators]
        for demodulator, checker in zip(self.demod.demodulators, self.band_checks, strict=True):
            demodulator.metrics_sink = checker.feed
        self.monitor = AcousticMonitor(
            sample_rate=self.sample_rate,
            scan_bands=bands,
            confidence_threshold=self.confidence,
            cooldown_sec=self.cooldown,
            decode_protocol=False,  # Web UI runs StreamDemodulator directly with full UI controls
            decode_bit_ms=self.bit_ms,
            decode_modes=modes,
            auth_key=self.auth_key,
        )

    def subscribe(self, loop: asyncio.AbstractEventLoop) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
        with self._lock:
            self._subscribers.add((loop, queue))
        return queue

    def unsubscribe(self, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard((loop, queue))

    def _broadcast(self, payload: dict[str, Any]) -> None:
        with self._lock:
            subs = list(self._subscribers)
        for loop, queue in subs:
            if loop.is_closed():
                self.unsubscribe(loop, queue)
                continue

            def _enqueue(q: asyncio.Queue[dict[str, Any]] = queue, item: dict[str, Any] = payload) -> None:
                if q.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        q.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    q.put_nowait(item)

            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_enqueue)

    def _record_message(self, entry: dict[str, Any]) -> None:
        self.msg_seq += 1
        entry["id"] = self.msg_seq
        self.messages.appendleft(entry)

    def _record_alert(self, alert: MonitorAlert) -> dict[str, Any]:
        self.alert_seq += 1
        data = alert.to_dict()
        data["id"] = self.alert_seq
        data["ts_hms"] = _now_hms()
        self.alerts.appendleft(data)
        return data

    def _band_metrics_snapshot(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for demodulator in self.demod.demodulators:
            m: BandMetrics = demodulator.latest_metrics
            band_state = "LOCKED" if demodulator.is_locked else ("SIGNAL" if m.snr >= self.snr else "SEARCH")
            out.append(
                {
                    "name": demodulator.mode.name,
                    "f0_hz": demodulator.mode.f0,
                    "f1_hz": demodulator.mode.f1,
                    "state": band_state,
                    "snr": round(float(m.snr), 2),
                    "snr0": round(float(m.snr0), 2),
                    "snr1": round(float(m.snr1), 2),
                    "tone": 1 if m.e1 >= m.e0 else 0,
                    "e0": round(float(m.e0), 6),
                    "e1": round(float(m.e1), 6),
                }
            )
        return out

    def _monitor_bands_snapshot(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for det in self.monitor.detectors:
            st = det.latest_status
            out.append(
                {
                    "name": det.spec.name,
                    "low_hz": det.spec.low_hz,
                    "high_hz": det.spec.high_hz,
                    "peak_hz": round(float(st.peak_hz), 1),
                    "confidence": round(float(st.last_confidence), 3),
                    "snr_db": round(float(st.snr_db), 1),
                    "active_pair": list(st.active_pair) if st.active_pair is not None else None,
                }
            )
        return out

    def _active_markers_snapshot(self) -> list[dict[str, Any]]:
        return [
            {
                "name": d.mode.name,
                "f0_hz": d.mode.f0,
                "f1_hz": d.mode.f1,
                "audible": max(d.mode.f0, d.mode.f1) < AUDIBLE_MAX_HZ,
            }
            for d in self.demod.demodulators
        ]

    def _band_warnings_snapshot(self) -> list[str]:
        out: list[str] = []
        for b in self._active_bands_list():
            for w in collect_band_warnings(b, sample_rate=self.sample_rate):
                if w not in out:
                    out.append(w)
        return out

    def snapshot(self) -> dict[str, Any]:
        """Return full JSON-serializable state snapshot."""
        with self._lock:
            return {
                "type": "snapshot",
                "version": __version__,
                "host": self.host,
                "loopback_only": self.loopback_only,
                "sample_rate": self.sample_rate,
                "profile": self.profile or "custom",
                "profiles": {
                    name: {
                        "bit_ms": p.bit_ms,
                        "fec": p.fec,
                        "label": p.label,
                        "description": p.description,
                    }
                    for name, p in PROFILE_PRESETS.items()
                },
                "band": self.band,
                "mode": self.mode,
                "f0_hz": self.f0,
                "f1_hz": self.f1,
                "active_markers": self._active_markers_snapshot(),
                "band_presets": {
                    key: {
                        "name": b.name,
                        "f0_hz": b.f0,
                        "f1_hz": b.f1,
                        "description": b.description,
                        "audible": b.audible,
                    }
                    for key, b in BAND_PRESETS.items()
                },
                "band_bounds": {
                    "min_hz": 500.0,
                    "max_hz": 22500.0,
                    "nyquist_limit_hz": round(NYQUIST_SAFETY_RATIO * self.sample_rate, 1),
                    "min_sep_hz": min_tone_separation_hz(self.bit_ms),
                    "warn_rolloff_hz": WARN_ROLLOFF_HZ,
                    "audible_max_hz": AUDIBLE_MAX_HZ,
                },
                "band_warnings": self._band_warnings_snapshot(),
                "tx_active": self.tx_active,
                "tx_banner": self.tx_banner,
                "bit_ms": self.bit_ms,
                "fec": self.fec,
                "snr": self.snr,
                "scan": self.scan,
                "confidence": self.confidence,
                "has_auth_key": self.auth_key is not None,
                "level_db": round(self.level_db, 1),
                "peak_db": round(self.peak_db, 1),
                "level_warn": self.level_warn,
                "status": self.status,
                "active_mode": self.active_mode,
                "partial_text": self.partial_text,
                "byte_index": self.byte_index,
                "expected_len": self.expected_len,
                "last_payload": self.last_payload,
                "last_integrity": self.last_integrity,
                "last_badge": self.last_badge,
                "spectrum_hz": list(self.spectrum_hz),
                "spectrum_db": list(self.spectrum_bins),
                "bands": self._band_metrics_snapshot(),
                "monitor_bands": self._monitor_bands_snapshot(),
                "last_check": self.last_check,
                "capture_running": self.capture_running,
                "capture_source": self.capture_source,
                "capture_error": self.capture_error,
                "messages": list(self.messages),
                "alerts": list(self.alerts),
                "demo_presets": list(DEMO_PRESETS),
                "limits": {
                    "max_wav_bytes": MAX_WAV_UPLOAD_BYTES,
                    "max_wav_sec": MAX_WAV_DURATION_SEC,
                    "max_tx_bytes": MAX_TX_PAYLOAD_BYTES,
                },
            }

    def telemetry_tick(self, new_messages: list[dict[str, Any]], new_alerts: list[dict[str, Any]]) -> dict[str, Any]:
        """Return compact incremental telemetry tick for WebSocket subscribers."""
        with self._lock:
            return {
                "type": "telemetry",
                "ts_hms": _now_hms(),
                "profile": self.profile or "custom",
                "band": self.band,
                "mode": self.mode,
                "f0_hz": self.f0,
                "f1_hz": self.f1,
                "active_markers": self._active_markers_snapshot(),
                "tx_active": self.tx_active,
                "tx_banner": self.tx_banner,
                "bit_ms": self.bit_ms,
                "fec": self.fec,
                "scan": self.scan,
                "level_db": round(self.level_db, 1),
                "peak_db": round(self.peak_db, 1),
                "level_warn": self.level_warn,
                "status": self.status,
                "active_mode": self.active_mode,
                "partial_text": self.partial_text,
                "byte_index": self.byte_index,
                "expected_len": self.expected_len,
                "last_payload": self.last_payload,
                "last_integrity": self.last_integrity,
                "last_badge": self.last_badge,
                "spectrum_db": list(self.spectrum_bins),
                "bands": self._band_metrics_snapshot(),
                "monitor_bands": self._monitor_bands_snapshot(),
                "capture_running": self.capture_running,
                "new_messages": new_messages,
                "new_alerts": new_alerts,
            }

    def update_profile(
        self,
        *,
        profile: str | None = None,
        band: str | None = None,
        f0: float | None = None,
        f1: float | None = None,
        mode: str | None = None,
        bit_ms: int | None = None,
        fec: bool | None = None,
        scan: str | None = None,
        confidence: float | None = None,
    ) -> dict[str, Any]:
        """Update DSP preset/band parameters cleanly and rebuild active demodulators."""
        with self._lock:
            new_profile = self.profile
            new_bit_ms = self.bit_ms
            new_fec = self.fec
            if profile is not None and profile != "" and profile != "custom":
                if profile not in PROFILE_PRESETS:
                    raise ValueError(f"Unknown profile {profile!r}")
                preset = PROFILE_PRESETS[profile]
                new_profile = profile
                new_bit_ms = preset.bit_ms
                new_fec = preset.fec
            elif profile in ("", "custom"):
                new_profile = ""

            if bit_ms is not None:
                if not 20 <= bit_ms <= 500:
                    raise ValueError(f"bit_ms must be 20..500 (got {bit_ms})")
                new_bit_ms = bit_ms
                new_profile = ""
            if fec is not None:
                new_fec = bool(fec)
                if profile is None:
                    new_profile = ""

            if band is not None and mode is not None:
                raise ValueError("Pass either band or mode, not both")

            new_band = self.band
            new_mode = self.mode
            new_f0 = self.f0
            new_f1 = self.f1

            if f0 is not None or f1 is not None:
                if band is not None and band != "custom":
                    raise ValueError("Cannot combine preset band with custom f0/f1")
                if mode is not None:
                    raise ValueError("Cannot combine mode with custom f0/f1")
                resolved = resolve_band(
                    None, f0=f0, f1=f1, sample_rate=self.sample_rate, bit_ms=new_bit_ms, emit_warnings=False
                )
                new_band = "custom"
                new_mode = "custom"
                new_f0 = resolved.f0
                new_f1 = resolved.f1
            elif band is not None:
                norm_b = band.strip().lower()
                if norm_b == "custom":
                    raise ValueError("Custom band requires both f0 and f1")
                if norm_b == "auto":
                    resolve_rx_bands("auto", sample_rate=self.sample_rate, bit_ms=new_bit_ms, emit_warnings=False)
                    new_band = "auto"
                    new_mode = "auto"
                else:
                    b_obj = resolve_band(norm_b, sample_rate=self.sample_rate, bit_ms=new_bit_ms, emit_warnings=False)
                    new_band = b_obj.name
                    new_mode = "high" if (norm_b == "high") else b_obj.name
                new_f0 = None
                new_f1 = None
            elif mode is not None:
                _select_modes(mode, sample_rate=self.sample_rate, bit_ms=new_bit_ms)
                new_mode = mode
                if mode == "high":
                    new_band = "ultrasonic"
                elif mode == "auto":
                    new_band = "auto"
                else:
                    new_band = mode
                new_f0 = None
                new_f1 = None
            else:
                # Re-validate currently selected band/tones against potentially stricter new_bit_ms
                if new_band == "custom":
                    resolve_band(
                        None, f0=new_f0, f1=new_f1, sample_rate=self.sample_rate, bit_ms=new_bit_ms, emit_warnings=False
                    )
                else:
                    resolve_rx_bands(
                        new_band, sample_rate=self.sample_rate, bit_ms=new_bit_ms, emit_warnings=False
                    )

            new_scan = self.scan
            if scan is not None:
                _select_scan_bands(scan)
                new_scan = scan
            new_conf = self.confidence
            if confidence is not None:
                if not 0.2 <= confidence <= 0.99:
                    raise ValueError(f"confidence must be 0.20..0.99 (got {confidence})")
                new_conf = float(confidence)

            self.profile = new_profile
            self.bit_ms = new_bit_ms
            self.fec = new_fec
            self.band = new_band
            self.mode = new_mode
            self.f0 = new_f0
            self.f1 = new_f1
            self.scan = new_scan
            self.confidence = new_conf
            self.status = "LISTENING"
            self.active_mode = ""
            self.partial_text = ""
            self._rebuild_dsp()
            snap = self.snapshot()
        self._broadcast(snap)
        return snap

    def _apply_demod_event(self, ev: ReceiverEvent) -> dict[str, Any] | None:
        ts = _now_hms()
        now_mono = time.monotonic()
        if ev.kind == "sync_locked":
            self.status = "SYNC_LOCKED"
            self.active_mode = ev.mode.name
            self.partial_text = ""
            self.byte_index = 0
            self.expected_len = ev.expected_len
            self.status_updated_mono = now_mono
            return None

        if ev.kind == "char":
            raw_so_far = ev.payload_bytes.decode("utf-8", errors="replace")
            self.partial_text = printable_text(raw_so_far)
            self.byte_index = ev.byte_index
            self.expected_len = ev.expected_len
            return None

        if ev.kind == "sync_lost":
            self.status = "LISTENING"
            self.active_mode = ""
            return None

        if ev.kind in ("frame_ok", "message_ok"):
            is_mf = ev.kind == "message_ok"
            payload_bytes = ev.message_bytes if is_mf else ev.payload_bytes
            text = printable_text(payload_bytes.decode("utf-8", errors="replace"))
            crc_hex = f"0x{ev.crc_actual:04X}" if ev.crc_bits == 16 else f"0x{ev.crc_actual:02X}"
            badge_parts = [f"v{ev.frame_version}", f"CRC-{ev.crc_bits} {crc_hex}"]
            if ev.fec_corrected > 0:
                badge_parts.append(f"FEC REPAIRED {ev.fec_corrected}B")
            if ev.auth_status:
                badge_parts.append(ev.auth_status)
            if is_mf:
                badge_parts.append(f"MF {ev.chunk_total} CHUNKS")
            badge = " | ".join(badge_parts)

            if ev.auth_status in ("UNVERIFIED", "REPLAY"):
                self.status = "ERROR"
                integrity = ev.auth_status
            else:
                self.status = "VERIFIED"
                integrity = "OK+FEC" if ev.fec_corrected > 0 else "OK"

            self.active_mode = ev.mode.name
            self.last_payload = text
            self.last_integrity = integrity
            self.last_badge = badge
            self.partial_text = text
            self.status_updated_mono = now_mono
            entry = {
                "ts_hms": ts,
                "direction": "RX",
                "mode": ev.mode.name,
                "integrity": integrity,
                "crc_bits": ev.crc_bits,
                "crc_hex": crc_hex,
                "fec_corrected": ev.fec_corrected,
                "frame_version": ev.frame_version,
                "auth_status": ev.auth_status or "",
                "snr": round(float(ev.snr), 2),
                "bytes": len(payload_bytes),
                "text": text,
                "badge": badge,
            }
            self._record_message(entry)
            return entry

        if ev.kind == "frame_err":
            text = printable_text(ev.payload_bytes.decode("utf-8", errors="replace"))
            crc_hex = f"0x{ev.crc_actual:04X}" if ev.crc_bits == 16 else f"0x{ev.crc_actual:02X}"
            self.status = "ERROR"
            self.active_mode = ev.mode.name
            self.last_payload = text or "(corrupted payload)"
            self.last_integrity = "ERR"
            self.last_badge = ev.note or f"CRC-{ev.crc_bits} FAIL ({crc_hex})"
            self.status_updated_mono = now_mono
            entry = {
                "ts_hms": ts,
                "direction": "RX",
                "mode": ev.mode.name,
                "integrity": "ERR",
                "crc_bits": ev.crc_bits,
                "crc_hex": crc_hex,
                "fec_corrected": ev.fec_corrected,
                "frame_version": ev.frame_version,
                "auth_status": ev.auth_status or "",
                "snr": round(float(ev.snr), 2),
                "bytes": len(ev.payload_bytes),
                "text": text,
                "badge": self.last_badge,
            }
            self._record_message(entry)
            return entry

        return None

    def process_pcm(
        self,
        samples: np.ndarray,
        *,
        broadcast: bool = True,
        flush_after: bool = False,
        pace_delay_sec: float = 0.0,
    ) -> dict[str, Any]:
        """Feed float64 samples ``[-1.0, 1.0]`` into spectrum, demodulator, and IDS monitor."""
        arr = np.asarray(samples, dtype=np.float64)
        arr = np.nan_to_num(arr, nan=0.0, posinf=1.0, neginf=-1.0)
        if arr.size == 0:
            return {"messages": [], "alerts": []}

        step = int(self.sample_rate * 0.04)  # ~40 ms display/DSP slice
        all_new_msgs: list[dict[str, Any]] = []
        all_new_alerts: list[dict[str, Any]] = []

        for offset in range(0, arr.size, step):
            chunk = arr[offset : offset + step]
            chunk_msgs: list[dict[str, Any]] = []
            chunk_alerts: list[dict[str, Any]] = []
            with self._lock:
                lvl_db, pk_db = pcm_levels(chunk)
                self.level_db = lvl_db
                self.peak_db = max(self.peak_db * 0.92, pk_db) if self.peak_db > -95.0 else pk_db
                if pk_db >= -1.0:
                    self.level_warn = "CLIPPING - lower speaker volume"
                else:
                    self.level_warn = ""
                self.spectrum_bins = compute_spectrum_bins(chunk, self.sample_rate)

                events = self.demod.feed(chunk)
                for ev in events:
                    recorded = self._apply_demod_event(ev)
                    if recorded is not None:
                        chunk_msgs.append(recorded)
                        all_new_msgs.append(recorded)

                alerts = self.monitor.feed(chunk)
                for alert in alerts:
                    data = self._record_alert(alert)
                    chunk_alerts.append(data)
                    all_new_alerts.append(data)

            if broadcast and (chunk_msgs or chunk_alerts or ((offset // step) % 2 == 0)):
                self._broadcast(self.telemetry_tick(chunk_msgs, chunk_alerts))
            if pace_delay_sec > 0.0:
                time.sleep(pace_delay_sec)

        if flush_after:
            with self._lock:
                tail_msgs: list[dict[str, Any]] = []
                for ev in self.demod.flush():
                    recorded = self._apply_demod_event(ev)
                    if recorded is not None:
                        tail_msgs.append(recorded)
                        all_new_msgs.append(recorded)
                self.spectrum_bins = [-95.0] * SPECTRUM_BINS
                self.level_db = -96.0
            if broadcast:
                self._broadcast(self.telemetry_tick(tail_msgs, []))

        return {"messages": all_new_msgs, "alerts": all_new_alerts}

    def transmit_text(
        self,
        text: str,
        *,
        band: str | None = None,
        f0: float | None = None,
        f1: float | None = None,
        mode: str | None = None,
        fec: bool | None = None,
        loopback_only: bool = False,
        volume: float = 0.85,
        playback_backend: str = "auto",
    ) -> dict[str, Any]:
        """Explicitly transmit ``text`` either through speaker playback or simulated loopback."""
        cleaned = text.strip()
        if not cleaned:
            raise ValueError("Payload text must not be empty")
        raw = cleaned.encode("utf-8")
        if len(raw) > MAX_TX_PAYLOAD_BYTES:
            raise ValueError(f"Payload exceeds {MAX_TX_PAYLOAD_BYTES} UTF-8 byte safety limit ({len(raw)} bytes)")
        if not 0.01 <= volume <= 1.0:
            raise ValueError(f"Volume must be 0.01..1.0 (got {volume})")
        if band is not None and mode is not None:
            raise ValueError("Pass either band or mode, not both")

        with self._lock:
            use_fec = self.fec if fec is None else bool(fec)
            bit_ms = self.bit_ms
            sample_rate = self.sample_rate
            auth_key = self.auth_key

            if f0 is not None or f1 is not None:
                if band is not None and band != "custom":
                    raise ValueError("Cannot combine preset band with custom f0/f1")
                if mode is not None:
                    raise ValueError("Cannot combine mode with custom f0/f1")
                tx_band = resolve_band(
                    None, f0=f0, f1=f1, sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False
                )
            elif band is not None:
                if band == "custom":
                    raise ValueError("Custom band requires both f0 and f1")
                tx_band = resolve_band(band, sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)
            elif mode is not None:
                tx_band = resolve_band(mode, sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)
            else:
                tx_band = resolve_band("audible", sample_rate=sample_rate, bit_ms=bit_ms, emit_warnings=False)

            tx_preset = tx_band.to_frequency_mode(legacy_high_name=(mode == "high"))
            start_counter = self.auth_counter
            specs = encode_message_frames(raw, fec=use_fec, key=auth_key, start_counter=start_counter)
            if auth_key is not None:
                self.auth_counter += len(specs)
            est_sec = estimate_airtime_sec(
                len(raw),
                sample_rate=sample_rate,
                bit_ms=bit_ms,
                fec=use_fec,
                frame_bits_len=sum(len(s.bits) for s in specs),
            )
            banner = f"TX ACTIVE ({tx_band.name}, {tx_band.f0:.0f} / {tx_band.f1:.0f} Hz)"
            self.tx_active = True
            self.tx_banner = banner
            start_tick = self.telemetry_tick([], [])
        self._broadcast(start_tick)

        pcm_parts = [
            synthesize_fsk_samples(
                raw,
                tx_preset,
                sample_rate=sample_rate,
                bit_ms=bit_ms,
                volume=volume,
                fec=use_fec,
                frame_bits=spec.bits,
            )
            for spec in specs
        ]
        signal = np.concatenate(pcm_parts) if len(pcm_parts) > 1 else pcm_parts[0]

        extra: dict[str, Any]
        try:
            if loopback_only:
                rng = np.random.default_rng(42)
                noisy = 0.72 * signal + 0.008 * rng.standard_normal(signal.size)
                res = self.process_pcm(noisy, broadcast=True, flush_after=True)
                extra = {
                    "decoded_count": len(res["messages"]),
                    "alert_count": len(res["alerts"]),
                }
                label = "loopback"
                direction = "TX-LOOP"
            else:
                backend = resolve_playback_backend(playback_backend)
                with tempfile.TemporaryDirectory(prefix="sonicshield-webtx-") as tmp:
                    wav_path = Path(tmp) / "tx_frame.wav"
                    write_wav(wav_path, signal, sample_rate)
                    backend.play_wav(wav_path, sample_rate=sample_rate)
                extra = {"backend": backend.display_label}
                label = f"via {backend.display_label}"
                direction = "TX"

            with self._lock:
                self._record_message(
                    {
                        "ts_hms": _now_hms(),
                        "direction": direction,
                        "mode": tx_band.name,
                        "integrity": "SENT",
                        "crc_bits": 16 if (use_fec or auth_key) else 8,
                        "crc_hex": "--",
                        "fec_corrected": 0,
                        "frame_version": specs[0].frame_version,
                        "auth_status": "SIGNED" if auth_key else "",
                        "snr": 0.0,
                        "bytes": len(raw),
                        "text": printable_text(cleaned),
                        "badge": f"{len(specs)} frame(s) ~{est_sec:.1f}s ({label})",
                    }
                )
        finally:
            with self._lock:
                self.tx_active = False
                self.tx_banner = ""
                snap = self.snapshot()
            self._broadcast(snap)

        return {
            "ok": True,
            "band": tx_band.name,
            "f0_hz": tx_band.f0,
            "f1_hz": tx_band.f1,
            "audible": tx_band.audible,
            "mode": mode or tx_band.name,
            "tx_banner": banner,
            "loopback_only": loopback_only,
            "frames": len(specs),
            "estimated_sec": round(est_sec, 2),
            **extra,
        }

    def run_link_check(
        self,
        *,
        mode: str | None = None,
        band: str | None = None,
        f0: float | None = None,
        f1: float | None = None,
        loopback: bool = True,
    ) -> dict[str, Any]:
        """Run deterministic calibration check (loopback simulation or current capture metrics)."""
        if band is not None and mode is not None:
            raise ValueError("Pass either band or mode, not both")

        with self._lock:
            sr = self.sample_rate
            bit_ms = self.bit_ms
            snr_thresh = self.snr

        if f0 is not None or f1 is not None:
            if band is not None and band != "custom":
                raise ValueError("Cannot combine preset band with custom f0/f1")
            bands_sel = resolve_rx_bands(None, f0=f0, f1=f1, sample_rate=sr, bit_ms=bit_ms, emit_warnings=False)
            modes_to_test = [b.to_frequency_mode() for b in bands_sel]
        elif band is not None:
            if band == "custom":
                raise ValueError("Custom band requires both f0 and f1")
            bands_sel = resolve_rx_bands(band, sample_rate=sr, bit_ms=bit_ms, emit_warnings=False)
            modes_to_test = [b.to_frequency_mode() for b in bands_sel]
        else:
            sel_mode = mode if mode is not None else "both"
            if sel_mode not in ("both", "audible", "mid", "high"):
                raise ValueError(f"check mode must be 'both', 'audible', 'mid', or 'high' (got {sel_mode!r})")
            modes_to_test = (
                [MODE_PRESETS["high"], MODE_PRESETS["audible"]]
                if sel_mode == "both"
                else [MODE_PRESETS[sel_mode]]
            )

        if loopback:
            demod = StreamDemodulator(modes_to_test, sample_rate=sr, bit_ms=bit_ms, snr_threshold=snr_thresh, exclusive_lock=False)
            checks = [BandCheck(mode=d.mode) for d in demod.demodulators]
            for d, c in zip(demod.demodulators, checks, strict=True):
                d.metrics_sink = c.feed

            rng = np.random.default_rng(2026)
            parts = [synthesize_calibration_samples(m, sample_rate=sr, tone_ms=1100, volume=0.65) for m in modes_to_test]
            cal = np.concatenate(parts)
            noisy = 0.55 * cal + 0.01 * rng.standard_normal(cal.size)
            step = demod.step_samples * 4
            for offset in range(0, noisy.size, step):
                demod.feed(noisy[offset : offset + step])
            self.process_pcm(noisy[: min(noisy.size, sr // 4)], broadcast=True)
        else:
            with self._lock:
                checks = list(self.band_checks)

        bands_out: list[dict[str, Any]] = []
        best_name = ""
        best_score = 0.0
        for ch in checks:
            tilt = ch.tilt_db
            verdict = classify_link(ch.best0, ch.best1, tilt)
            weak = min(ch.best0, ch.best1)
            if weak > best_score:
                best_score = weak
                best_name = ch.mode.name
            bands_out.append(
                {
                    "band": ch.mode.name,
                    "f0_hz": ch.mode.f0,
                    "f1_hz": ch.mode.f1,
                    "f0_snr": round(float(ch.best0), 1),
                    "f1_snr": round(float(ch.best1), 1),
                    "tilt_db": round(float(tilt), 1) if tilt is not None else None,
                    "verdict": verdict,
                }
            )

        if best_score >= 6.0:
            rec_flag = f"--band {best_name}" if best_name != "high" else "--band ultrasonic"
            recommendation = f"Use {rec_flag}. Both tones arrive with strong SNR."
        elif best_score >= 3.0:
            recommendation = (
                f"Band '{best_name}' is marginal; select Robust profile (100 ms + FEC) or raise speaker volume."
            )
        else:
            recommendation = (
                "No clean band detected yet. Disable mic noise suppression, move speaker closer, or run Loopback Check."
            )

        report = {
            "ts_hms": _now_hms(),
            "loopback": loopback,
            "snr_threshold": snr_thresh,
            "bands": bands_out,
            "recommendation": recommendation,
        }
        with self._lock:
            self.last_check = report
            snap = self.snapshot()
        self._broadcast(snap)
        return report

    def run_demo_preset(self, sample_name: str) -> dict[str, Any]:
        """Inject one fixed, safe educational simulation scenario."""
        if sample_name not in DEMO_PRESETS:
            raise ValueError(f"Unknown demo preset {sample_name!r}; valid: {DEMO_PRESETS}")

        rng = np.random.default_rng(7)
        with self._lock:
            sr = self.sample_rate

        if sample_name == "audible_demo":
            self.update_profile(mode="audible", profile="standard")
            sig = synthesize_fsk_samples(b"SONICSHIELD_OK_101", MODE_PRESETS["audible"], sample_rate=sr, bit_ms=50, fec=True)
            noisy = 0.7 * sig + 0.015 * rng.standard_normal(sig.size)
            res = self.process_pcm(noisy, broadcast=True, flush_after=True)
            return {"ok": True, "sample": sample_name, "decoded": len(res["messages"]), "alerts": len(res["alerts"])}

        if sample_name == "high_fec_demo":
            self.update_profile(mode="high", profile="standard")
            high_m = MODE_PRESETS["high"]
            payload = b"REED_SOLOMON_FIX"
            spec = encode_message_frames(payload, fec=True)[0]
            # Flip 2 isolated bits inside payload region (after 48-bit header) so RS repairs 2 bytes cleanly.
            corrupted_bits = list(spec.bits)
            for bit_idx in (72, 96):
                if bit_idx < len(corrupted_bits):
                    corrupted_bits[bit_idx] ^= 1
            sig = synthesize_fsk_samples(
                payload, high_m, sample_rate=sr, bit_ms=50, fec=True, frame_bits=corrupted_bits
            )
            noisy = 0.7 * sig + 0.008 * rng.standard_normal(sig.size)
            res = self.process_pcm(noisy, broadcast=True, flush_after=True)
            return {"ok": True, "sample": sample_name, "decoded": len(res["messages"]), "alerts": len(res["alerts"])}

        # "attack_sim": unauthorized non-SonicShield FSK carrier (3400/4200 Hz) triggers IDS anomaly alert.
        self.update_profile(mode="auto", scan="all")
        t = np.arange(int(1.6 * sr), dtype=np.float64) / float(sr)
        sym = (np.floor(t / 0.04).astype(int) % 2)
        freqs = np.where(sym == 0, 3400.0, 4200.0)
        phase = 2.0 * np.pi * np.cumsum(freqs) / float(sr)
        rogue = 0.55 * np.sin(phase) + 0.008 * rng.standard_normal(t.size)
        res = self.process_pcm(rogue, broadcast=True, flush_after=True)
        return {"ok": True, "sample": sample_name, "decoded": len(res["messages"]), "alerts": len(res["alerts"])}

    def process_wav_bytes(self, raw_bytes: bytes) -> dict[str, Any]:
        """Validate, bound, and decode/scan uploaded WAV bytes safely."""
        if not raw_bytes:
            raise ValueError("Uploaded WAV file is empty")
        if len(raw_bytes) > MAX_WAV_UPLOAD_BYTES:
            raise ValueError(f"WAV exceeds {MAX_WAV_UPLOAD_BYTES // (1024 * 1024)} MiB upload limit")

        try:
            with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
                channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                wav_rate = wf.getframerate()
                nframes = wf.getnframes()
                if not 1 <= channels <= 2:
                    raise ValueError(f"Unsupported channel count {channels}; expected mono or stereo")
                if sampwidth not in (1, 2):
                    raise ValueError(f"Unsupported PCM width {sampwidth}; expected 8-bit or 16-bit PCM")
                if not 8000 <= wav_rate <= 192000:
                    raise ValueError(f"Unsupported sample rate {wav_rate} Hz (valid: 8000..192000)")
                max_frames = int(wav_rate * MAX_WAV_DURATION_SEC)
                if nframes > max_frames:
                    raise ValueError(f"WAV exceeds {MAX_WAV_DURATION_SEC:.0f}s maximum length")
                frames = wf.readframes(nframes)
        except wave.Error as exc:
            raise ValueError(f"Invalid WAV container: {exc}") from exc

        if sampwidth == 2:
            data = np.frombuffer(frames, dtype=np.int16).astype(np.float64) / 32768.0
        else:
            data = (np.frombuffer(frames, dtype=np.uint8).astype(np.float64) - 128.0) / 128.0
        if channels == 2 and data.size >= 2:
            data = data.reshape(-1, 2).mean(axis=1)

        with self._lock:
            target_rate = self.sample_rate
        if wav_rate != target_rate and data.size > 1:
            duration = data.size / float(wav_rate)
            out_n = max(1, int(round(duration * target_rate)))
            x_old = np.linspace(0.0, duration, num=data.size, endpoint=False)
            x_new = np.linspace(0.0, duration, num=out_n, endpoint=False)
            data = np.interp(x_new, x_old, data)

        res = self.process_pcm(data, broadcast=True, flush_after=True)
        return {
            "ok": True,
            "wav_rate": wav_rate,
            "samples": int(data.size),
            "decoded": len(res["messages"]),
            "alerts": len(res["alerts"]),
        }

    def clear_history(self) -> dict[str, Any]:
        with self._lock:
            self.messages.clear()
            self.alerts.clear()
            self.last_payload = ""
            self.last_integrity = ""
            self.last_badge = ""
            self.partial_text = ""
            snap = self.snapshot()
        self._broadcast(snap)
        return snap

    def start_capture(self, *, source: str | None = None, backend: str = "auto") -> dict[str, Any]:
        """Start background live microphone capture stream."""
        with self._lock:
            if self.capture_running:
                return {"running": True, "source": self.capture_source}
            cap_backend: CaptureBackend = resolve_capture_backend(
                backend=backend,
                sample_rate=self.sample_rate,
                source=source or None,
            )
            self._capture_stop.clear()
            self.capture_error = ""
            self.capture_running = True
            self.capture_source = cap_backend.display_label

        chunk_samples = max(256, int(self.sample_rate * 0.04))

        def _worker() -> None:
            try:
                with cap_backend.open_stream(self.sample_rate, chunk_samples) as stream:
                    for pcm in stream.pcm_chunks():
                        if self._capture_stop.is_set():
                            break
                        self.process_pcm(pcm, broadcast=True, flush_after=False)
            except (AudioBackendError, OSError, RuntimeError) as exc:
                with self._lock:
                    self.capture_error = str(exc)
                logger.warning("Web live capture stopped: %s", exc)
            finally:
                with self._lock:
                    self.capture_running = False
                    self._capture_stop.clear()
                self._broadcast(self.snapshot())

        self._capture_thread = threading.Thread(target=_worker, name="sonicshield-web-cap", daemon=True)
        self._capture_thread.start()
        return {"running": True, "source": cap_backend.display_label}

    def stop_capture(self) -> dict[str, Any]:
        self._capture_stop.set()
        thread = self._capture_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.5)
        with self._lock:
            self.capture_running = False
            self._capture_thread = None
            snap = self.snapshot()
        self._broadcast(snap)
        return {"running": False, "source": self.capture_source}

    def shutdown(self) -> None:
        self.stop_capture()


def require_web_deps() -> tuple[Any, Any]:
    """Import FastAPI & Uvicorn or raise an actionable hint when ``[web]`` extra is absent."""
    try:
        import fastapi  # type: ignore[import-untyped]
        import uvicorn  # type: ignore[import-untyped]
    except ImportError as exc:
        raise AudioBackendUnavailable(
            "Web dashboard dependencies are missing. Install with: pip install \"sonicshield-lab[web]\""
        ) from exc
    return fastapi, uvicorn
