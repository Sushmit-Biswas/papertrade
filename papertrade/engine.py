"""Event-driven L1/L2 forward-testing ArenaEngine with cancel latency & FIFO queue priority."""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np

from papertrade.config import ArenaConfig
from papertrade.feed import L2Tick
from papertrade.latency import LatencyModel
from papertrade.models import Fill, Order, OrderBookSnapshot, OrderStatus, OrderType, Side
from papertrade.orderbook import SimulatedOrderBook

_ACTIVE_STATUSES = frozenset(
    {
        OrderStatus.PENDING_LATENCY,
        OrderStatus.OPEN,
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.PENDING_CANCEL,
    }
)
_RESTING_STATUSES = frozenset(
    {
        OrderStatus.OPEN,
        OrderStatus.PARTIALLY_FILLED,
        OrderStatus.PENDING_CANCEL,
    }
)


def _finite_or_none(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return float(value)


def _price_key(price: float) -> float:
    return round(float(price), 6)


@dataclass
class ArenaResult:
    """Completed replay summary from an ArenaEngine run."""

    config: dict[str, Any]
    metrics: dict[str, Any]
    equity_curve: list[dict[str, Any]]
    orders: list[dict[str, Any]]
    fills: list[dict[str, Any]]


class ArenaEngine:
    """Simulates order/cancel latency, L2 depth walking, FIFO queue priority, fees, and PnL."""

    def __init__(self, config: ArenaConfig | None = None) -> None:
        self.config = config or ArenaConfig()
        self.latency_model = LatencyModel(
            base_latency_ms=self.config.base_latency_ms,
            jitter_ms=self.config.jitter_ms,
            tick_interval_ms=self.config.tick_interval_ms,
            seed=self.config.seed,
        )
        self.cash: float = float(self.config.initial_cash)
        self.position: float = 0.0
        self.total_fees: float = 0.0
        self.total_notional_traded: float = 0.0
        self.cancel_adverse_fill_qty: float = 0.0
        self.current_seq: int = -1
        self._submit_counter: int = 0
        self.current_book: SimulatedOrderBook | None = None

        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []
        self.equity_curve: list[dict[str, Any]] = []

    def _resting_own_qty_at(self, side: Side, limit_price: float, exclude_id: str | None = None) -> float:
        pk = _price_key(limit_price)
        return sum(
            o.remaining_qty
            for o in self.orders.values()
            if o.id != exclude_id
            and o.status in _RESTING_STATUSES
            and o.order_type == OrderType.LIMIT
            and o.side == side
            and o.limit_price is not None
            and _price_key(o.limit_price) == pk
        )

    def _advance_queue_after_cancel(self, cancelled: Order) -> None:
        """Advance later resting orders at the same price level when a cancel takes effect."""
        if cancelled.limit_price is None or cancelled.remaining_qty <= 0.0:
            return
        pk = _price_key(cancelled.limit_price)
        freed = cancelled.remaining_qty
        for o in self.orders.values():
            if (
                o.id != cancelled.id
                and o.status in _RESTING_STATUSES
                and o.order_type == OrderType.LIMIT
                and o.side == cancelled.side
                and o.limit_price is not None
                and _price_key(o.limit_price) == pk
                and o.submit_counter > cancelled.submit_counter
            ):
                o.ahead_qty = max(0.0, o.ahead_qty - freed)

    def submit_order(
        self,
        *,
        side: Side,
        quantity: float,
        order_type: OrderType = OrderType.MARKET,
        limit_price: float | None = None,
    ) -> Order:
        """Queue a new simulated order subject to deterministic latency jitter."""
        if self.current_book is None or self.current_book.mid is None:
            raise RuntimeError("Cannot submit order before at least one L2 snapshot is processed.")
        if quantity <= 0.0:
            raise ValueError("Order quantity must be > 0.")
        if order_type == OrderType.LIMIT and (limit_price is None or limit_price <= 0.0):
            raise ValueError("Limit orders require a positive limit_price.")

        tick_delay, lat_ms = self.latency_model.sample_tick_delay()
        self._submit_counter += 1
        order = Order(
            id=str(uuid.uuid4())[:8],
            symbol=self.current_book.symbol,
            side=side,
            order_type=order_type,
            quantity=float(quantity),
            limit_price=float(limit_price) if limit_price is not None else None,
            submitted_seq=self.current_seq,
            submit_counter=self._submit_counter,
            activate_seq=self.current_seq + tick_delay,
            latency_ms=round(lat_ms, 4),
            arrival_mid=float(self.current_book.mid),
            status=OrderStatus.PENDING_LATENCY,
        )
        self.orders[order.id] = order

        # Zero-latency orders activate immediately on the current snapshot.
        if tick_delay == 0:
            self._activate_order(order, self.current_book)
        return order

    def cancel_order(self, order_id: str) -> Order:
        """Request cancellation subject to latency transit (adverse selection exposure).

        While ``seq < cancel_activate_seq`` the order remains in ``PENDING_CANCEL`` and
        can still be filled by incoming flow before the cancel reaches the matching engine.
        """
        order = self.orders.get(order_id)
        if order is None:
            raise KeyError(f"Unknown order_id: {order_id}")
        if order.status not in {
            OrderStatus.PENDING_LATENCY,
            OrderStatus.OPEN,
            OrderStatus.PARTIALLY_FILLED,
        }:
            return order

        tick_delay, _ = self.latency_model.sample_tick_delay()
        order.cancel_requested_seq = self.current_seq
        order.cancel_activate_seq = self.current_seq + tick_delay
        if tick_delay == 0:
            if order.status in _RESTING_STATUSES:
                self._advance_queue_after_cancel(order)
            order.status = OrderStatus.CANCELLED
        else:
            order.status = OrderStatus.PENDING_CANCEL
        return order

    def _record_fill(
        self,
        order: Order,
        book: SimulatedOrderBook,
        price: float,
        qty: float,
        liquidity: str,
    ) -> None:
        if qty <= 0.0:
            return
        notional = price * qty
        fee_bps = (
            self.config.maker_fee_bps if liquidity == "MAKER" else self.config.taker_fee_bps
        )
        fee = notional * (fee_bps / 10_000.0)
        sign = 1.0 if order.side == Side.BUY else -1.0
        slippage_bps = sign * (price - order.arrival_mid) / order.arrival_mid * 10_000.0

        was_pending_cancel = order.status == OrderStatus.PENDING_CANCEL
        self.cash -= sign * notional + fee
        self.position += sign * qty
        self.total_fees += fee
        self.total_notional_traded += notional
        if was_pending_cancel:
            self.cancel_adverse_fill_qty += qty
        order.filled_qty += qty

        fill = Fill(
            order_id=order.id,
            symbol=order.symbol,
            side=order.side,
            seq=book.seq,
            timestamp=book.timestamp,
            price=round(price, 6),
            quantity=round(qty, 6),
            fee=round(fee, 6),
            liquidity=liquidity,  # type: ignore[arg-type]
            arrival_mid=round(order.arrival_mid, 6),
            slippage_bps=round(slippage_bps, 4),
        )
        self.fills.append(fill)

        if order.remaining_qty <= 1e-9:
            order.status = OrderStatus.FILLED
        elif not was_pending_cancel:
            order.status = OrderStatus.PARTIALLY_FILLED

    def _activate_order(self, order: Order, book: SimulatedOrderBook) -> None:
        """Activate a not-yet-arrived order (including one whose arrival beats its cancel)."""
        if order.arrived or order.status in {
            OrderStatus.CANCELLED,
            OrderStatus.FILLED,
            OrderStatus.REJECTED,
        }:
            return
        order.arrived = True

        if order.order_type == OrderType.MARKET:
            execs = book.walk_book(
                order.side,
                order.remaining_qty,
                allow_partial_fills=self.config.allow_partial_fills,
            )
            if not execs:
                order.status = OrderStatus.REJECTED
                return
            for px, qty in execs:
                self._record_fill(order, book, px, qty, "TAKER")
            return

        # LIMIT order arriving on the book: walk marketable depth first, then join queue.
        assert order.limit_price is not None
        marketable_execs = book.walk_book(
            order.side,
            order.remaining_qty,
            limit_price=order.limit_price,
            allow_partial_fills=self.config.allow_partial_fills,
        )
        for px, qty in marketable_execs:
            self._record_fill(order, book, px, qty, "TAKER")
        if order.status != OrderStatus.FILLED:
            displayed = book.displayed_size_at(order.side, order.limit_price)
            own_ahead = self._resting_own_qty_at(order.side, order.limit_price, exclude_id=order.id)
            order.ahead_qty = displayed * self.config.queue_join_fraction + own_ahead
            if order.filled_qty <= 0.0 and order.status != OrderStatus.PENDING_CANCEL:
                order.status = OrderStatus.OPEN

    def on_snapshot(self, snapshot: OrderBookSnapshot) -> dict[str, Any]:
        """Advance simulation clock by one L2 snapshot and mark portfolio to market."""
        book = SimulatedOrderBook(snapshot)
        self.current_book = book
        self.current_seq = snapshot.seq

        # 1. Finalize cancels whose transit latency has completed (before new matches).
        for order in sorted(self.orders.values(), key=lambda o: o.submit_counter):
            if (
                order.status == OrderStatus.PENDING_CANCEL
                and order.cancel_activate_seq is not None
                and snapshot.seq >= order.cancel_activate_seq
            ):
                if order.arrived and order.order_type == OrderType.LIMIT:
                    self._advance_queue_after_cancel(order)
                order.status = OrderStatus.CANCELLED

        # 2. Match existing resting LIMIT orders in strict FIFO price-time priority.
        level_groups: dict[tuple[Side, float], list[Order]] = defaultdict(list)
        for order in self.orders.values():
            if (
                order.arrived
                and order.status in _RESTING_STATUSES
                and order.order_type == OrderType.LIMIT
                and order.limit_price is not None
            ):
                level_groups[(order.side, _price_key(order.limit_price))].append(order)

        # Best-price levels match first: BUY descending, SELL ascending.
        sorted_levels = sorted(
            level_groups.items(),
            key=lambda kv: (kv[0][0].value, -kv[0][1] if kv[0][0] == Side.BUY else kv[0][1]),
        )
        for (side, lp), grp in sorted_levels:
            for matched_order, fill_qty in book.resolve_price_level_queue(side, lp, grp):
                self._record_fill(matched_order, book, matched_order.limit_price or lp, fill_qty, "MAKER")

        # 3. Activate newly arrived orders (including those in PENDING_CANCEL whose arrival beat cancel).
        for order in sorted(self.orders.values(), key=lambda o: o.submit_counter):
            if (
                not order.arrived
                and order.status in {OrderStatus.PENDING_LATENCY, OrderStatus.PENDING_CANCEL}
                and snapshot.seq >= order.activate_seq
            ):
                self._activate_order(order, book)

        mid = book.mid if book.mid is not None else 0.0
        equity = self.cash + self.position * mid
        point = {
            "seq": snapshot.seq,
            "timestamp": snapshot.timestamp.isoformat(),
            "mid": round(mid, 6),
            "spread_bps": _finite_or_none(book.spread_bps),
            "imbalance": round(book.imbalance, 4),
            "cash": round(self.cash, 4),
            "position": round(self.position, 6),
            "equity": round(equity, 4),
        }
        self.equity_curve.append(point)
        return point

    def compute_metrics(self) -> dict[str, Any]:
        """Compute deterministic execution & portfolio metrics with zero NaN/Inf."""
        equities = np.array([pt["equity"] for pt in self.equity_curve], dtype=np.float64)
        initial = float(self.config.initial_cash)
        final_eq = float(equities[-1]) if len(equities) > 0 else initial
        total_return = (final_eq / initial) - 1.0 if initial > 0.0 else 0.0

        max_dd = 0.0
        sharpe: float | None = None
        if len(equities) >= 2:
            peaks = np.maximum.accumulate(equities)
            dds = np.where(peaks > 0.0, (equities / peaks) - 1.0, 0.0)
            max_dd = float(np.min(dds))
            rets = np.diff(equities) / np.where(equities[:-1] > 0.0, equities[:-1], np.nan)
            rets = rets[np.isfinite(rets)]
            if len(rets) >= 2:
                std = float(np.std(rets, ddof=1))
                if std > 1e-12:
                    sharpe = float(np.mean(rets) / std * math.sqrt(self.config.annualization_factor))

        ordered_qty = sum(o.quantity for o in self.orders.values())
        filled_qty = sum(o.filled_qty for o in self.orders.values())
        fill_ratio = filled_qty / ordered_qty if ordered_qty > 0.0 else 0.0

        total_fill_notional = sum(f.price * f.quantity for f in self.fills)
        vwap_slippage_bps = (
            sum(f.slippage_bps * f.price * f.quantity for f in self.fills) / total_fill_notional
            if total_fill_notional > 0.0
            else 0.0
        )
        maker_fills = sum(1 for f in self.fills if f.liquidity == "MAKER")
        taker_fills = sum(1 for f in self.fills if f.liquidity == "TAKER")
        cancelled_orders = sum(1 for o in self.orders.values() if o.status == OrderStatus.CANCELLED)
        turnover = self.total_notional_traded / initial if initial > 0.0 else 0.0

        return {
            "initial_cash": round(initial, 4),
            "final_equity": round(final_eq, 4),
            "total_return": round(total_return, 6),
            "max_drawdown": round(max_dd, 6),
            "sharpe": round(sharpe, 4) if _finite_or_none(sharpe) is not None else None,
            "total_orders": len(self.orders),
            "cancelled_orders": cancelled_orders,
            "cancel_adverse_fill_qty": round(self.cancel_adverse_fill_qty, 6),
            "total_fills": len(self.fills),
            "maker_fills": maker_fills,
            "taker_fills": taker_fills,
            "fill_ratio": round(fill_ratio, 4),
            "total_fees": round(self.total_fees, 4),
            "turnover": round(turnover, 4),
            "vwap_slippage_bps": round(vwap_slippage_bps, 4),
            "ending_position": round(self.position, 6),
        }

    def run_signal_replay(
        self,
        feed: list[L2Tick],
        signals: list[float] | np.ndarray,
        *,
        target_quantity: float = 150.0,
        order_type: OrderType = OrderType.MARKET,
    ) -> ArenaResult:
        """Replay a precomputed causal signal series ([-1, 1] per tick) through the L2 book."""
        if len(signals) != len(feed):
            raise ValueError(f"Signal length ({len(signals)}) must match feed length ({len(feed)}).")

        for tick, sig in zip(feed, signals, strict=True):
            self.on_snapshot(tick.snapshot)
            has_active = any(o.status in _ACTIVE_STATUSES for o in self.orders.values())
            if has_active:
                continue
            target_pos = float(np.clip(float(sig), -1.0, 1.0)) * float(target_quantity)
            delta = target_pos - self.position
            if abs(delta) < 1e-6:
                continue
            side = Side.BUY if delta > 0.0 else Side.SELL
            px = (
                (tick.snapshot.bids[0].price if side == Side.BUY else tick.snapshot.asks[0].price)
                if order_type == OrderType.LIMIT and tick.snapshot.bids and tick.snapshot.asks
                else None
            )
            self.submit_order(
                side=side,
                quantity=abs(delta),
                order_type=order_type,
                limit_price=px,
            )

        return ArenaResult(
            config=self.config.model_dump(),
            metrics=self.compute_metrics(),
            equity_curve=self.equity_curve,
            orders=[o.model_dump(mode="json") for o in self.orders.values()],
            fills=[f.model_dump(mode="json") for f in self.fills],
        )

    def run_replay(
        self,
        feed: list[L2Tick],
        *,
        target_quantity: float = 150.0,
        order_type: OrderType = OrderType.MARKET,
        signal_fn: Callable[[list[L2Tick]], float] | None = None,
    ) -> ArenaResult:
        """Run a causal L2 replay using ``signal_fn(history_up_to_t)`` or default SMA(5/15)."""
        mids: list[float] = []
        history: list[L2Tick] = []
        for tick in feed:
            self.on_snapshot(tick.snapshot)
            mids.append(tick.mid_price)
            history.append(tick)

            has_active = any(o.status in _ACTIVE_STATUSES for o in self.orders.values())
            if has_active:
                continue

            if signal_fn is not None:
                sig = float(signal_fn(history))
                target_pos = float(np.clip(sig, -1.0, 1.0)) * float(target_quantity)
                delta = target_pos - self.position
                if abs(delta) < 1e-6:
                    continue
                side = Side.BUY if delta > 0.0 else Side.SELL
                px = (
                    (tick.snapshot.bids[0].price if side == Side.BUY else tick.snapshot.asks[0].price)
                    if order_type == OrderType.LIMIT and tick.snapshot.bids and tick.snapshot.asks
                    else None
                )
                self.submit_order(
                    side=side,
                    quantity=abs(delta),
                    order_type=order_type,
                    limit_price=px,
                )
                continue

            if len(mids) < 15:
                continue
            fast = float(np.mean(mids[-5:]))
            slow = float(np.mean(mids[-15:]))
            if fast > slow and self.position <= 0.0:
                px = tick.snapshot.bids[0].price if order_type == OrderType.LIMIT else None
                self.submit_order(
                    side=Side.BUY,
                    quantity=target_quantity - self.position,
                    order_type=order_type,
                    limit_price=px,
                )
            elif fast < slow and self.position > 0.0:
                px = tick.snapshot.asks[0].price if order_type == OrderType.LIMIT else None
                self.submit_order(
                    side=Side.SELL,
                    quantity=self.position,
                    order_type=order_type,
                    limit_price=px,
                )

        return ArenaResult(
            config=self.config.model_dump(),
            metrics=self.compute_metrics(),
            equity_curve=self.equity_curve,
            orders=[o.model_dump(mode="json") for o in self.orders.values()],
            fills=[f.model_dump(mode="json") for f in self.fills],
        )
