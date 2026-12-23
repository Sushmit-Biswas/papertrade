# AGENTS.md

Instructions for AI coding agents and the solo developer working on **PaperTrade Arena**.

## Project in one paragraph

**PaperTrade Arena** is the companion forward-testing sandbox to **[QuantCheck](https://github.com/Sushmit-Biswas/quantcheck)**. Strategies that pass QuantCheck's historical red-team audit (`AuditReport v1.0.0`, `verdict == "PASS"`) graduate into PaperTrade Arena for deterministic, offline-first simulated **L1/L2 limit-order-book** execution featuring depth walking, **price-time queue priority**, partial fills, **latency jitter**, maker/taker fees, arrival-mid slippage attribution, and a FastAPI + CLI replay runner.

## Ground rules

1. **Deterministic & offline-first.** Every synthetic L2 feed and latency stream uses explicit `SeedSequence` seeds and runs without brokerage keys or live exchange feeds.
2. **QuantCheck gate first.** Enforce `AuditReport v1.0.0` graduation validation (`papertrade/gate.py`) by default; only bypass when explicitly requested (`allow_unverified=True`) for research/testing.
3. **Numerical discipline.** Guard against division by zero (zero volume, zero volatility, zero fill notional), NaN/Inf propagation, and negative book sizes.
4. **No secrets.** Never commit `.env` files, brokerage keys, or private exchange credentials.

## Verification commands

| Task | Command |
| --- | --- |
| Lint | `ruff check .` |
| Tests | `pytest -v` |
| CLI Replay | `python -m papertrade.cli --seed 42 --ticks 200` |
| CI | `.github/workflows/ci.yml` (runs Ruff + pytest on Python 3.12) |
