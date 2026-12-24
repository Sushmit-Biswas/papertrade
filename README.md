# PaperTrade Arena — Microstructure-Aware Forward-Testing Sandbox

**PaperTrade Arena** is the companion forward-testing sandbox to **[QuantCheck](https://github.com/Sushmit-Biswas/quantcheck)**. Strategies that pass QuantCheck's historical adversarial audit (`AuditReport v1.0.0`, `verdict == "PASS"`) graduate into PaperTrade Arena for deterministic, offline-first simulated **L1/L2 limit-order-book** execution featuring depth walking, **price-time queue priority**, partial fills, **latency jitter**, maker/taker fees, and arrival-mid slippage attribution.

---

## Key Capabilities

| Pillar | What PaperTrade Arena Simulates | Module |
| --- | --- | --- |
| **QuantCheck Graduation Gate** | Validates `AuditReport v1.0.0` JSON (`verdict == "PASS"`, zero `CRITICAL`/`HIGH` findings, no ruin) before admitting strategies. Explicit overrides supported for research (`allow_warning`, `allow_unverified`). | `papertrade/gate.py` |
| **L1/L2 Order Book & FIFO Queues** | Sorted best-first depth levels, taker **depth walking** with partial fills, and exact multi-order **FIFO price-time queue contention** (`resolve_price_level_queue`) preserving `ahead(o_j) = external_ahead + sum_{m<j} remaining(o_m)` without double-counting prints. | `papertrade/orderbook.py` |
| **Cancel-in-Flight Latency** | Both submissions and cancellations obey deterministic `SeedSequence` transit latency (`PENDING_CANCEL` until `cancel_activate_seq`), modeling **adverse-selection fills** while a cancel is in flight and queue-jump advancement once cancelled. | `papertrade/latency.py`, `papertrade/engine.py` |
| **Sandboxed Strategy Adapter** | Runs graduated QuantCheck Python strategies (`generate_signals`) inside isolated `python -I` subprocesses with AST security gate, scrubbed env + native thread caps, and `25%/50%/75%` truncation + future-bar perturbation checks. | `papertrade/strategy.py` |
| **Historical L2 CSV Loader** | Strict UTC/ISO8601, monotonic `seq`, non-crossed book, and multi-level depth loader (`load_l2_csv`) alongside the deterministic synthetic L2 feed. | `papertrade/loader.py`, `papertrade/feed.py` |
| **SQLite Persistence, API & CLI** | Durable SQLite `SessionStore` (finite JSON, `allow_nan=False`), FastAPI endpoints (`GET /api/sessions`, `POST /api/sessions`, `POST /api/portfolio-sessions`, `POST /api/graduate`, `POST /api/sessions/{id}/step`), and CLI supporting `--bundle`, `--strategy-file`, & `--l2-csv`. | `papertrade/store.py`, `papertrade/api.py`, `papertrade/cli.py` |
| **Multi-Asset Shared Margin** | `MultiAssetArenaEngine` shares one cash pool and gross-leverage guard across synchronized multi-symbol L2 books with exact per-symbol PnL attribution (`sum(net_pnl_s) == final_equity - initial_cash`). | `papertrade/portfolio.py` |

---

## Quickstart

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest ruff

# Run directly from a QuantCheck UI "Graduate to PaperTrade" bundle JSON
.venv/bin/python -m papertrade.cli --bundle path/to/papertrade_bundle.json --seed 42 --ticks 200

# Or pass a QuantCheck AuditReport and strategy file separately
.venv/bin/python -m papertrade.cli \
  --audit-report ../quantcheck/resources/reports/sample_pass_audit_report.json \
  --strategy-file ../quantcheck/resources/reference/pass_regime_trend.py \
  --strategy-params '{"fast": 10, "slow": 40}' \
  --seed 42 --ticks 200

# Replay a historical L2 CSV snapshot file
.venv/bin/python -m papertrade.cli --l2-csv path/to/l2.csv --order-type LIMIT

# Run the FastAPI server locally
.venv/bin/uvicorn papertrade.api:app --reload --port 8010

# Run lint & tests (19 tests)
.venv/bin/ruff check .
.venv/bin/pytest -v
```

---

## Architecture & Decisions

- Architecture diagram and data flow: [docs/architecture.md](docs/architecture.md)
- ADR-0001 (L2 simulation & QuantCheck graduation gate): [docs/adr/0001-papertrade-l2-simulation-and-quantcheck-gate.md](docs/adr/0001-papertrade-l2-simulation-and-quantcheck-gate.md)
- Companion historical red-team auditor: **[QuantCheck](https://github.com/Sushmit-Biswas/quantcheck)**
