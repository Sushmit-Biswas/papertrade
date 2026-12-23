"""Configuration for PaperTrade Arena execution, fees, and latency simulation."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ArenaConfig(BaseModel):
    """Deterministic simulation configuration for an Arena session."""

    symbol: str = "EQ_ALP"
    initial_cash: float = Field(default=100_000.0, gt=0.0)
    maker_fee_bps: float = Field(default=0.0, ge=0.0)
    taker_fee_bps: float = Field(default=1.0, ge=0.0)
    tick_size: float = Field(default=0.01, gt=0.0)
    base_latency_ms: float = Field(default=25.0, ge=0.0)
    jitter_ms: float = Field(default=15.0, ge=0.0)
    tick_interval_ms: float = Field(default=50.0, gt=0.0)
    queue_join_fraction: float = Field(default=1.0, ge=0.0, le=1.0)
    allow_partial_fills: bool = True
    seed: int = 42
    annualization_factor: int = Field(default=252, gt=0)
