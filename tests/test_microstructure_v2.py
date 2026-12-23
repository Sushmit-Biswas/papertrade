"""Deep microstructure, FIFO queue, cancel latency, sandbox, L2 CSV, and persistence tests."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from papertrade import (
    ArenaConfig,
    ArenaEngine,
    L2DataValidationError,
    L2Level,
    OrderBookSnapshot,
    OrderStatus,
    OrderType,
    SessionStore,
    Side,
    StrategyExecutionError,
    StrategySecurityError,
    generate_synthetic_l2_feed,
    load_l2_csv,
    run_strategy_signals_sandboxed,
)
from papertrade.api import app


def _snap(
    seq: int,
    *,
    best_bid: float = 100.00,
    bid_size: float = 100.0,
    best_ask: float = 100.02,
    ask_size: float = 100.0,
    traded_buy: float = 0.0,
    traded_sell: float = 0.0,
) -> OrderBookSnapshot:
    return OrderBookSnapshot(
        symbol="EQ_ALP",
        timestamp=datetime(2025, 1, 2, 9, 30, tzinfo=UTC) + timedelta(milliseconds=seq * 50),
        seq=seq,
        bids=[L2Level(price=best_bid, size=bid_size), L2Level(price=best_bid - 0.01, size=200.0)],
        asks=[L2Level(price=best_ask, size=ask_size), L2Level(price=best_ask + 0.01, size=200.0)],
        traded_buy_volume=traded_buy,
        traded_sell_volume=traded_sell,
    )


def test_cancel_in_flight_adverse_selection_and_final_cancel() -> None:
    # Deterministic 1-tick transit latency (50ms / 50ms = 1 tick, zero jitter)
    cfg = ArenaConfig(base_latency_ms=50.0, jitter_ms=0.0, tick_interval_ms=50.0, seed=1)
    eng = ArenaEngine(cfg)

    eng.on_snapshot(_snap(0, bid_size=20.0))
    # Submit BUY limit at 100.00 (arrives at seq=1, ahead=20)
    ord1 = eng.submit_order(side=Side.BUY, quantity=50.0, order_type=OrderType.LIMIT, limit_price=100.00)
    assert ord1.activate_seq == 1
    assert ord1.status == OrderStatus.PENDING_LATENCY

    eng.on_snapshot(_snap(1, bid_size=20.0))
    assert ord1.arrived is True
    assert ord1.status == OrderStatus.OPEN
    assert ord1.ahead_qty == pytest.approx(20.0)

    # Request cancel at seq=1 -> cancel arrives at seq=2 (still exposed during seq=1->2? Wait:
    # test adverse fill on tick where cancel requested while still in transit before cancel_activate_seq!)
    eng.cancel_order(ord1.id)
    assert ord1.status == OrderStatus.PENDING_CANCEL
    assert ord1.cancel_activate_seq == 2

    # Force a 2-tick cancel transit to expose tick seq=2 before cancel completes at seq=3
    ord1.cancel_activate_seq = 3
    # Aggressive sell sweep hits at seq=2 while cancel is STILL in flight -> adverse fill of 50!
    eng.on_snapshot(_snap(2, bid_size=20.0, traded_sell=70.0))
    assert ord1.filled_qty == pytest.approx(50.0)
    assert ord1.status == OrderStatus.FILLED
    assert eng.cancel_adverse_fill_qty == pytest.approx(50.0)


def test_cancel_completion_advances_behind_order_in_queue() -> None:
    cfg = ArenaConfig(base_latency_ms=0.0, jitter_ms=0.0, tick_interval_ms=50.0, seed=1)
    eng = ArenaEngine(cfg)
    eng.on_snapshot(_snap(0, bid_size=100.0))

    o1 = eng.submit_order(side=Side.BUY, quantity=60.0, order_type=OrderType.LIMIT, limit_price=100.00)
    o2 = eng.submit_order(side=Side.BUY, quantity=50.0, order_type=OrderType.LIMIT, limit_price=100.00)
    assert o1.ahead_qty == pytest.approx(100.0)
    assert o2.ahead_qty == pytest.approx(160.0)

    # Zero-latency cancel on o1 frees 60 shares ahead of o2
    eng.cancel_order(o1.id)
    assert o1.status == OrderStatus.CANCELLED
    assert o2.ahead_qty == pytest.approx(100.0)


def test_multi_order_fifo_queue_contention_no_double_counting() -> None:
    cfg = ArenaConfig(base_latency_ms=0.0, jitter_ms=0.0, tick_interval_ms=50.0, seed=1)
    eng = ArenaEngine(cfg)
    eng.on_snapshot(_snap(0, bid_size=100.0))

    o1 = eng.submit_order(side=Side.BUY, quantity=60.0, order_type=OrderType.LIMIT, limit_price=100.00)
    o2 = eng.submit_order(side=Side.BUY, quantity=50.0, order_type=OrderType.LIMIT, limit_price=100.00)

    # External queue=100, o1=60, o2=50. Total aggressive sell print=180.
    # Exact FIFO outcome: 100 external drained, o1 fills 60 (complete), o2 fills 20 (partial).
    eng.on_snapshot(_snap(1, bid_size=100.0, traded_sell=180.0))
    assert o1.filled_qty == pytest.approx(60.0)
    assert o1.status == OrderStatus.FILLED
    assert o2.filled_qty == pytest.approx(20.0)
    assert o2.status == OrderStatus.PARTIALLY_FILLED
    assert o2.ahead_qty == pytest.approx(0.0)


def test_accounting_conservation_invariant_across_replay() -> None:
    cfg = ArenaConfig(initial_cash=100_000.0, maker_fee_bps=0.5, taker_fee_bps=1.5, seed=11)
    eng = ArenaEngine(cfg)
    feed = generate_synthetic_l2_feed(n_ticks=200, seed=11)
    res = eng.run_replay(feed, target_quantity=120.0, order_type=OrderType.MARKET)

    # Reconstruct cash & position independently strictly from fills ledger
    cash = 100_000.0
    pos = 0.0
    fees = 0.0
    for f in res.fills:
        sign = 1.0 if f["side"] == "BUY" else -1.0
        cash -= sign * (f["price"] * f["quantity"]) + f["fee"]
        pos += sign * f["quantity"]
        fees += f["fee"]

    last_pt = res.equity_curve[-1]
    assert pos == pytest.approx(last_pt["position"], abs=1e-4)
    assert cash == pytest.approx(last_pt["cash"], abs=1e-2)
    assert cash + pos * last_pt["mid"] == pytest.approx(last_pt["equity"], abs=1e-2)
    assert fees == pytest.approx(res.metrics["total_fees"], abs=1e-2)


def test_strategy_sandbox_security_causality_and_clean_execution() -> None:
    feed = generate_synthetic_l2_feed(n_ticks=80, seed=42)

    with pytest.raises(StrategySecurityError):
        run_strategy_signals_sandboxed(
            "import os\ndef generate_signals(df, params=None): return df['close'] * 0\n",
            feed,
        )

    with pytest.raises(StrategySecurityError):
        run_strategy_signals_sandboxed(
            "def generate_signals(df, params=None): return eval('df[\"close\"] * 0')\n",
            feed,
        )

    # Sneaky lookahead strategy must fail causal prefix invariance inside sandbox
    with pytest.raises(StrategyExecutionError, match="Causal prefix violation"):
        run_strategy_signals_sandboxed(
            "def generate_signals(df, params=None): return (df['close'].shift(-1) > df['close']).astype(float).fillna(0.0)\n",
            feed,
        )

    clean_code = (
        "import pandas as pd\n"
        "def generate_signals(df, params=None):\n"
        "    p = params or {}\n"
        "    f = df['close'].rolling(int(p.get('fast', 5)), min_periods=1).mean()\n"
        "    s = df['close'].rolling(int(p.get('slow', 15)), min_periods=1).mean()\n"
        "    return (f > s).astype(float).fillna(0.0)\n"
    )
    sigs = run_strategy_signals_sandboxed(clean_code, feed, params={"fast": 5, "slow": 15})
    assert len(sigs) == 80
    assert all(-1.0 <= v <= 1.0 for v in sigs)


def test_l2_csv_loader_validation_and_roundtrip(tmp_path: Path) -> None:
    good = tmp_path / "l2_good.csv"
    good.write_text(
        "timestamp,symbol,seq,bid_price,bid_size,ask_price,ask_size,bid_price_2,bid_size_2,ask_price_2,ask_size_2,traded_buy_volume,traded_sell_volume\n"
        "2025-01-02T09:30:00Z,EQ_ALP,0,100.00,100,100.02,120,99.99,200,100.03,250,30,45\n"
        "2025-01-02T09:30:00.050Z,EQ_ALP,1,100.01,110,100.03,130,100.00,210,100.04,260,50,20\n",
        encoding="utf-8",
    )
    ticks = load_l2_csv(good)
    assert len(ticks) == 2
    assert len(ticks[0].snapshot.bids) == 2
    assert ticks[0].snapshot.traded_sell_volume == pytest.approx(45.0)

    crossed = tmp_path / "l2_crossed.csv"
    crossed.write_text(
        "timestamp,symbol,seq,bid_price,bid_size,ask_price,ask_size\n"
        "2025-01-02T09:30:00Z,EQ_ALP,0,100.05,100,100.02,120\n",
        encoding="utf-8",
    )
    with pytest.raises(L2DataValidationError, match="Crossed book"):
        load_l2_csv(crossed)


def test_sqlite_session_store_and_api_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "sessions.db"
    monkeypatch.setenv("PAPERTRADE_DB_PATH", str(db_file))
    client = TestClient(app)

    pass_report = {
        "schema_version": "1.0.0",
        "metadata": {"strategy_name": "pass_regime_trend", "dataset_id": "pass_regime_dataset"},
        "verdict": "PASS",
        "realistic_metrics": {"ruin": False},
        "findings": [],
    }
    clean_code = (
        "def generate_signals(df, params=None):\n"
        "    f = df['close'].rolling(5, min_periods=5).mean()\n"
        "    s = df['close'].rolling(15, min_periods=15).mean()\n"
        "    return (f > s).astype(float).fillna(0.0)\n"
    )
    resp = client.post(
        "/api/sessions",
        json={"audit_report": pass_report, "strategy_code": clean_code, "n_ticks": 80},
    )
    assert resp.status_code == 201
    sid = resp.json()["session_id"]

    # Read back through a brand-new SessionStore instance (simulates restart)
    reloaded = SessionStore(db_file).get_session(sid)
    assert reloaded is not None
    assert reloaded["session_id"] == sid
    assert reloaded["graduation"]["admitted"] is True
    assert len(reloaded["equity_curve"]) == 80
    json.dumps(reloaded, allow_nan=False)

    listed = client.get("/api/sessions")
    assert listed.status_code == 200
    assert any(item["session_id"] == sid for item in listed.json())
