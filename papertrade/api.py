"""FastAPI service for PaperTrade Arena graduation gate and forward-test sessions."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import FastAPI, HTTPException, status
from pydantic import BaseModel, Field

from papertrade.config import ArenaConfig
from papertrade.engine import ArenaEngine
from papertrade.feed import generate_synthetic_l2_feed
from papertrade.gate import GraduationResult, verify_quantcheck_report
from papertrade.models import OrderBookSnapshot, OrderType, Side

app = FastAPI(
    title="PaperTrade Arena API",
    version="0.1.0",
    description="Microstructure-aware L1/L2 forward-testing sandbox with QuantCheck graduation gate.",
)

_SESSIONS: dict[str, ArenaEngine] = {}


class GraduateRequest(BaseModel):
    audit_report: dict[str, Any]
    allow_warning: bool = False
    allow_unverified: bool = False


class CreateSessionRequest(BaseModel):
    config: ArenaConfig = Field(default_factory=ArenaConfig)
    audit_report: dict[str, Any] | None = None
    allow_warning: bool = False
    allow_unverified: bool = False
    n_ticks: int = Field(default=120, ge=10, le=5000)


class StepOrderRequest(BaseModel):
    snapshot: OrderBookSnapshot | None = None
    side: Side | None = None
    quantity: float | None = Field(default=None, gt=0.0)
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = Field(default=None, gt=0.0)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "service": "papertrade-arena", "version": "0.1.0"}


@app.post("/api/graduate", response_model=GraduationResult)
def graduate(req: GraduateRequest) -> GraduationResult:
    return verify_quantcheck_report(
        req.audit_report,
        allow_warning=req.allow_warning,
        allow_unverified=req.allow_unverified,
    )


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
                detail={"message": "Strategy rejected by QuantCheck graduation gate.", "reasons": graduation.reasons},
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
    result = engine.run_replay(feed)
    session_id = str(uuid.uuid4())
    _SESSIONS[session_id] = engine
    return {
        "session_id": session_id,
        "graduation": graduation.model_dump() if graduation else None,
        "metrics": result.metrics,
        "equity_points": len(result.equity_curve),
        "total_fills": len(result.fills),
    }


@app.get("/api/sessions/{session_id}")
def get_session(session_id: str) -> dict[str, Any]:
    engine = _SESSIONS.get(session_id)
    if engine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
    return {
        "session_id": session_id,
        "config": engine.config.model_dump(),
        "metrics": engine.compute_metrics(),
        "equity_curve": engine.equity_curve,
        "orders": [o.model_dump(mode="json") for o in engine.orders.values()],
        "fills": [f.model_dump(mode="json") for f in engine.fills],
    }


@app.post("/api/sessions/{session_id}/step")
def step_session(session_id: str, req: StepOrderRequest) -> dict[str, Any]:
    engine = _SESSIONS.get(session_id)
    if engine is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Session not found.")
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
    return {
        "session_id": session_id,
        "order": order_out,
        "point": point,
        "metrics": engine.compute_metrics(),
    }
