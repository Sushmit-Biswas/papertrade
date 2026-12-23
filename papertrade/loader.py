"""Historical L2 CSV order-book snapshot loader with strict validation."""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from papertrade.feed import L2Tick
from papertrade.models import L2Level, OrderBookSnapshot

REQUIRED_COLUMNS = {"timestamp", "symbol", "seq", "bid_price", "bid_size", "ask_price", "ask_size"}


class L2DataValidationError(ValueError):
    """Raised when an input L2 snapshot CSV violates microstructure invariants."""


def load_l2_csv(path: Path) -> list[L2Tick]:
    """Load and validate an L2 snapshot CSV into ``list[L2Tick]``.

    Required columns:
        ``timestamp, symbol, seq, bid_price, bid_size, ask_price, ask_size``
    Optional columns:
        ``bid_price_2, bid_size_2, ..., ask_price_2, ask_size_2, ...``
        ``traded_buy_volume, traded_sell_volume``
    """
    df = pd.read_csv(path)
    missing = REQUIRED_COLUMNS - set(df.columns)
    if missing:
        raise L2DataValidationError(f"Missing required L2 CSV column(s): {sorted(missing)}")
    if df.empty:
        raise L2DataValidationError("L2 CSV contains no rows.")

    ts = pd.to_datetime(df["timestamp"], utc=True, format="ISO8601", errors="raise")
    if not ts.is_monotonic_increasing:
        raise L2DataValidationError("L2 CSV timestamps must be non-decreasing.")

    seqs = df["seq"].astype(int).tolist()
    if any(seqs[i] <= seqs[i - 1] for i in range(1, len(seqs))):
        raise L2DataValidationError("L2 CSV 'seq' values must be strictly increasing.")

    ticks: list[L2Tick] = []
    for idx, row in df.iterrows():
        i = int(idx)
        bid_px = float(row["bid_price"])
        ask_px = float(row["ask_price"])
        bid_sz = float(row["bid_size"])
        ask_sz = float(row["ask_size"])
        if bid_px <= 0.0 or ask_px <= 0.0:
            raise L2DataValidationError(f"Non-positive L1 price at row {i}.")
        if bid_sz < 0.0 or ask_sz < 0.0:
            raise L2DataValidationError(f"Negative L1 size at row {i}.")
        if bid_px > ask_px:
            raise L2DataValidationError(
                f"Crossed book at row {i}: bid {bid_px} > ask {ask_px}."
            )

        bids = [L2Level(price=bid_px, size=bid_sz)]
        asks = [L2Level(price=ask_px, size=ask_sz)]

        # Optional deeper levels (bid_price_2, ask_price_2, ...)
        lvl = 2
        while f"bid_price_{lvl}" in df.columns and f"bid_size_{lvl}" in df.columns:
            bp = row[f"bid_price_{lvl}"]
            bs = row[f"bid_size_{lvl}"]
            if pd.notna(bp) and pd.notna(bs) and float(bs) > 0.0:
                bids.append(L2Level(price=float(bp), size=float(bs)))
            lvl += 1
        lvl = 2
        while f"ask_price_{lvl}" in df.columns and f"ask_size_{lvl}" in df.columns:
            ap = row[f"ask_price_{lvl}"]
            az = row[f"ask_size_{lvl}"]
            if pd.notna(ap) and pd.notna(az) and float(az) > 0.0:
                asks.append(L2Level(price=float(ap), size=float(az)))
            lvl += 1

        tbuy = float(row["traded_buy_volume"]) if "traded_buy_volume" in df.columns and pd.notna(row["traded_buy_volume"]) else 0.0
        tsell = float(row["traded_sell_volume"]) if "traded_sell_volume" in df.columns and pd.notna(row["traded_sell_volume"]) else 0.0

        mid = 0.5 * (bid_px + ask_px)
        spread_bps = (ask_px - bid_px) / mid * 10_000.0
        snap = OrderBookSnapshot(
            symbol=str(row["symbol"]),
            timestamp=ts.iloc[i].to_pydatetime(),
            seq=int(row["seq"]),
            bids=bids,
            asks=asks,
            traded_buy_volume=max(0.0, tbuy),
            traded_sell_volume=max(0.0, tsell),
        )
        ticks.append(L2Tick(snapshot=snap, mid_price=mid, spread_bps=spread_bps))
    return ticks
