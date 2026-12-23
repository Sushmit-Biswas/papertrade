"""Core data contracts for PaperTrade Arena L1/L2 order-book simulation."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field


class Side(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(StrEnum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class OrderStatus(StrEnum):
    PENDING_LATENCY = "PENDING_LATENCY"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    PENDING_CANCEL = "PENDING_CANCEL"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


class L2Level(BaseModel):
    """Single aggregated price level in the limit order book."""

    price: float = Field(gt=0.0)
    size: float = Field(ge=0.0)


class OrderBookSnapshot(BaseModel):
    """Point-in-time L2 order-book snapshot with sorted best-first levels."""

    symbol: str
    timestamp: datetime
    seq: int = Field(ge=0)
    bids: list[L2Level] = Field(default_factory=list)
    asks: list[L2Level] = Field(default_factory=list)
    traded_buy_volume: float = Field(default=0.0, ge=0.0)
    traded_sell_volume: float = Field(default=0.0, ge=0.0)


class Order(BaseModel):
    """Simulated order with explicit latency arrival, cancel transit, and queue-priority tracking."""

    id: str
    symbol: str
    side: Side
    order_type: OrderType
    quantity: float = Field(gt=0.0)
    limit_price: float | None = Field(default=None, gt=0.0)
    submitted_seq: int = Field(ge=0)
    submit_counter: int = Field(default=0, ge=0)
    activate_seq: int = Field(ge=0)
    latency_ms: float = Field(ge=0.0)
    cancel_requested_seq: int | None = Field(default=None, ge=0)
    cancel_activate_seq: int | None = Field(default=None, ge=0)
    arrival_mid: float = Field(gt=0.0)
    filled_qty: float = Field(default=0.0, ge=0.0)
    ahead_qty: float = Field(default=0.0, ge=0.0)
    arrived: bool = False
    status: OrderStatus = OrderStatus.PENDING_LATENCY

    @property
    def remaining_qty(self) -> float:
        return max(0.0, self.quantity - self.filled_qty)


class Fill(BaseModel):
    """Executed fill (partial or complete) attributed to maker or taker liquidity."""

    order_id: str
    symbol: str
    side: Side
    seq: int
    timestamp: datetime
    price: float = Field(gt=0.0)
    quantity: float = Field(gt=0.0)
    fee: float = Field(ge=0.0)
    liquidity: Literal["MAKER", "TAKER"]
    arrival_mid: float = Field(gt=0.0)
    slippage_bps: float
