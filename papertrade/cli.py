"""CLI replay runner for PaperTrade Arena."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from papertrade.config import ArenaConfig
from papertrade.engine import ArenaEngine
from papertrade.feed import generate_synthetic_l2_feed
from papertrade.gate import verify_quantcheck_report
from papertrade.loader import load_l2_csv
from papertrade.models import OrderType
from papertrade.strategy import run_strategy_signals_sandboxed


def render_markdown_summary(metrics: dict[str, object], config: dict[str, object]) -> str:
    return "\n".join(
        [
            "# PaperTrade Arena L2 Replay Report",
            "",
            f"- **Symbol**: `{config['symbol']}` | **Seed**: `{config['seed']}`",
            f"- **Latency**: `{config['base_latency_ms']}ms` ± `{config['jitter_ms']}ms`",
            f"- **Fees**: Maker `{config['maker_fee_bps']} bps` / Taker `{config['taker_fee_bps']} bps`",
            "",
            "| Metric | Value |",
            "| --- | ---: |",
            f"| Initial Cash | ${metrics['initial_cash']:,.2f} |",
            f"| Final Equity | ${metrics['final_equity']:,.2f} |",
            f"| Total Return | {metrics['total_return']*100:+.2f}% |",
            f"| Max Drawdown | {metrics['max_drawdown']*100:.2f}% |",
            f"| Sharpe | {metrics['sharpe'] if metrics['sharpe'] is not None else 'N/A'} |",
            f"| Fill Ratio | {metrics['fill_ratio']*100:.1f}% |",
            f"| Fills (Maker / Taker) | {metrics['total_fills']} ({metrics['maker_fills']} / {metrics['taker_fills']}) |",
            f"| Cancelled Orders (Adverse Fill Qty) | {metrics.get('cancelled_orders', 0)} ({metrics.get('cancel_adverse_fill_qty', 0)}) |",
            f"| Total Fees | ${metrics['total_fees']:,.4f} |",
            f"| VWAP Slippage vs Arrival Mid | {metrics['vwap_slippage_bps']:+.2f} bps |",
            "",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a deterministic PaperTrade Arena L2 replay.")
    parser.add_argument("--symbol", default="EQ_ALP")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--ticks", type=int, default=200)
    parser.add_argument("--order-type", choices=["MARKET", "LIMIT"], default="MARKET")
    parser.add_argument("--target-quantity", type=float, default=150.0)
    parser.add_argument("--base-latency-ms", type=float, default=25.0)
    parser.add_argument("--jitter-ms", type=float, default=15.0)
    parser.add_argument("--l2-csv", type=Path, default=None, help="Optional historical L2 snapshot CSV")
    parser.add_argument("--bundle", type=Path, default=None, help="QuantCheck graduation-bundle JSON path")
    parser.add_argument("--strategy-file", type=Path, default=None, help="Graduated QuantCheck Python strategy")
    parser.add_argument("--strategy-params", default="{}", help="JSON dict of strategy params")
    parser.add_argument("--audit-report", type=Path, default=None, help="Path to QuantCheck AuditReport JSON")
    parser.add_argument("--allow-unverified", action="store_true")
    parser.add_argument("--output-json", type=Path, default=None)
    parser.add_argument("--output-md", type=Path, default=None)
    args = parser.parse_args(argv)

    bundle_code: str | None = None
    bundle_params: dict[str, object] | None = None
    audit_report_data: dict[str, object] | None = None

    if args.bundle is not None:
        bundle = json.loads(args.bundle.read_text(encoding="utf-8"))
        audit_report_data = bundle.get("audit_report")
        bundle_code = bundle.get("strategy_code") or None
        bundle_params = bundle.get("default_params") if isinstance(bundle.get("default_params"), dict) else {}
    elif args.audit_report is not None:
        audit_report_data = json.loads(args.audit_report.read_text(encoding="utf-8"))

    if audit_report_data is not None:
        gate = verify_quantcheck_report(audit_report_data, allow_unverified=args.allow_unverified)
        if not gate.admitted:
            print(f"REJECTED by QuantCheck gate: {'; '.join(gate.reasons)}")
            return 2

    cfg = ArenaConfig(
        symbol=args.symbol,
        seed=args.seed,
        base_latency_ms=args.base_latency_ms,
        jitter_ms=args.jitter_ms,
    )
    if args.l2_csv is not None:
        feed = load_l2_csv(args.l2_csv)
    else:
        feed = generate_synthetic_l2_feed(
            symbol=cfg.symbol,
            n_ticks=args.ticks,
            tick_size=cfg.tick_size,
            seed=cfg.seed,
            tick_interval_ms=cfg.tick_interval_ms,
        )

    engine = ArenaEngine(cfg)
    strat_code = (
        args.strategy_file.read_text(encoding="utf-8")
        if args.strategy_file is not None
        else bundle_code
    )
    if strat_code is not None:
        params = (
            json.loads(args.strategy_params)
            if args.strategy_file is not None or args.strategy_params != "{}"
            else (bundle_params or {})
        )
        signals = run_strategy_signals_sandboxed(strat_code, feed, params=params)
        result = engine.run_signal_replay(
            feed,
            signals,
            target_quantity=args.target_quantity,
            order_type=OrderType(args.order_type),
        )
    else:
        result = engine.run_replay(
            feed,
            target_quantity=args.target_quantity,
            order_type=OrderType(args.order_type),
        )
    md = render_markdown_summary(result.metrics, result.config)

    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(
            json.dumps(
                {
                    "config": result.config,
                    "metrics": result.metrics,
                    "equity_curve": result.equity_curve,
                    "orders": result.orders,
                    "fills": result.fills,
                },
                indent=2,
                allow_nan=False,
            ),
            encoding="utf-8",
        )
    if args.output_md is not None:
        args.output_md.parent.mkdir(parents=True, exist_ok=True)
        args.output_md.write_text(md, encoding="utf-8")

    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
