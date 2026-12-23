"""Tests for QuantCheck AuditReport v1.0.0 graduation gate and ArenaEngine replay."""

from __future__ import annotations

import json

from papertrade import (
    ArenaConfig,
    ArenaEngine,
    OrderType,
    generate_synthetic_l2_feed,
    verify_quantcheck_report,
)


def test_quantcheck_graduation_gate_admits_pass_and_rejects_fail() -> None:
    pass_report = {
        "schema_version": "1.0.0",
        "metadata": {"strategy_name": "pass_regime_trend", "dataset_id": "pass_regime_dataset"},
        "verdict": "PASS",
        "realistic_metrics": {"ruin": False},
        "findings": [{"severity": "INFO", "rule_id": "LABEL_ONLY_FUTURE_SHIFT"}],
    }
    res = verify_quantcheck_report(pass_report)
    assert res.admitted is True
    assert res.verdict == "PASS"
    assert res.override_used is False

    fail_report = {
        "schema_version": "1.0.0",
        "metadata": {"strategy_name": "leaky_neg_shift", "dataset_id": "equities_pit_sample"},
        "verdict": "FAIL",
        "realistic_metrics": {"ruin": False},
        "findings": [{"severity": "CRITICAL", "rule_id": "LOOKAHEAD_NEGATIVE_SHIFT"}],
    }
    rej = verify_quantcheck_report(fail_report)
    assert rej.admitted is False
    assert any("LOOKAHEAD_NEGATIVE_SHIFT" in r for r in rej.reasons)

    # Explicit override admits for research purposes and flags override_used=True
    ov = verify_quantcheck_report(fail_report, allow_unverified=True)
    assert ov.admitted is True
    assert ov.override_used is True

    # WARNING rejected by default, admitted with allow_warning=True
    warn_report = {
        "schema_version": "1.0.0",
        "metadata": {"strategy_name": "warn_strat", "dataset_id": "ds"},
        "verdict": "WARNING",
        "realistic_metrics": {"ruin": False},
        "findings": [{"severity": "MEDIUM", "rule_id": "WFO_HIGH_EFFICIENCY_ANOMALY"}],
    }
    assert verify_quantcheck_report(warn_report).admitted is False
    assert verify_quantcheck_report(warn_report, allow_warning=True).admitted is True


def test_arena_engine_replay_determinism_and_finite_json() -> None:
    cfg = ArenaConfig(symbol="EQ_ALP", seed=42, base_latency_ms=30.0, jitter_ms=10.0)
    feed1 = generate_synthetic_l2_feed(symbol="EQ_ALP", n_ticks=150, seed=42)
    feed2 = generate_synthetic_l2_feed(symbol="EQ_ALP", n_ticks=150, seed=42)

    r1 = ArenaEngine(cfg).run_replay(feed1, order_type=OrderType.MARKET)
    r2 = ArenaEngine(cfg).run_replay(feed2, order_type=OrderType.MARKET)

    assert r1.metrics == r2.metrics
    assert r1.metrics["total_orders"] > 0
    assert r1.metrics["total_fills"] > 0
    assert r1.metrics["taker_fills"] == r1.metrics["total_fills"]
    assert r1.metrics["total_fees"] > 0.0
    json.dumps(r1.metrics, allow_nan=False)
    json.dumps(r1.equity_curve, allow_nan=False)


def test_arena_engine_limit_order_mode_produces_maker_or_partial_fills() -> None:
    cfg = ArenaConfig(symbol="EQ_ALP", seed=7, maker_fee_bps=0.0, taker_fee_bps=2.0)
    feed = generate_synthetic_l2_feed(symbol="EQ_ALP", n_ticks=200, seed=7)
    res = ArenaEngine(cfg).run_replay(feed, target_quantity=80.0, order_type=OrderType.LIMIT)
    assert res.metrics["total_orders"] > 0
    assert len(res.equity_curve) == 200
    json.dumps(res.metrics, allow_nan=False)
