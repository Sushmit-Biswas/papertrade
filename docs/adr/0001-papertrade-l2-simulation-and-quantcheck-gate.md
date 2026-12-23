# ADR-0001: Simulated L1/L2 Execution, Queue Priority & QuantCheck Graduation Gate

- **Date:** 2026-12-23
- **Status:** Accepted

## Context

QuantCheck performs daily OHLCV backtest auditing with a 4-component cost and Almgren-Chriss square-root market-impact model (see QuantCheck `ADR-0002`), explicitly deferring L1/L2 order-book depth, queue priority, partial fills, and latency jitter to **PaperTrade Arena**.

## Decision

1. **QuantCheck Graduation Gate (`papertrade/gate.py`)**: Admit only strategies carrying a `1.x` QuantCheck `AuditReport` with `verdict == "PASS"`, zero `CRITICAL`/`HIGH` findings, and `ruin == False` by default. Provide explicit `allow_warning` and `allow_unverified` overrides for research runs.
2. **Deterministic L2 Order Book (`papertrade/orderbook.py`)**: Walk opposing depth levels for taker orders (mutating snapshot liquidity so same-tick orders cannot double-consume depth) and model maker resting limit orders with `ahead_qty` queue position drained by opposing aggressive tape volume or immediate price-through crosses.
3. **Seeded Latency Jitter (`papertrade/latency.py`)**: Use `np.random.SeedSequence` with symmetric jitter clipped at `0 ms` so order activation stays strictly causal and reproducible.

## Consequences

- Zero external brokerage APIs or credentials required for deterministic forward-testing validation.
- Strategies passing QuantCheck's `PASS` reference gate can be replayed directly through the CLI or FastAPI server to inspect fill ratio, maker/taker split, and arrival-mid slippage under realistic queue mechanics.
