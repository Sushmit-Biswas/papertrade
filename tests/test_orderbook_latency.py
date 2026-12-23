"""Unit tests for SimulatedOrderBook L2 depth walking, queue priority, and LatencyModel."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from papertrade import (
    L2Level,
    LatencyModel,
    Order,
    OrderBookSnapshot,
    OrderStatus,
    OrderType,
    Side,
    SimulatedOrderBook,
)


def _sample_snapshot(
    *,
    traded_buy: float = 0.0,
    traded_sell: float = 0.0,
    best_bid: float = 100.00,
    best_ask: float = 100.02,
) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        symbol="EQ_ALP",
        timestamp=datetime(2025, 1, 2, 9, 30, tzinfo=UTC),
        seq=0,
        bids=[
            L2Level(price=best_bid - 0.02, size=200.0),
            L2Level(price=best_bid, size=100.0),
            L2Level(price=best_bid - 0.01, size=150.0),
        ],
        asks=[
            L2Level(price=best_ask + 0.02, size=300.0),
            L2Level(price=best_ask, size=100.0),
            L2Level(price=best_ask + 0.01, size=150.0),
        ],
        traded_buy_volume=traded_buy,
        traded_sell_volume=traded_sell,
    )


def test_orderbook_sorts_best_first_and_computes_metrics() -> None:
    book = SimulatedOrderBook(_sample_snapshot())
    assert book.best_bid == pytest.approx(100.00)
    assert book.best_ask == pytest.approx(100.02)
    assert book.mid == pytest.approx(100.01)
    assert book.spread_bps == pytest.approx((0.02 / 100.01) * 10_000.0)
    assert book.imbalance == pytest.approx((450.0 - 550.0) / 1000.0)


def test_walk_book_depth_partial_fills_and_consumption() -> None:
    book = SimulatedOrderBook(_sample_snapshot())
    # Buy 180 shares: takes 100 @ 100.02 + 80 @ 100.03
    fills = book.walk_book(Side.BUY, 180.0)
    assert fills == [(100.02, 100.0), (100.03, 80.0)]
    # Subsequent walk sees depleted depth (only 70 left at 100.03)
    fills2 = book.walk_book(Side.BUY, 100.0, limit_price=100.03)
    assert fills2 == [(100.03, 70.0)]
    # Disallow partial fills rejects when insufficient size
    assert book.walk_book(Side.BUY, 500.0, allow_partial_fills=False) == []


def test_resting_limit_queue_priority_and_price_through() -> None:
    order = Order(
        id="ord1",
        symbol="EQ_ALP",
        side=Side.BUY,
        order_type=OrderType.LIMIT,
        quantity=100.0,
        limit_price=100.00,
        submitted_seq=0,
        activate_seq=0,
        latency_ms=0.0,
        arrival_mid=100.01,
        ahead_qty=120.0,
        status=OrderStatus.OPEN,
    )
    # 80 aggressive sells drain queue ahead (120 -> 40), zero fill yet
    b1 = SimulatedOrderBook(_sample_snapshot(traded_sell=80.0))
    assert b1.compute_resting_limit_fill(order) == 0.0
    assert order.ahead_qty == pytest.approx(40.0)

    # Next 90 aggressive sells clear remaining 40 ahead and fill 50
    b2 = SimulatedOrderBook(_sample_snapshot(traded_sell=90.0))
    assert b2.compute_resting_limit_fill(order) == pytest.approx(50.0)
    assert order.ahead_qty == 0.0
    order.filled_qty += 50.0

    # Price crossing through limit fills remaining 50 immediately
    b3 = SimulatedOrderBook(_sample_snapshot(best_bid=99.97, best_ask=99.99))
    assert b3.compute_resting_limit_fill(order) == pytest.approx(50.0)


def test_latency_model_is_deterministic_and_non_negative() -> None:
    m1 = LatencyModel(base_latency_ms=25.0, jitter_ms=20.0, tick_interval_ms=50.0, seed=99)
    m2 = LatencyModel(base_latency_ms=25.0, jitter_ms=20.0, tick_interval_ms=50.0, seed=99)
    s1 = [m1.sample_tick_delay() for _ in range(10)]
    s2 = [m2.sample_tick_delay() for _ in range(10)]
    assert s1 == s2
    assert all(ticks >= 0 and ms >= 0.0 for ticks, ms in s1)

    zero_lat = LatencyModel(base_latency_ms=0.0, jitter_ms=0.0, tick_interval_ms=50.0, seed=1)
    assert zero_lat.sample_tick_delay() == (0, 0.0)
