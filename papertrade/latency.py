"""Deterministic SeedSequence latency jitter simulator."""

from __future__ import annotations

import math

import numpy as np


class LatencyModel:
    """Samples non-negative submission/cancel delays with deterministic jitter."""

    def __init__(
        self,
        base_latency_ms: float = 25.0,
        jitter_ms: float = 15.0,
        tick_interval_ms: float = 50.0,
        seed: int = 42,
    ) -> None:
        if base_latency_ms < 0.0:
            raise ValueError("base_latency_ms must be >= 0.")
        if jitter_ms < 0.0:
            raise ValueError("jitter_ms must be >= 0.")
        if tick_interval_ms <= 0.0:
            raise ValueError("tick_interval_ms must be > 0.")

        self.base_latency_ms = float(base_latency_ms)
        self.jitter_ms = float(jitter_ms)
        self.tick_interval_ms = float(tick_interval_ms)
        self._rng = np.random.default_rng(np.random.SeedSequence([seed, 101]))

    def sample_ms(self) -> float:
        """Draw a single one-way latency sample in milliseconds."""
        if self.jitter_ms == 0.0:
            return self.base_latency_ms
        # Symmetric jitter clipped at 0ms so order arrival stays strictly causal.
        delta = float(self._rng.normal(0.0, self.jitter_ms * 0.5))
        return max(0.0, self.base_latency_ms + delta)

    def sample_tick_delay(self) -> tuple[int, float]:
        """Return (tick_delay, latency_ms) with discrete ceiling onto feed ticks."""
        ms = self.sample_ms()
        if ms == 0.0:
            return 0, 0.0
        return int(math.ceil(ms / self.tick_interval_ms)), ms
