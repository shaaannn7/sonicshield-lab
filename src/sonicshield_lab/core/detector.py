"""Generic narrowband FSK acoustic detector and optional protocol-aware defender engine.

Detects FSK-like alternating two-tone narrowband transmissions across audible, mid,
and ultrasonic frequency ranges without prior knowledge of frequency pairs, bit rate,
or SonicShield framing headers, while optionally attaching decoded v1/v2/v3 telemetry.
"""

from __future__ import annotations

import logging
import math
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from sonicshield_lab.core.bands import resolve_rx_bands
from sonicshield_lab.core.modem import (
    DEFAULT_SAMPLE_RATE,
    FrequencyMode,
    ReceiverEvent,
    ReplayGuard,
    StreamDemodulator,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BandScanSpec:
    """Frequency sub-band monitored independently so low-band speech never masks ultrasonic FSK."""

    name: str
    low_hz: float
    high_hz: float


DEFAULT_SCAN_BANDS: tuple[BandScanSpec, ...] = (
    BandScanSpec(name="audible", low_hz=800.0, high_hz=4500.0),
    BandScanSpec(name="mid", low_hz=4500.0, high_hz=14000.0),
    BandScanSpec(name="ultrasonic", low_hz=14000.0, high_hz=22500.0),
)


@dataclass(frozen=True)
class MonitorAlert:
    """Alert emitted when acoustic energy exhibits FSK-like alternating two-tone modulation."""

    timestamp_iso: str
    band: str
    f0_hz: float
    f1_hz: float
    est_bit_ms: float
    est_baud: float
    confidence: float
    snr_db: float
    switches: int
    source: str  # "generic_fsk" or "protocol+generic" or "protocol_decode"
    decoded_protocol: str = ""
    decoded_text: str = ""
    auth_status: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize alert cleanly for JSON lines logs and local webhooks."""
        return {
            "timestamp": self.timestamp_iso,
            "band": self.band,
            "f0_hz": round(self.f0_hz, 1),
            "f1_hz": round(self.f1_hz, 1),
            "est_bit_ms": round(self.est_bit_ms, 1),
            "est_baud": round(self.est_baud, 2),
            "confidence": round(self.confidence, 3),
            "snr_db": round(self.snr_db, 1),
            "switches": self.switches,
            "source": self.source,
            "decoded_protocol": self.decoded_protocol,
            "decoded_text": self.decoded_text,
            "auth_status": self.auth_status,
        }


@dataclass(frozen=True)
class BandScanStatus:
    """Live instantaneous telemetry for one monitored sub-band (for TUI / web stream)."""

    band: str
    peak_hz: float
    prominence: float
    snr_db: float
    spectrum_bins: list[float]
    active_pair: tuple[float, float] | None = None
    last_confidence: float = 0.0


_NEIGHBOR_OFFSETS = np.array([0, 1, 2, 3, 4, 5, 6, 12, 13, 14, 15, 16, 17, 18], dtype=np.intp)


def _local_prominence_vector(mag: np.ndarray, idx_lo: int, idx_hi: int) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized per-bin local prominence vs median surrounding bins (excluding +-2 main lobe)."""
    sub = mag[idx_lo : idx_hi + 1]
    count = sub.size
    if count <= 0:
        return np.ones(0, dtype=np.float64), np.full(0, 1e-9, dtype=np.float64)

    n = mag.size
    half = 9
    # Slice mag[idx_lo - 9 : idx_hi + 10] with edge-reflect padding only if needed.
    left_pad = max(0, half - (idx_lo - 1))
    right_pad = max(0, (idx_hi + half + 1) - n)
    raw_start = max(1, idx_lo - half)
    raw_end = min(n, idx_hi + half + 1)
    core = mag[raw_start:raw_end]
    if left_pad or right_pad:
        core = np.pad(core, (left_pad, right_pad), mode="edge")
    windows = sliding_window_view(core, 2 * half + 1)[:count]
    neigh = windows[:, _NEIGHBOR_OFFSETS]
    floors = np.maximum(1e-9, np.median(neigh, axis=1))
    proms = sub / floors
    return proms, floors


def _estimate_bit_period_and_regularity(runs: list[int], hop_sec: float) -> tuple[float, float]:
    """Estimate bit duration (s) and run quantization score [0, 1] from alternating state runs."""
    if len(runs) < 4:
        return 0.05, 0.0
    # Drop incomplete edge runs at start/end of buffer.
    interior = runs[1:-1] if len(runs) >= 6 else runs
    valid = [r for r in interior if r >= 2]
    if len(valid) < 3:
        valid = [r for r in runs if r >= 2]
    if not valid:
        return 0.05, 0.0

    # Test candidate fundamental symbol counts matching short runs (min .. median) cleanly.
    sorted_r = sorted(valid)
    lo_cand = max(2, min(sorted_r))
    hi_cand = max(lo_cand, int(np.percentile(sorted_r, 45)))
    best_t = float(lo_cand)
    best_err = float("inf")
    for cand in range(lo_cand, hi_cand + 1):
        # Penalize fractional multiples r/cand plus fraction of runs shorter than 0.6*cand
        errs = []
        for r in valid:
            mult = max(1, round(r / cand))
            errs.append(abs(r - mult * cand) / cand)
        mean_err = float(np.mean(errs))
        if mean_err < best_err:
            best_err = mean_err
            best_t = float(cand)

    bit_sec = best_t * hop_sec
    regularity = max(0.0, min(1.0, 1.0 - (best_err / 0.35)))
    return bit_sec, regularity


class BandFskDetector:
    """Protocol-agnostic narrowband FSK anomaly detector for a single frequency sub-band."""

    def __init__(
        self,
        spec: BandScanSpec,
        *,
        sample_rate: int,
        win_samples: int,
        hop_samples: int,
        confidence_threshold: float = 0.62,
        cooldown_sec: float = 2.0,
        spectrum_bars: int = 18,
        min_peak_amp: float = 5e-4,  # -66 dBFS minimum amplitude rejects PCM16 quantization spurs
    ) -> None:
        self.spec = spec
        self.sample_rate = sample_rate
        self.win_samples = win_samples
        self.hop_samples = hop_samples
        self.hop_sec = hop_samples / float(sample_rate)
        self.confidence_threshold = confidence_threshold
        self.cooldown_sec = cooldown_sec
        self.spectrum_bars = spectrum_bars
        self.min_peak_amp = min_peak_amp
        self._hann_norm = max(1e-9, float(np.sum(np.hanning(win_samples))) * 0.5)

        freqs = np.fft.rfftfreq(win_samples, d=1.0 / float(sample_rate))
        self._freqs = freqs
        self._bin_hz = sample_rate / float(win_samples)
        nyquist_cap = sample_rate * 0.48
        eff_hi = min(spec.high_hz, nyquist_cap)
        indices = np.where((freqs >= spec.low_hz) & (freqs <= eff_hi))[0]
        self._enabled = indices.size >= 8
        self._idx_lo = int(indices[0]) if self._enabled else 0
        self._idx_hi = int(indices[-1]) if self._enabled else 0

        # Window capacity: ~1.6 s of 8 ms hops (= 200 frames).
        self._win_frames = max(120, round(1.6 / self.hop_sec))
        self._eval_interval = max(12, round(0.24 / self.hop_sec))
        self._step_count = 0
        self._last_alert_step = -100000
        self._last_alert_pair: tuple[float, float] | None = None

        # Ring buffers of recent frame summaries.
        self._mag_hist: deque[np.ndarray] = deque(maxlen=self._win_frames)
        # Tuple per step: (active_bin or -1, prominence, floor_val)
        self._peak_hist: deque[tuple[int, float, float]] = deque(maxlen=self._win_frames)

        # Visualization bin masks across this scan band.
        edges = np.linspace(spec.low_hz, max(spec.low_hz + 100.0, eff_hi), spectrum_bars + 1)
        self._vis_masks = [(freqs >= edges[i]) & (freqs <= edges[i + 1]) for i in range(spectrum_bars)]

        self.latest_status = BandScanStatus(
            band=spec.name,
            peak_hz=0.0,
            prominence=1.0,
            snr_db=0.0,
            spectrum_bins=[0.0] * spectrum_bars,
        )

    def reset(self) -> None:
        """Clear accumulated detector state cleanly."""
        self._step_count = 0
        self._last_alert_step = -100000
        self._last_alert_pair = None
        self._mag_hist.clear()
        self._peak_hist.clear()

    def process_frame(
        self,
        mag: np.ndarray,
        *,
        now_iso: str,
    ) -> MonitorAlert | None:
        """Ingest one FFT magnitude frame and return a MonitorAlert when FSK is detected."""
        if not self._enabled:
            return None

        self._step_count += 1
        sub_mag = mag[self._idx_lo : self._idx_hi + 1]
        proms, floors = _local_prominence_vector(mag, self._idx_lo, self._idx_hi)
        best_rel = int(np.argmax(proms))
        best_prom = float(proms[best_rel])
        best_floor = float(floors[best_rel])
        best_bin = self._idx_lo + best_rel
        peak_hz = float(self._freqs[best_bin])

        # Broadband impulse / dense-chord / quantization-floor vetoes.
        band_med = max(1e-9, float(np.median(sub_mag)))
        peak_mag = max(1e-9, float(sub_mag[best_rel]))
        norm_amp = peak_mag / self._hann_norm
        peak_spread = float(np.mean(sub_mag >= (0.22 * peak_mag)))
        is_narrowband = (
            (best_prom >= 3.0)
            and (peak_spread <= 0.25)
            and (norm_amp >= self.min_peak_amp)
        )

        self._mag_hist.append(sub_mag.astype(np.float32, copy=True))
        self._peak_hist.append((best_bin if is_narrowband else -1, best_prom, best_floor))

        vis_floor = max(band_med, 5e-5 * self._hann_norm)
        vis_vals: list[float] = []
        for mask in self._vis_masks:
            if np.any(mask):
                val = float(np.max(mag[mask]))
                ratio = max(0.0, val / vis_floor - 1.0)
                vis_vals.append(min(1.0, math.log1p(ratio) / math.log1p(35.0)))
            else:
                vis_vals.append(0.0)

        eff_prom = best_prom if norm_amp >= self.min_peak_amp else 1.0
        snr_db = 20.0 * math.log10(max(1.0, eff_prom))
        prev_pair = self.latest_status.active_pair
        prev_conf = self.latest_status.last_confidence
        self.latest_status = BandScanStatus(
            band=self.spec.name,
            peak_hz=peak_hz,
            prominence=best_prom,
            snr_db=snr_db,
            spectrum_bins=vis_vals,
            active_pair=prev_pair,
            last_confidence=prev_conf,
        )

        min_warmup_frames = max(60, self._win_frames // 2)
        if len(self._peak_hist) < min_warmup_frames:
            return None
        if (self._step_count % self._eval_interval) != 0:
            return None

        return self._evaluate_window(now_iso=now_iso)

    def _evaluate_window(self, *, now_iso: str) -> MonitorAlert | None:
        peaks = list(self._peak_hist)
        active = [(idx, b, p) for idx, (b, p, _) in enumerate(peaks) if b >= 0]
        if len(active) < max(35, len(peaks) // 4):
            self.latest_status = BandScanStatus(
                band=self.spec.name,
                peak_hz=self.latest_status.peak_hz,
                prominence=self.latest_status.prominence,
                snr_db=self.latest_status.snr_db,
                spectrum_bins=self.latest_status.spectrum_bins,
                active_pair=None,
                last_confidence=0.0,
            )
            return None

        # Histogram active narrowband peak bins to find two distinct frequency modes >= 180 Hz apart.
        min_sep_bins = max(3, int(round(180.0 / self._bin_hz)))
        counts: dict[int, int] = {}
        for _, b, _ in active:
            counts[b] = counts.get(b, 0) + 1

        cluster_half = 1
        # Merge adjacent +-1 neighbor counts around each bin for smooth center ranking.
        scored_bins = sorted(
            (sum(counts.get(k + d, 0) for d in range(-cluster_half, cluster_half + 1)), k)
            for k in counts
        )
        mode_a = scored_bins[-1][1]

        # Find highest-scoring second mode separated cleanly by >= min_sep_bins.
        mode_b: int | None = None
        for _, cand_b in reversed(scored_bins[:-1]):
            if abs(cand_b - mode_a) >= min_sep_bins:
                mode_b = cand_b
                break
        if mode_b is None:
            return None

        bin_lo, bin_hi = min(mode_a, mode_b), max(mode_a, mode_b)
        f0_hz = float(self._freqs[bin_lo])
        f1_hz = float(self._freqs[bin_hi])

        # Check bimodal occupancy and middle-sweep energy across active frames.
        cnt_lo = sum(1 for _, b, _ in active if abs(b - bin_lo) <= 2)
        cnt_hi = sum(1 for _, b, _ in active if abs(b - bin_hi) <= 2)
        n_active = len(active)
        if min(cnt_lo, cnt_hi) < max(10, int(0.16 * n_active)):
            return None
        bimodal_cov = (cnt_lo + cnt_hi) / float(n_active)
        if bimodal_cov < 0.62:
            return None

        mid_cnt = sum(
            1 for _, b, _ in active if (bin_lo + 2) < b < (bin_hi - 2)
        )
        mid_frac = mid_cnt / float(n_active)
        if mid_frac > 0.24:
            return None

        # Extract local FFT time-series at the two cluster centers (max within +-1 bin for slight drift).
        mags = np.stack(list(self._mag_hist), axis=0)  # (T, bins)
        rel_lo = bin_lo - self._idx_lo
        rel_hi = bin_hi - self._idx_lo
        sl_lo = slice(max(0, rel_lo - 1), min(mags.shape[1], rel_lo + 2))
        sl_hi = slice(max(0, rel_hi - 1), min(mags.shape[1], rel_hi + 2))
        amp_lo = np.max(mags[:, sl_lo], axis=1).astype(np.float64)
        amp_hi = np.max(mags[:, sl_hi], axis=1).astype(np.float64)

        active_idx = [i for i, _, _ in active]
        a_act = amp_lo[active_idx]
        b_act = amp_hi[active_idx]
        da = a_act - float(np.mean(a_act))
        db = b_act - float(np.mean(b_act))
        denom = float(math.sqrt(float(np.dot(da, da)) * float(np.dot(db, db))))
        if denom <= 1e-12:
            return None
        corr = float(np.dot(da, db)) / denom
        if corr > -0.18:
            # Chords, fans, and dual steady tones co-vary positively; 2-FSK anti-correlates cleanly.
            return None

        # Require mutual dominance: on non-edge frames one cluster clearly dominates the other.
        excl_ratio = float(np.mean((a_act > 1.65 * b_act) | (b_act > 1.65 * a_act)))
        if excl_ratio < 0.62:
            return None

        # Decode quantized alternating state sequence (ignore frames ambiguous between clusters).
        states: list[int] = []
        frame_indices: list[int] = []
        for idx, (b, _, _) in enumerate(peaks):
            if b < 0:
                continue
            if abs(b - bin_lo) <= 2 and amp_lo[idx] >= 1.15 * amp_hi[idx]:
                states.append(0)
                frame_indices.append(idx)
            elif abs(b - bin_hi) <= 2 and amp_hi[idx] >= 1.15 * amp_lo[idx]:
                states.append(1)
                frame_indices.append(idx)

        if len(states) < 20:
            return None

        # Group contiguous same-state stretches (splitting across large gaps > 5 frames).
        runs: list[int] = []
        cur_state = states[0]
        cur_run = 1
        prev_i = frame_indices[0]
        for s, idx in zip(states[1:], frame_indices[1:], strict=True):
            if s == cur_state and (idx - prev_i) <= 4:
                cur_run += idx - prev_i
            else:
                runs.append(cur_run)
                cur_state = s
                cur_run = 1
            prev_i = idx
        runs.append(cur_run)

        switches = len(runs) - 1
        span_sec = max(0.3, (frame_indices[-1] - frame_indices[0] + 1) * self.hop_sec)
        switch_rate = switches / span_sec
        if switches < 5 or switch_rate < 4.0:
            return None

        bit_sec, regularity = _estimate_bit_period_and_regularity(runs, self.hop_sec)
        bit_ms = bit_sec * 1000.0
        baud = 1000.0 / max(1.0, bit_ms)
        if not 4.0 <= baud <= 125.0:
            return None

        med_prom = float(np.median([p for _, _, p in active if p > 0]))
        snr_db = 20.0 * math.log10(max(1.0, med_prom))
        snr_score = min(1.0, max(0.0, (snr_db - 9.0) / 14.0))
        anti_corr_score = min(1.0, max(0.0, (-corr - 0.15) / 0.65))
        conf = (
            0.30 * anti_corr_score
            + 0.25 * min(1.0, bimodal_cov)
            + 0.20 * excl_ratio
            + 0.15 * regularity
            + 0.10 * snr_score
        )
        conf = max(0.0, min(1.0, conf))

        self.latest_status = BandScanStatus(
            band=self.spec.name,
            peak_hz=self.latest_status.peak_hz,
            prominence=self.latest_status.prominence,
            snr_db=snr_db,
            spectrum_bins=self.latest_status.spectrum_bins,
            active_pair=(f0_hz, f1_hz),
            last_confidence=conf,
        )
        if conf < self.confidence_threshold:
            return None

        cooldown_steps = int(round(self.cooldown_sec / self.hop_sec))
        same_pair = (
            self._last_alert_pair is not None
            and abs(self._last_alert_pair[0] - f0_hz) <= 150.0
            and abs(self._last_alert_pair[1] - f1_hz) <= 150.0
        )
        if same_pair and (self._step_count - self._last_alert_step) < cooldown_steps:
            return None

        self._last_alert_step = self._step_count
        self._last_alert_pair = (f0_hz, f1_hz)
        return MonitorAlert(
            timestamp_iso=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            band=self.spec.name,
            f0_hz=f0_hz,
            f1_hz=f1_hz,
            est_bit_ms=bit_ms,
            est_baud=baud,
            confidence=conf,
            snr_db=snr_db,
            switches=switches,
            source="generic_fsk",
        )


class AcousticMonitor:
    """Combined wide-band FSK anomaly scanner + optional SonicShield protocol decoder."""

    def __init__(
        self,
        *,
        sample_rate: int = DEFAULT_SAMPLE_RATE,
        scan_bands: tuple[BandScanSpec, ...] = DEFAULT_SCAN_BANDS,
        confidence_threshold: float = 0.62,
        cooldown_sec: float = 2.0,
        decode_protocol: bool = True,
        decode_bit_ms: int = 50,
        decode_modes: list[FrequencyMode] | None = None,
        auth_key: bytes | None = None,
    ) -> None:
        self.sample_rate = sample_rate
        self.decode_protocol = decode_protocol
        self.confidence_threshold = confidence_threshold
        self.cooldown_sec = cooldown_sec
        self.decode_bit_ms = decode_bit_ms
        self.auth_key = auth_key
        self.win_samples = max(256, round(sample_rate * 0.016))
        self.hop_samples = max(128, round(sample_rate * 0.008))
        self._hann = np.hanning(self.win_samples)
        self._buffer = np.zeros(0, dtype=np.float64)

        self.detectors = [
            BandFskDetector(
                spec,
                sample_rate=sample_rate,
                win_samples=self.win_samples,
                hop_samples=self.hop_samples,
                confidence_threshold=confidence_threshold,
                cooldown_sec=cooldown_sec,
            )
            for spec in scan_bands
        ]

        self.demodulator: StreamDemodulator | None = None
        if decode_protocol:
            if decode_modes is not None:
                modes = decode_modes
            else:
                modes = [
                    band.to_frequency_mode(legacy_high_name=True)
                    for band in resolve_rx_bands(
                        "auto",
                        sample_rate=sample_rate,
                        bit_ms=decode_bit_ms,
                        emit_warnings=False,
                    )
                ]
            self.demodulator = StreamDemodulator(
                modes,
                sample_rate=sample_rate,
                bit_ms=decode_bit_ms,
                auth_key=auth_key,
                replay_guard=ReplayGuard(),
            )
        self._recent_decoded: deque[tuple[str, ReceiverEvent]] = deque(maxlen=8)

    def reconfigure_bands(
        self,
        *,
        scan_bands: tuple[BandScanSpec, ...] | None = None,
        decode_modes: list[FrequencyMode] | None = None,
    ) -> None:
        """Update active scan regions and/or protocol demodulators live."""
        if scan_bands is not None:
            self.detectors = [
                BandFskDetector(
                    spec,
                    sample_rate=self.sample_rate,
                    win_samples=self.win_samples,
                    hop_samples=self.hop_samples,
                    confidence_threshold=self.confidence_threshold,
                    cooldown_sec=self.cooldown_sec,
                )
                for spec in scan_bands
            ]
        if self.demodulator is not None and decode_modes:
            self.demodulator.reconfigure_modes(decode_modes)

    def feed(self, samples: np.ndarray) -> list[MonitorAlert]:
        """Feed mono float64 samples in [-1, 1] and return any newly triggered alerts."""
        if samples.size == 0:
            return []
        mono = np.nan_to_num(
            samples.astype(np.float64, copy=False),
            nan=0.0,
            posinf=1.0,
            neginf=-1.0,
        )
        alerts: list[MonitorAlert] = []

        if self.demodulator is not None:
            for ev in self.demodulator.feed(mono):
                if ev.kind in ("frame_ok", "message_ok"):
                    self._recent_decoded.append((ev.mode.name, ev))
                    if ev.kind == "frame_ok":
                        alerts.append(self._alert_from_decoded(ev))

        self._buffer = np.concatenate([self._buffer, mono])
        pos = 0
        limit = self._buffer.size - self.win_samples
        now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        while pos <= limit:
            window = self._buffer[pos : pos + self.win_samples]
            centered = window - np.mean(window)
            mag = np.abs(np.fft.rfft(centered * self._hann))
            for det in self.detectors:
                alert = det.process_frame(mag, now_iso=now_iso)
                if alert is not None:
                    alert = self._enrich_with_decoded(alert)
                    alerts.append(alert)
            pos += self.hop_samples
        if pos > 0:
            self._buffer = self._buffer[pos:]
        return alerts

    def flush(self) -> list[MonitorAlert]:
        """Pad trailing silence so buffered decoders finish cleanly."""
        return self.feed(np.zeros(self.win_samples, dtype=np.float64))

    def _alert_from_decoded(self, ev: ReceiverEvent) -> MonitorAlert:
        band_name = "ultrasonic" if ev.mode.f0 >= 14000.0 else ("mid" if ev.mode.f0 >= 4500.0 else "audible")
        bit_ms = float(self.demodulator.bit_ms) if self.demodulator else 50.0
        proto = f"v{ev.frame_version}"
        txt = ev.payload_bytes.decode("utf-8", errors="replace")
        return MonitorAlert(
            timestamp_iso=datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
            band=band_name,
            f0_hz=ev.mode.f0,
            f1_hz=ev.mode.f1,
            est_bit_ms=bit_ms,
            est_baud=1000.0 / max(1.0, bit_ms),
            confidence=min(1.0, max(0.75, ev.snr / 12.0)),
            snr_db=20.0 * math.log10(max(1.0, ev.snr)),
            switches=0,
            source="protocol_decode",
            decoded_protocol=proto,
            decoded_text=txt,
            auth_status=ev.auth_status,
        )

    def _enrich_with_decoded(self, alert: MonitorAlert) -> MonitorAlert:
        for _, ev in reversed(self._recent_decoded):
            if abs(ev.mode.f0 - alert.f0_hz) <= 250.0 and abs(ev.mode.f1 - alert.f1_hz) <= 250.0:
                txt = ev.payload_bytes.decode("utf-8", errors="replace")
                return MonitorAlert(
                    timestamp_iso=alert.timestamp_iso,
                    band=alert.band,
                    f0_hz=alert.f0_hz,
                    f1_hz=alert.f1_hz,
                    est_bit_ms=alert.est_bit_ms,
                    est_baud=alert.est_baud,
                    confidence=alert.confidence,
                    snr_db=alert.snr_db,
                    switches=alert.switches,
                    source="protocol+generic",
                    decoded_protocol=f"v{ev.frame_version}",
                    decoded_text=txt,
                    auth_status=ev.auth_status,
                )
        return alert
