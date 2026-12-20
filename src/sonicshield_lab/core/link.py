"""Shared PCM level metering and per-band microphone link-quality classification."""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field

import numpy as np

from sonicshield_lab.core.modem import BandMetrics, FrequencyMode

GOOD_SNR = 6.0
MARGINAL_SNR = 3.0
WEAK_SNR = 1.5
MAX_EQUALIZABLE_TILT_DB = 9.0


def pcm_levels(pcm: np.ndarray) -> tuple[float, float]:
    """Return ``(rms_dbfs, peak_dbfs)`` for float samples in ``[-1, 1]``."""
    if pcm.size == 0:
        return -120.0, -120.0
    rms = float(np.sqrt(np.mean(pcm * pcm)))
    peak = float(np.max(np.abs(pcm)))
    return 20.0 * math.log10(max(rms, 1e-6)), 20.0 * math.log10(max(peak, 1e-6))


@dataclass
class BandCheck:
    """Peak per-tone SNR seen on one band (robust: best 100 ms median, not a single spike)."""

    mode: FrequencyMode
    win0: deque[float] = field(default_factory=lambda: deque(maxlen=20))
    win1: deque[float] = field(default_factory=lambda: deque(maxlen=20))
    best0: float = 0.0
    best1: float = 0.0
    e0_at_best: float = 0.0
    e1_at_best: float = 0.0

    def feed(self, m: BandMetrics) -> None:
        self.win0.append(m.snr0)
        self.win1.append(m.snr1)
        if len(self.win0) < (self.win0.maxlen or 20):
            return
        med0 = float(np.median(self.win0))
        med1 = float(np.median(self.win1))
        if med0 > self.best0:
            self.best0, self.e0_at_best = med0, m.e0
        if med1 > self.best1:
            self.best1, self.e1_at_best = med1, m.e1

    @property
    def tilt_db(self) -> float | None:
        if self.e0_at_best <= 0.0 or self.e1_at_best <= 0.0:
            return None
        return 20.0 * math.log10(self.e1_at_best / self.e0_at_best)


def classify_link(best0: float, best1: float, tilt_db: float | None) -> str:
    """Verdict for one band from its weakest tone."""
    weakest = min(best0, best1)
    if weakest >= GOOD_SNR:
        verdict = "GOOD"
    elif weakest >= MARGINAL_SNR:
        verdict = "MARGINAL"
    elif max(best0, best1) >= WEAK_SNR:
        verdict = "WEAK (one tone missing or too quiet)"
    else:
        verdict = "NO SIGNAL"
    if verdict in ("GOOD", "MARGINAL") and tilt_db is not None and abs(tilt_db) > MAX_EQUALIZABLE_TILT_DB:
        verdict += f" - tilt {tilt_db:+.0f} dB is beyond the equalizer"
    return verdict
