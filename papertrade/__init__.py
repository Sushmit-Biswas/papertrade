"""PaperTrade Arena: Microstructure-aware L1/L2 forward-testing sandbox."""

from papertrade.config import ArenaConfig
from papertrade.engine import ArenaEngine, ArenaResult
from papertrade.feed import L2Tick, generate_synthetic_l2_feed
from papertrade.gate import GraduationResult, verify_quantcheck_report
from papertrade.latency import LatencyModel
from papertrade.models import (
    Fill,
    L2Level,
    Order,
    OrderBookSnapshot,
    OrderStatus,
    OrderType,
    Side,
)
from papertrade.orderbook import SimulatedOrderBook

__all__ = [
    "ArenaConfig",
    "ArenaEngine",
    "ArenaResult",
    "Fill",
    "GraduationResult",
    "L2Level",
    "L2Tick",
    "LatencyModel",
    "Order",
    "OrderBookSnapshot",
    "OrderStatus",
    "OrderType",
    "Side",
    "SimulatedOrderBook",
    "generate_synthetic_l2_feed",
    "verify_quantcheck_report",
]
