# PaperTrade Arena Architecture

```mermaid
flowchart LR
    QC["QuantCheck AuditReport v1.0.0"] --> Gate["papertrade/gate.py"]
    Gate -->|admitted: PASS| Engine["papertrade/engine.py (ArenaEngine)"]
    Feed["papertrade/feed.py (L2Tick stream)"] --> Engine
    Lat["papertrade/latency.py (SeedSequence jitter)"] --> Engine
    Book["papertrade/orderbook.py (Depth & Queue Priority)"] <--> Engine
    Engine --> API["papertrade/api.py (FastAPI)"]
    Engine --> CLI["papertrade/cli.py (JSON / Markdown)"]
```

## Module Map

| Module | Responsibility |
| --- | --- |
| `papertrade/config.py` | `ArenaConfig` Pydantic model (fees, tick size, latency/jitter, queue join fraction, seed). |
| `papertrade/models.py` | Typed DTOs for `L2Level`, `OrderBookSnapshot`, `Order`, `Fill`, and order/side enums. |
| `papertrade/gate.py` | `verify_quantcheck_report()` enforcing `AuditReport v1.0.0` `PASS` graduation policy. |
| `papertrade/latency.py` | Deterministic `SeedSequence` latency sampling mapped onto discrete tick delays. |
| `papertrade/orderbook.py` | Best-first L2 snapshot, taker depth walk (partial fills & liquidity consumption), exact multi-order FIFO queue priority (`resolve_price_level_queue`). |
| `papertrade/strategy.py` | AST-gated isolated `python -I` subprocess adapter for graduated QuantCheck strategies with multi-cutpoint truncation & perturbation checks. |
| `papertrade/loader.py` | Strict historical L2 CSV loader (`ISO8601` UTC, monotonic `seq`, non-crossed book, multi-level depth). |
| `papertrade/feed.py` | Deterministic synthetic L2 snapshot + aggressive tape-volume generator. |
| `papertrade/engine.py` | Event-driven `ArenaEngine` with `PENDING_CANCEL` adverse selection, FIFO queue contention, fees, slippage, equity, drawdown, and Sharpe. |
| `papertrade/store.py` | SQLite `SessionStore` persisting finite-JSON replay sessions across restarts. |
| `papertrade/api.py` | FastAPI endpoints (`/api/health`, `/api/graduate`, `/api/sessions`, `/api/sessions/{id}/step`). |
| `papertrade/cli.py` | CLI replay runner supporting `--audit-report`, `--strategy-file`, and `--l2-csv`. |
