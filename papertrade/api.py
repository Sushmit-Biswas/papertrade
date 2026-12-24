"""FastAPI service for PaperTrade Arena graduation gate and persistent L2 replay sessions."""

from __future__ import annotations

import os
import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from papertrade.config import ArenaConfig
from papertrade.engine import ArenaEngine
from papertrade.feed import generate_synthetic_l2_feed
from papertrade.gate import GraduationResult, verify_quantcheck_report
from papertrade.models import OrderBookSnapshot, OrderType, Side
from papertrade.portfolio import MultiAssetArenaEngine, PortfolioConfig
from papertrade.store import SessionStore
from papertrade.strategy import (
    StrategyExecutionError,
    StrategySecurityError,
    run_strategy_signals_sandboxed,
)

app = FastAPI(
    title="PaperTrade Arena API",
    version="0.3.0",
    description="Microstructure-aware L1/L2 forward-testing sandbox with QuantCheck graduation gate.",
)

_ACTIVE_ENGINES: dict[str, ArenaEngine] = {}
_DEFAULT_STORE: SessionStore | None = None


def get_store() -> SessionStore:
    global _DEFAULT_STORE
    db_path = os.environ.get("PAPERTRADE_DB_PATH", "papertrade_sessions.db")
    if _DEFAULT_STORE is None or _DEFAULT_STORE.db_path != db_path:
        _DEFAULT_STORE = SessionStore(db_path)
    return _DEFAULT_STORE


class GraduateRequest(BaseModel):
    audit_report: dict[str, Any]
    allow_warning: bool = False
    allow_unverified: bool = False


class CreateSessionRequest(BaseModel):
    config: ArenaConfig = Field(default_factory=ArenaConfig)
    audit_report: dict[str, Any] | None = None
    strategy_code: str | None = None
    strategy_params: dict[str, Any] | None = None
    order_type: OrderType = OrderType.MARKET
    target_quantity: float = Field(default=150.0, gt=0.0)
    allow_warning: bool = False
    allow_unverified: bool = False
    n_ticks: int = Field(default=120, ge=10, le=5000)


class CreatePortfolioSessionRequest(BaseModel):
    config: PortfolioConfig
    audit_report: dict[str, Any] | None = None
    order_type: OrderType = OrderType.MARKET
    allow_warning: bool = False
    allow_unverified: bool = False
    n_ticks: int = Field(default=120, ge=10, le=2000)


class StepOrderRequest(BaseModel):
    snapshot: OrderBookSnapshot | None = None
    side: Side | None = None
    quantity: float | None = Field(default=None, gt=0.0)
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = Field(default=None, gt=0.0)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "papertrade-arena", "version": "0.3.0"}


@app.post("/api/graduate", response_model=GraduationResult)
def graduate(req: GraduateRequest) -> GraduationResult:
    return verify_quantcheck_report(
        req.audit_report,
        allow_warning=req.allow_warning,
        allow_unverified=req.allow_unverified,
    )


@app.get("/api/sessions")
def list_sessions() -> list[dict[str, Any]]:
    return get_store().list_sessions()


@app.post("/api/portfolio-sessions", status_code=status.HTTP_201_CREATED)
def create_portfolio_session(req: CreatePortfolioSessionRequest) -> dict[str, Any]:
    graduation: GraduationResult | None = None
    if req.audit_report is not None:
        graduation = verify_quantcheck_report(
            req.audit_report,
            allow_warning=req.allow_warning,
            allow_unverified=req.allow_unverified,
        )
        if not graduation.admitted:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "message": "Strategy rejected by QuantCheck graduation gate.",
                    "reasons": graduation.reasons,
                },
            )
    elif not req.allow_unverified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide a QuantCheck AuditReport v1.0.0 or set allow_unverified=true.",
        )

    feeds = {
        sym.strip().upper(): generate_synthetic_l2_feed(
            symbol=sym.strip().upper(),
            n_ticks=req.n_ticks,
            initial_mid=100.0 + 15.0 * idx,
            tick_size=req.config.tick_size,
            seed=req.config.seed + idx,
            tick_interval_ms=req.config.tick_interval_ms,
        )
        for idx, sym in enumerate(req.config.symbols)
    }
    engine = MultiAssetArenaEngine(req.config)
    result = engine.run_multi_symbol_replay(feeds, order_type=req.order_type)
    session_id = str(uuid.uuid4())
    grad_dict = graduation.model_dump() if graduation else None
    get_store().save_session(
        session_id=session_id,
        config=result.config,
        graduation=grad_dict,
        metrics=result.metrics,
        equity_curve=result.equity_curve,
        orders=result.orders,
        fills=result.fills,
    )
    return {
        "session_id": session_id,
        "graduation": grad_dict,
        "metrics": result.metrics,
        "attribution": result.attribution,
        "equity_points": len(result.equity_curve),
        "total_fills": len(result.fills),
    }


