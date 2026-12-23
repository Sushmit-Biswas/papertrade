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
| `papertrade/orderbook.py` | Best-first L2 snapshot, taker depth walk (partial fills & liquidity consumption), maker queue priority. |
| `papertrade/feed.py` | Deterministic synthetic L2 snapshot + aggressive tape-volume generator. |
| `papertrade/engine.py` | Event-driven `ArenaEngine` tracking cash, position, fills, slippage vs. arrival mid, equity, drawdown, and Sharpe. |
| `papertrade/api.py` | FastAPI endpoints (`/api/health`, `/api/graduate`, `/api/sessions`, `/api/sessions/{id}/step`). |
| `papertrade/cli.py` | CLI replay runner outputting finite JSON and Markdown summary reports. |
