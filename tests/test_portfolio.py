"""Tests for MultiAssetArenaEngine shared margin, leverage guard, and per-symbol attribution."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from papertrade import (
    MultiAssetArenaEngine,
    OrderStatus,
    PortfolioConfig,
    Side,
    generate_synthetic_l2_feed,
)
from papertrade.api import app


def test_multi_asset_shared_margin_leverage_guard_and_attribution() -> None:
    cfg = PortfolioConfig(
        symbols=["EQ_ALP", "EQ_BET"],
        initial_cash=100_000.0,
        max_gross_leverage=1.0,
        taker_fee_bps=1.0,
        base_latency_ms=0.0,
        jitter_ms=0.0,
        seed=42,
    )
    eng = MultiAssetArenaEngine(cfg)
    f_alp = generate_synthetic_l2_feed(symbol="EQ_ALP", n_ticks=120, initial_mid=100.0, seed=10)
    f_bet = generate_synthetic_l2_feed(symbol="EQ_BET", n_ticks=120, initial_mid=50.0, seed=20)

    # Seed initial snapshots and prove pre-trade gross leverage guard rejects oversized order
    eng.on_snapshot(f_alp[0].snapshot)
    eng.on_snapshot(f_bet[0].snapshot)
    oversized = eng.submit_order(symbol="EQ_ALP", side=Side.BUY, quantity=2_000.0)
    assert oversized.status == OrderStatus.REJECTED

    # Full synchronized multi-symbol replay
    eng2 = MultiAssetArenaEngine(cfg)
    res = eng2.run_multi_symbol_replay({"EQ_ALP": f_alp, "EQ_BET": f_bet})
    assert set(res.attribution.keys()) == {"EQ_ALP", "EQ_BET"}
    assert res.metrics["total_fills"] > 0

    # Exact portfolio conservation invariant: sum(net_pnl_s) == final_equity - initial_cash
    sum_net_pnl = sum(v["net_pnl"] for v in res.attribution.values())
    delta_equity = res.metrics["final_equity"] - res.metrics["initial_cash"]
    assert sum_net_pnl == pytest.approx(delta_equity, abs=1e-2)
    json.dumps(res.metrics, allow_nan=False)
    json.dumps(res.attribution, allow_nan=False)


def test_api_portfolio_sessions_gate_and_persistence(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PAPERTRADE_DB_PATH", str(tmp_path / "pf.db"))
    client = TestClient(app)

    pass_report = {
        "schema_version": "1.0.0",
        "metadata": {"strategy_name": "pass_ref", "dataset_id": "pass_ds"},
        "verdict": "PASS",
        "realistic_metrics": {"ruin": False},
        "findings": [],
    }
    resp = client.post(
        "/api/portfolio-sessions",
        json={
            "config": {"symbols": ["EQ_ALP", "EQ_BET"], "initial_cash": 200000.0, "max_gross_leverage": 1.0},
            "audit_report": pass_report,
            "n_ticks": 60,
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert set(body["attribution"].keys()) == {"EQ_ALP", "EQ_BET"}

    loaded = client.get(f"/api/sessions/{body['session_id']}")
    assert loaded.status_code == 200
    assert loaded.json()["graduation"]["admitted"] is True
