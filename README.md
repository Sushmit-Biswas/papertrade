# PaperTrade Arena — Microstructure-Aware Forward-Testing Sandbox

**PaperTrade Arena** is the companion forward-testing sandbox to **[QuantCheck](https://github.com/Sushmit-Biswas/quantcheck)**. Strategies that pass QuantCheck's historical adversarial audit (`AuditReport v1.0.0`, `verdict == "PASS"`) graduate into PaperTrade Arena for deterministic, offline-first simulated **L1/L2 limit-order-book** execution featuring depth walking, **price-time queue priority**, partial fills, **latency jitter**, maker/taker fees, and arrival-mid slippage attribution.

---

## Key Capabilities

| Pillar | What PaperTrade Arena Simulates | Module |
| --- | --- | --- |
| **QuantCheck Graduation Gate** | Validates `AuditReport v1.0.0` JSON (`verdict == "PASS"`, zero `CRITICAL`/`HIGH` findings, no ruin) before admitting strategies. Explicit overrides supported for research (`allow_warning`, `allow_unverified`). | `papertrade/gate.py` |
| **L1/L2 Order Book** | Sorted best-first depth levels, mid/spread/imbalance computation, taker **depth walking** with optional partial fills, and liquidity consumption across same-tick orders. | `papertrade/orderbook.py` |
| **Queue Priority (Maker)** | Resting limit orders join behind displayed size (`ahead_qty`), drained causally by opposing aggressive tape volume or immediate fill on price-through crosses. | `papertrade/orderbook.py` |
| **Latency Jitter** | Explicit `SeedSequence` base latency + symmetric jitter clipped at `0 ms`, discretely mapped onto feed tick arrival (`activate_seq`). | `papertrade/latency.py` |
| **Event-Driven Replay Engine** | Tracks cash, positions, open/pending/partial/filled orders, maker/taker fees, arrival-mid slippage (bps), equity curve, max drawdown, Sharpe, fill ratio, and turnover with strict finite JSON output. | `papertrade/engine.py` |
| **FastAPI & CLI** | Offline REST API (`GET /api/health`, `POST /api/graduate`, `POST /api/sessions`, `GET /api/sessions/{id}`, `POST /api/sessions/{id}/step`) and reproducible CLI runner. | `papertrade/api.py`, `papertrade/cli.py` |

---

## Quickstart

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest ruff

# Run a deterministic L2 replay from the CLI
.venv/bin/python -m papertrade.cli --seed 42 --ticks 200 --order-type MARKET

# Gate admission using a QuantCheck PASS AuditReport JSON
.venv/bin/python -m papertrade.cli \
  --audit-report ../quantcheck/resources/reports/sample_pass_audit_report.json \
  --seed 42 --ticks 200

# Run the FastAPI server locally
.venv/bin/uvicorn papertrade.api:app --reload --port 8010

# Run lint & tests
.venv/bin/ruff check .
.venv/bin/pytest -v
```

---

## Architecture & Decisions

- Architecture diagram and data flow: [docs/architecture.md](docs/architecture.md)
- ADR-0001 (L2 simulation & QuantCheck graduation gate): [docs/adr/0001-papertrade-l2-simulation-and-quantcheck-gate.md](docs/adr/0001-papertrade-l2-simulation-and-quantcheck-gate.md)
- Companion historical red-team auditor: **[QuantCheck](https://github.com/Sushmit-Biswas/quantcheck)**