@app.post("/api/sessions", status_code=status.HTTP_201_CREATED)
def create_session(req: CreateSessionRequest) -> dict[str, Any]:
    graduation: GraduationResult | None = None
    if req.audit_report is not None:
        graduation = verify_quantcheck_report(
            req.audit_report,
            allow_warning=req.allow_warning,
            allow_unverified=req.allow_unverified,
        )
        if not graduation.admitted:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail={
                    "message": "Strategy rejected by QuantCheck graduation gate.",
                    "reasons": graduation.reasons,
                },
            )
    elif not req.allow_unverified:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Provide a QuantCheck AuditReport v1.0.0 or set allow_unverified=true.",
        )

    engine = ArenaEngine(req.config)
    feed = generate_synthetic_l2_feed(
        symbol=req.config.symbol,
        n_ticks=req.n_ticks,
        tick_size=req.config.tick_size,
        seed=req.config.seed,
        tick_interval_ms=req.config.tick_interval_ms,
    )

    if req.strategy_code is not None:
        try:
            signals = run_strategy_signals_sandboxed(
                req.strategy_code,
                feed,
                params=req.strategy_params,
            )
        except StrategySecurityError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Strategy rejected by sandbox AST gate: {exc}",
            ) from exc
        except StrategyExecutionError as exc:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Strategy execution failed: {exc}",
            ) from exc
        result = engine.run_signal_replay(
            feed,
            signals,
            target_quantity=req.target_quantity,
            order_type=req.order_type,
        )
    else:
        result = engine.run_replay(
            feed,
            target_quantity=req.target_quantity,
            order_type=req.order_type,
        )

    session_id = str(uuid.uuid4())
    grad_dict = graduation.model_dump() if graduation else None
    get_store().save_session(
        session_id=session_id,
        config=result.config,
        graduation=grad_dict,
        metrics=result.metrics,
        equity_curve=result.equity_curve,
        orders=result.orders,
        fills=result.fills,
    )
    _ACTIVE_ENGINES[session_id] = engine
    return {
        "session_id": session_id,
        "graduation": grad_dict,
        "metrics": result.metrics,
        "equity_points": len(result.equity_curve),
        "total_fills": len(result.fills),
    }


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> dict[str, Any]:
    record = get_store().get_session(session_id)
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    return record


@app.post("/api/sessions/{session_id}/step")
def step_session(session_id: str, req: StepOrderRequest) -> dict[str, Any]:
    engine = _ACTIVE_ENGINES.get(session_id)
    if engine is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Active in-memory session not found for interactive stepping.",
        )
    order_out: dict[str, Any] | None = None
    if req.side is not None and req.quantity is not None:
        order = engine.submit_order(
            side=req.side,
            quantity=req.quantity,
            order_type=req.order_type,
            limit_price=req.limit_price,
        )
        order_out = order.model_dump(mode="json")
    point: dict[str, Any] | None = None
    if req.snapshot is not None:
        point = engine.on_snapshot(req.snapshot)
    metrics = engine.compute_metrics()
    get_store().save_session(
        session_id=session_id,
        config=engine.config.model_dump(),
        graduation=(get_store().get_session(session_id) or {}).get("graduation"),
        metrics=metrics,
        equity_curve=engine.equity_curve,
        orders=[o.model_dump(mode="json") for o in engine.orders.values()],
        fills=[f.model_dump(mode="json") for f in engine.fills],
    )
    return {
        "session_id": session_id,
        "order": order_out,
        "point": point,
        "metrics": metrics,
    }
