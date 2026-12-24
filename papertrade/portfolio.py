"""Multi-asset shared-cash / shared-margin L1/L2 forward-testing Arena engine."""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any

import numpy as np
from pydantic import BaseModel, Field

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


def _price_key(price: float) -> float:
    return round(float(price), 6)


def _finite_or_none(value: float | None) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return float(value)


class PortfolioConfig(BaseModel):
    """Deterministic configuration for a multi-asset shared-margin Arena session."""

    symbols: list[str] = Field(min_length=1)
    initial_cash: float = Field(default=250_000.0, gt=0.0)
    max_gross_leverage: float = Field(default=1.0, gt=0.0)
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


@dataclass
class PortfolioResult:
    """Completed multi-asset replay summary with per-symbol PnL attribution."""

    config: dict[str, Any]
    metrics: dict[str, Any]
    attribution: dict[str, dict[str, Any]]
    equity_curve: list[dict[str, Any]]
    orders: list[dict[str, Any]]
    fills: list[dict[str, Any]]


class MultiAssetArenaEngine:
    """Simulates a shared-cash, leverage-constrained portfolio across N L2 order books."""

    def __init__(self, config: PortfolioConfig) -> None:
        self.config = config
        self.symbols = list(dict.fromkeys(s.strip().upper() for s in config.symbols))
        self.latency_model = LatencyModel(
            base_latency_ms=config.base_latency_ms,
            jitter_ms=config.jitter_ms,
            tick_interval_ms=config.tick_interval_ms,
            seed=config.seed,
        )
        self.cash: float = float(config.initial_cash)
        self.positions: dict[str, float] = {s: 0.0 for s in self.symbols}
        self.symbol_cash_flow: dict[str, float] = {s: 0.0 for s in self.symbols}
        self.symbol_fees: dict[str, float] = {s: 0.0 for s in self.symbols}
        self.symbol_notional: dict[str, float] = {s: 0.0 for s in self.symbols}
        self.symbol_fills: dict[str, int] = {s: 0 for s in self.symbols}

        self.books: dict[str, SimulatedOrderBook] = {}
        self.last_mids: dict[str, float] = {}
        self.current_seq: dict[str, int] = {s: -1 for s in self.symbols}
        self._submit_counter: int = 0
        self.cancel_adverse_fill_qty: float = 0.0

        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []
        self.equity_curve: list[dict[str, Any]] = []

    def _portfolio_equity(self) -> float:
        mtm = sum(self.positions[s] * self.last_mids.get(s, 0.0) for s in self.symbols)
        return self.cash + mtm

    def _gross_exposure(self, *, include_pending_orders: bool = False) -> float:
        exp = sum(abs(self.positions[s]) * self.last_mids.get(s, 0.0) for s in self.symbols)
        if include_pending_orders:
            for o in self.orders.values():
                if o.status in {OrderStatus.PENDING_LATENCY, OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED}:
                    mid = self.last_mids.get(o.symbol, o.arrival_mid)
                    exp += o.remaining_qty * mid
        return exp

    def _resting_own_qty_at(self, symbol: str, side: Side, limit_price: float, exclude_id: str | None = None) -> float:
        pk = _price_key(limit_price)
        return sum(
            o.remaining_qty
            for o in self.orders.values()
            if o.id != exclude_id
            and o.symbol == symbol
            and o.status in _RESTING_STATUSES
            and o.order_type == OrderType.LIMIT
            and o.side == side
            and o.limit_price is not None
            and _price_key(o.limit_price) == pk
        )

    def _advance_queue_after_cancel(self, cancelled: Order) -> None:
        if cancelled.limit_price is None or cancelled.remaining_qty <= 0.0:
            return
        pk = _price_key(cancelled.limit_price)
        freed = cancelled.remaining_qty
        for o in self.orders.values():
            if (
                o.id != cancelled.id
                and o.symbol == cancelled.symbol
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
        symbol: str,
        side: Side,
        quantity: float,
        order_type: OrderType = OrderType.MARKET,
        limit_price: float | None = None,
    ) -> Order:
        """Submit an order subject to shared-margin gross leverage check and latency jitter."""
        sym = symbol.strip().upper()
        book = self.books.get(sym)
        if book is None or book.mid is None:
            raise RuntimeError(f"No L2 snapshot available yet for symbol '{sym}'.")
        if quantity <= 0.0:
            raise ValueError("Order quantity must be > 0.")
        if order_type == OrderType.LIMIT and (limit_price is None or limit_price <= 0.0):
            raise ValueError("Limit orders require a positive limit_price.")

        self._submit_counter += 1
        tick_delay, lat_ms = self.latency_model.sample_tick_delay()
        seq_now = self.current_seq[sym]
        mid = float(book.mid)
        order = Order(
            id=str(uuid.uuid4())[:8],
            symbol=sym,
            side=side,
            order_type=order_type,
            quantity=float(quantity),
            limit_price=float(limit_price) if limit_price is not None else None,
            submitted_seq=seq_now,
            submit_counter=self._submit_counter,
            activate_seq=seq_now + tick_delay,
            latency_ms=round(lat_ms, 4),
            arrival_mid=mid,
            status=OrderStatus.PENDING_LATENCY,
        )
        self.orders[order.id] = order

        # Pre-trade shared-margin gross leverage guard (only blocks risk-increasing trades).
        sign = 1.0 if side == Side.BUY else -1.0
        cur_pos = self.positions.get(sym, 0.0)
        new_sym_pos = cur_pos + sign * quantity
        is_risk_reducing = abs(new_sym_pos) <= abs(cur_pos) + 1e-9
        if not is_risk_reducing:
            equity = self._portfolio_equity()
            projected_sym_delta = (abs(new_sym_pos) - abs(cur_pos)) * mid
            projected_gross = self._gross_exposure(include_pending_orders=True) + projected_sym_delta - quantity * mid
            if equity <= 0.0 or projected_gross > self.config.max_gross_leverage * equity + 1e-6:
                order.status = OrderStatus.REJECTED
                return order

        if tick_delay == 0:
            self._activate_order(order, book)
        return order

    def cancel_order(self, order_id: str) -> Order:
        order = self.orders.get(order_id)
        if order is None:
            raise KeyError(f"Unknown order_id: {order_id}")
        if order.status not in {OrderStatus.PENDING_LATENCY, OrderStatus.OPEN, OrderStatus.PARTIALLY_FILLED}:
            return order

        tick_delay, _ = self.latency_model.sample_tick_delay()
        seq_now = self.current_seq[order.symbol]
        order.cancel_requested_seq = seq_now
        order.cancel_activate_seq = seq_now + tick_delay
        if tick_delay == 0:
            if order.arrived and order.order_type == OrderType.LIMIT:
                self._advance_queue_after_cancel(order)
            order.status = OrderStatus.CANCELLED
        else:
            order.status = OrderStatus.PENDING_CANCEL
        return order

    def _record_fill(self, order: Order, book: SimulatedOrderBook, price: float, qty: float, liquidity: str) -> None:
        if qty <= 0.0:
            return
        sym = order.symbol
        notional = price * qty
        fee_bps = self.config.maker_fee_bps if liquidity == "MAKER" else self.config.taker_fee_bps
        fee = notional * (fee_bps / 10_000.0)
        sign = 1.0 if order.side == Side.BUY else -1.0
        slippage_bps = sign * (price - order.arrival_mid) / order.arrival_mid * 10_000.0

        was_pending_cancel = order.status == OrderStatus.PENDING_CANCEL
        self.cash -= sign * notional + fee
        self.positions[sym] += sign * qty
        self.symbol_cash_flow[sym] -= sign * notional
        self.symbol_fees[sym] += fee
        self.symbol_notional[sym] += notional
        self.symbol_fills[sym] += 1
        if was_pending_cancel:
            self.cancel_adverse_fill_qty += qty
        order.filled_qty += qty

        self.fills.append(
            Fill(
                order_id=order.id,
                symbol=sym,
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
        )
        if order.remaining_qty <= 1e-9:
            order.status = OrderStatus.FILLED
        elif not was_pending_cancel:
            order.status = OrderStatus.PARTIALLY_FILLED

    def _activate_order(self, order: Order, book: SimulatedOrderBook) -> None:
        if order.arrived or order.status in {OrderStatus.CANCELLED, OrderStatus.FILLED, OrderStatus.REJECTED}:
            return
        order.arrived = True

        if order.order_type == OrderType.MARKET:
            execs = book.walk_book(order.side, order.remaining_qty, allow_partial_fills=self.config.allow_partial_fills)
            if not execs:
                order.status = OrderStatus.REJECTED
                return
            for px, qty in execs:
                self._record_fill(order, book, px, qty, "TAKER")
            return

        assert order.limit_price is not None
        marketable = book.walk_book(
            order.side,
            order.remaining_qty,
            limit_price=order.limit_price,
            allow_partial_fills=self.config.allow_partial_fills,
        )
        for px, qty in marketable:
            self._record_fill(order, book, px, qty, "TAKER")
        if order.status != OrderStatus.FILLED:
            displayed = book.displayed_size_at(order.side, order.limit_price)
            own_ahead = self._resting_own_qty_at(order.symbol, order.side, order.limit_price, exclude_id=order.id)
            order.ahead_qty = displayed * self.config.queue_join_fraction + own_ahead
            if order.filled_qty <= 0.0 and order.status != OrderStatus.PENDING_CANCEL:
                order.status = OrderStatus.OPEN

    def on_snapshot(self, snapshot: OrderBookSnapshot) -> dict[str, Any]:
        """Process one symbol's L2 update and mark the full multi-asset portfolio to market."""
        sym = snapshot.symbol.strip().upper()
        if sym not in self.positions:
            self.symbols.append(sym)
            self.positions[sym] = 0.0
            self.symbol_cash_flow[sym] = 0.0
            self.symbol_fees[sym] = 0.0
            self.symbol_notional[sym] = 0.0
            self.symbol_fills[sym] = 0
            self.current_seq[sym] = -1

        book = SimulatedOrderBook(snapshot)
        self.books[sym] = book
        self.current_seq[sym] = snapshot.seq
        if book.mid is not None:
            self.last_mids[sym] = float(book.mid)

        # 1. Finalize cancels for this symbol whose transit completed.
        for o in sorted(self.orders.values(), key=lambda x: x.submit_counter):
            if (
                o.symbol == sym
                and o.status == OrderStatus.PENDING_CANCEL
                and o.cancel_activate_seq is not None
                and snapshot.seq >= o.cancel_activate_seq
            ):
                if o.arrived and o.order_type == OrderType.LIMIT:
                    self._advance_queue_after_cancel(o)
                o.status = OrderStatus.CANCELLED

        # 2. Match resting limit orders for this symbol in FIFO price-time order.
        level_groups: dict[tuple[Side, float], list[Order]] = defaultdict(list)
        for o in self.orders.values():
            if (
                o.symbol == sym
                and o.arrived
                and o.status in _RESTING_STATUSES
                and o.order_type == OrderType.LIMIT
                and o.limit_price is not None
            ):
                level_groups[(o.side, _price_key(o.limit_price))].append(o)

        sorted_levels = sorted(
            level_groups.items(),
            key=lambda kv: (kv[0][0].value, -kv[0][1] if kv[0][0] == Side.BUY else kv[0][1]),
        )
        for (side, lp), grp in sorted_levels:
            for matched, qty in book.resolve_price_level_queue(side, lp, grp):
                self._record_fill(matched, book, matched.limit_price or lp, qty, "MAKER")

        # 3. Activate newly arrived orders for this symbol.
        for o in sorted(self.orders.values(), key=lambda x: x.submit_counter):
            if (
                o.symbol == sym
                and not o.arrived
                and o.status in {OrderStatus.PENDING_LATENCY, OrderStatus.PENDING_CANCEL}
                and snapshot.seq >= o.activate_seq
            ):
                self._activate_order(o, book)

        equity = self._portfolio_equity()
        gross = self._gross_exposure(include_pending_orders=False)
        net = sum(self.positions[s] * self.last_mids.get(s, 0.0) for s in self.symbols)
        leverage = gross / equity if equity > 0.0 else 0.0

        point = {
            "timestamp": snapshot.timestamp.isoformat(),
            "symbol": sym,
            "seq": snapshot.seq,
            "cash": round(self.cash, 4),
            "gross_exposure": round(gross, 4),
            "net_exposure": round(net, 4),
            "leverage": round(leverage, 4),
            "equity": round(equity, 4),
        }
        self.equity_curve.append(point)
        return point

    def compute_attribution(self) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for s in self.symbols:
            pos = self.positions[s]
            mid = self.last_mids.get(s, 0.0)
            gross_pnl = self.symbol_cash_flow[s] + pos * mid
            fees = self.symbol_fees[s]
            out[s] = {
                "ending_position": round(pos, 6),
                "last_mid": round(mid, 6),
                "gross_pnl": round(gross_pnl, 4),
                "fees": round(fees, 4),
                "net_pnl": round(gross_pnl - fees, 4),
                "notional_traded": round(self.symbol_notional[s], 4),
                "fills": self.symbol_fills[s],
            }
        return out

    def compute_metrics(self) -> dict[str, Any]:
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

        ordered_qty = sum(o.quantity for o in self.orders.values() if o.status != OrderStatus.REJECTED)
        filled_qty = sum(o.filled_qty for o in self.orders.values())
        fill_ratio = filled_qty / ordered_qty if ordered_qty > 0.0 else 0.0
        total_fees = sum(self.symbol_fees.values())
        total_notional = sum(self.symbol_notional.values())
        fill_notional = sum(f.price * f.quantity for f in self.fills)
        vwap_slippage_bps = (
            sum(f.slippage_bps * f.price * f.quantity for f in self.fills) / fill_notional
            if fill_notional > 0.0
            else 0.0
        )

        return {
            "initial_cash": round(initial, 4),
            "final_equity": round(final_eq, 4),
            "total_return": round(total_return, 6),
            "max_drawdown": round(max_dd, 6),
            "sharpe": round(sharpe, 4) if _finite_or_none(sharpe) is not None else None,
            "max_gross_leverage": self.config.max_gross_leverage,
            "total_orders": len(self.orders),
            "rejected_orders": sum(1 for o in self.orders.values() if o.status == OrderStatus.REJECTED),
            "cancelled_orders": sum(1 for o in self.orders.values() if o.status == OrderStatus.CANCELLED),
            "cancel_adverse_fill_qty": round(self.cancel_adverse_fill_qty, 6),
            "total_fills": len(self.fills),
            "maker_fills": sum(1 for f in self.fills if f.liquidity == "MAKER"),
            "taker_fills": sum(1 for f in self.fills if f.liquidity == "TAKER"),
            "fill_ratio": round(fill_ratio, 4),
            "total_fees": round(total_fees, 4),
            "turnover": round(total_notional / initial if initial > 0.0 else 0.0, 4),
            "vwap_slippage_bps": round(vwap_slippage_bps, 4),
        }

    def run_multi_symbol_replay(
        self,
        feeds: dict[str, list[L2Tick]],
        *,
        target_notional_per_symbol: float | None = None,
        order_type: OrderType = OrderType.MARKET,
    ) -> PortfolioResult:
        """Synchronized multi-symbol L2 replay allocating equal target notional per symbol."""
        events: list[L2Tick] = []
        for sym, stream in feeds.items():
            sym_u = sym.strip().upper()
            for tick in stream:
                events.append(tick)
                if tick.snapshot.symbol != sym_u:
                    tick.snapshot.symbol = sym_u
        events.sort(key=lambda t: (t.snapshot.timestamp, t.snapshot.symbol, t.snapshot.seq))

        per_sym_notional = (
            float(target_notional_per_symbol)
            if target_notional_per_symbol is not None
            else (self.config.initial_cash * min(self.config.max_gross_leverage, 1.0) * 0.8)
            / max(1, len(feeds))
        )
        mid_hist: dict[str, list[float]] = defaultdict(list)

        for tick in events:
            sym = tick.snapshot.symbol.strip().upper()
            self.on_snapshot(tick.snapshot)
            mid_hist[sym].append(tick.mid_price)
            if len(mid_hist[sym]) < 15:
                continue
            has_active = any(o.symbol == sym and o.status in _ACTIVE_STATUSES for o in self.orders.values())
            if has_active:
                continue
            fast = float(np.mean(mid_hist[sym][-5:]))
            slow = float(np.mean(mid_hist[sym][-15:]))
            cur_pos = self.positions.get(sym, 0.0)
            target_qty = per_sym_notional / max(tick.mid_price, 1e-6)
            if fast > slow and cur_pos <= 0.0:
                px = tick.snapshot.bids[0].price if order_type == OrderType.LIMIT and tick.snapshot.bids else None
                self.submit_order(
                    symbol=sym,
                    side=Side.BUY,
                    quantity=target_qty - cur_pos,
                    order_type=order_type,
                    limit_price=px,
                )
            elif fast < slow and cur_pos > 0.0:
                px = tick.snapshot.asks[0].price if order_type == OrderType.LIMIT and tick.snapshot.asks else None
                self.submit_order(
                    symbol=sym,
                    side=Side.SELL,
                    quantity=cur_pos,
                    order_type=order_type,
                    limit_price=px,
                )

        return PortfolioResult(
            config=self.config.model_dump(),
            metrics=self.compute_metrics(),
            attribution=self.compute_attribution(),
            equity_curve=self.equity_curve,
            orders=[o.model_dump(mode="json") for o in self.orders.values()],
            fills=[f.model_dump(mode="json") for f in self.fills],
        )
