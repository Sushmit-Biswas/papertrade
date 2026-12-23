"""Deterministic synthetic L1/L2 order-book feed generator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import numpy as np

from papertrade.models import L2Level, OrderBookSnapshot


@dataclass(frozen=True)
class L2Tick:
    """Single deterministic L2 feed event."""

    snapshot: OrderBookSnapshot
    mid_price: float
    spread_bps: float


def generate_synthetic_l2_feed(
    *,
    symbol: str = "EQ_ALP",
    n_ticks: int = 200,
    initial_mid: float = 100.0,
    tick_size: float = 0.01,
    n_levels: int = 5,
    base_spread_ticks: int = 2,
    base_level_size: float = 400.0,
    seed: int = 42,
    tick_interval_ms: float = 50.0,
) -> list[L2Tick]:
    """Generate a reproducible synthetic L2 order-book snapshot stream."""
    if n_ticks <= 0:
        return []
    rng = np.random.default_rng(np.random.SeedSequence([seed, 202]))
    start_ts = datetime(2025, 1, 2, 9, 30, 0, tzinfo=UTC)

    regime = 1
    mid = float(initial_mid)
    feed: list[L2Tick] = []

    for seq in range(n_ticks):
        if seq > 0 and rng.random() < 0.03:
            regime = -regime
        # Mild persistent drift + microstructure noise
        drift = 0.00045 * regime
        shock = float(rng.normal(drift, 0.0018))
        mid = max(tick_size * 10.0, mid * float(np.exp(shock)))

        spread_ticks = max(1, base_spread_ticks + int(rng.choice([0, 0, 0, 1, 2])))
        half_spread = 0.5 * spread_ticks * tick_size

        raw_bid = round((mid - half_spread) / tick_size) * tick_size
        raw_ask = raw_bid + spread_ticks * tick_size
        if raw_bid <= tick_size:
            raw_bid = tick_size
            raw_ask = raw_bid + spread_ticks * tick_size

        bids: list[L2Level] = []
        asks: list[L2Level] = []
        for i in range(n_levels):
            depth_scale = 1.0 + 0.35 * i
            bid_px = round(max(tick_size, raw_bid - i * tick_size), 6)
            ask_px = round(raw_ask + i * tick_size, 6)
            bid_sz = round(float(base_level_size * depth_scale * rng.uniform(0.6, 1.4)), 2)
            ask_sz = round(float(base_level_size * depth_scale * rng.uniform(0.6, 1.4)), 2)
            if bid_px > 0.0:
                bids.append(L2Level(price=bid_px, size=bid_sz))
            asks.append(L2Level(price=ask_px, size=ask_sz))

        # Aggressive tape prints drive resting limit queue priority progression
        traded_buy = round(float(base_level_size * rng.uniform(0.05, 0.55)), 2)
        traded_sell = round(float(base_level_size * rng.uniform(0.05, 0.55)), 2)

        actual_mid = 0.5 * (bids[0].price + asks[0].price)
        actual_spread_bps = (asks[0].price - bids[0].price) / actual_mid * 10_000.0
        snap = OrderBookSnapshot(
            symbol=symbol,
            timestamp=start_ts + timedelta(milliseconds=seq * tick_interval_ms),
            seq=seq,
            bids=bids,
            asks=asks,
            traded_buy_volume=traded_buy,
            traded_sell_volume=traded_sell,
        )
        feed.append(L2Tick(snapshot=snap, mid_price=actual_mid, spread_bps=actual_spread_bps))

    return feed
