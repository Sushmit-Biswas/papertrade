"""PaperTrade Arena: Microstructure-aware L1/L2 forward-testing sandbox."""

from papertrade.config import ArenaConfig
from papertrade.engine import ArenaEngine, ArenaResult
from papertrade.feed import L2Tick, generate_synthetic_l2_feed
from papertrade.gate import GraduationResult, verify_quantcheck_report
from papertrade.latency import LatencyModel
from papertrade.loader import L2DataValidationError, load_l2_csv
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
from papertrade.portfolio import MultiAssetArenaEngine, PortfolioConfig, PortfolioResult
from papertrade.store import SessionStore
from papertrade.strategy import (
    StrategyExecutionError,
    StrategySecurityError,
    build_causal_ohlcv_from_feed,
    run_strategy_signals_sandboxed,
    validate_strategy_ast,
)

__all__ = [
    "ArenaConfig",
    "ArenaEngine",
    "ArenaResult",
    "Fill",
    "GraduationResult",
    "L2DataValidationError",
    "L2Level",
    "L2Tick",
    "LatencyModel",
    "MultiAssetArenaEngine",
    "Order",
    "OrderBookSnapshot",
    "OrderStatus",
    "OrderType",
    "PortfolioConfig",
    "PortfolioResult",
    "SessionStore",
    "Side",
    "SimulatedOrderBook",
    "StrategyExecutionError",
    "StrategySecurityError",
    "build_causal_ohlcv_from_feed",
    "generate_synthetic_l2_feed",
    "load_l2_csv",
    "run_strategy_signals_sandboxed",
    "validate_strategy_ast",
    "verify_quantcheck_report",
]
