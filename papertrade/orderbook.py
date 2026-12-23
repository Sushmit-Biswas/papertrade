"""Simulated L1/L2 limit order book with depth walking and queue priority."""

from __future__ import annotations

from papertrade.models import L2Level, Order, OrderBookSnapshot, Side


class SimulatedOrderBook:
    """Maintains an L2 snapshot and executes taker depth walks and maker queue fills."""

    def __init__(self, snapshot: OrderBookSnapshot) -> None:
        self.symbol = snapshot.symbol
        self.timestamp = snapshot.timestamp
        self.seq = snapshot.seq
        # Sort best-first: bids descending, asks ascending; filter empty levels.
        self.bids: list[L2Level] = sorted(
            (L2Level(price=lvl.price, size=lvl.size) for lvl in snapshot.bids if lvl.size > 0.0),
            key=lambda x: x.price,
            reverse=True,
        )
        self.asks: list[L2Level] = sorted(
            (L2Level(price=lvl.price, size=lvl.size) for lvl in snapshot.asks if lvl.size > 0.0),
            key=lambda x: x.price,
        )
        self.traded_buy_volume = float(snapshot.traded_buy_volume)
        self.traded_sell_volume = float(snapshot.traded_sell_volume)
        # Mutable per-snapshot flow budgets so resting orders cannot double-consume tape prints.
        self.remaining_buy_flow = float(snapshot.traded_buy_volume)
        self.remaining_sell_flow = float(snapshot.traded_sell_volume)

    @property
    def best_bid(self) -> float | None:
        return self.bids[0].price if self.bids else None

    @property
    def best_ask(self) -> float | None:
        return self.asks[0].price if self.asks else None

    @property
    def mid(self) -> float | None:
        if self.best_bid is not None and self.best_ask is not None:
            return 0.5 * (self.best_bid + self.best_ask)
        return self.best_bid if self.best_bid is not None else self.best_ask

    @property
    def spread_bps(self) -> float | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        mid_px = 0.5 * (self.best_bid + self.best_ask)
        if mid_px <= 0.0:
            return None
        return (self.best_ask - self.best_bid) / mid_px * 10_000.0

    @property
    def imbalance(self) -> float:
        bid_qty = sum(lvl.size for lvl in self.bids[:5])
        ask_qty = sum(lvl.size for lvl in self.asks[:5])
        total = bid_qty + ask_qty
        if total <= 0.0:
            return 0.0
        return (bid_qty - ask_qty) / total

    def displayed_size_at(self, side: Side, price: float, tol: float = 1e-9) -> float:
        """Return total resting volume at a given price level (for queue join)."""
        levels = self.bids if side == Side.BUY else self.asks
        return sum(lvl.size for lvl in levels if abs(lvl.price - price) <= tol)

    def walk_book(
        self,
        side: Side,
        quantity: float,
        *,
        limit_price: float | None = None,
        allow_partial_fills: bool = True,
    ) -> list[tuple[float, float]]:
        """Walk opposing L2 book depth and return ``[(fill_price, fill_qty), ...]``.

        Mutates consumed liquidity in this snapshot so multiple orders in the same
        tick cannot double-consume the same displayed size.
        """
        if quantity <= 0.0:
            return []
        levels = self.asks if side == Side.BUY else self.bids
        remaining = float(quantity)
        executions: list[tuple[float, float]] = []

        for lvl in levels:
            if remaining <= 1e-12:
                break
            if limit_price is not None and (
                (side == Side.BUY and lvl.price > limit_price + 1e-9)
                or (side == Side.SELL and lvl.price < limit_price - 1e-9)
            ):
                break
            if lvl.size <= 0.0:
                continue
            take = min(remaining, lvl.size)
            executions.append((lvl.price, take))
            remaining -= take

        if not allow_partial_fills and remaining > 1e-9:
            return []

        # Deduct liquidity only once fill acceptance is confirmed.
        rem_to_consume = sum(q for _, q in executions)
        for lvl in levels:
            if rem_to_consume <= 1e-12:
                break
            if lvl.size <= 0.0:
                continue
            take = min(rem_to_consume, lvl.size)
            lvl.size = max(0.0, lvl.size - take)
            rem_to_consume -= take

        return executions

    def compute_resting_limit_fill(self, order: Order) -> float:
        """Advance queue priority for a resting maker limit order and return fill qty.

        - If the opposing best quote crosses through ``order.limit_price``,
          remaining quantity fills immediately as maker at ``limit_price``.
        - Otherwise, remaining aggressive tape volume drains ``order.ahead_qty`` first;
          any residual volume fills up to ``order.remaining_qty`` and is deducted from
          the snapshot flow budget so queued orders respect strict FIFO contention.
        """
        if order.limit_price is None or order.remaining_qty <= 0.0:
            return 0.0

        # Price-through cross fills the resting order immediately at its limit price.
        if order.side == Side.BUY:
            if self.best_ask is not None and self.best_ask <= order.limit_price + 1e-9:
                order.ahead_qty = 0.0
                return order.remaining_qty
            if self.best_bid is not None and self.best_bid < order.limit_price - 1e-9:
                order.ahead_qty = 0.0
                return order.remaining_qty
            if self.best_bid is not None and abs(self.best_bid - order.limit_price) <= 1e-9:
                flow = self.remaining_sell_flow
                is_buy = True
            else:
                return 0.0
        else:
            if self.best_bid is not None and self.best_bid >= order.limit_price - 1e-9:
                order.ahead_qty = 0.0
                return order.remaining_qty
            if self.best_ask is not None and self.best_ask > order.limit_price + 1e-9:
                order.ahead_qty = 0.0
                return order.remaining_qty
            if self.best_ask is not None and abs(self.best_ask - order.limit_price) <= 1e-9:
                flow = self.remaining_buy_flow
                is_buy = False
            else:
                return 0.0

        if flow <= 0.0:
            return 0.0

        if flow <= order.ahead_qty:
            order.ahead_qty -= flow
            if is_buy:
                self.remaining_sell_flow = 0.0
            else:
                self.remaining_buy_flow = 0.0
            return 0.0

        surplus = flow - order.ahead_qty
        consumed_from_flow = order.ahead_qty + min(order.remaining_qty, surplus)
        order.ahead_qty = 0.0
        fill_qty = min(order.remaining_qty, surplus)
        if is_buy:
            self.remaining_sell_flow = max(0.0, self.remaining_sell_flow - consumed_from_flow)
        else:
            self.remaining_buy_flow = max(0.0, self.remaining_buy_flow - consumed_from_flow)
        return fill_qty

    def resolve_price_level_queue(
        self,
        side: Side,
        limit_price: float,
        orders: list[Order],
    ) -> list[tuple[Order, float]]:
        """Resolve exact FIFO fills for all resting orders sharing ``(side, limit_price)``.

        Preserves the queue invariant across multiple own orders:
            ahead(o_j) = external_ahead + sum_{m < j} remaining(o_m)
        so shared external flow drains every order's ``ahead_qty`` once, and fills
        cascade strictly in ``submit_counter`` order without double-filling.
        """
        if not orders:
            return []
        ordered = sorted(orders, key=lambda o: o.submit_counter)

        # Price-through cross fills every resting order at this price level immediately.
        if side == Side.BUY:
            crossed = (
                (self.best_ask is not None and self.best_ask <= limit_price + 1e-9)
                or (self.best_bid is not None and self.best_bid < limit_price - 1e-9)
            )
            at_touch = self.best_bid is not None and abs(self.best_bid - limit_price) <= 1e-9
        else:
            crossed = (
                (self.best_bid is not None and self.best_bid >= limit_price - 1e-9)
                or (self.best_ask is not None and self.best_ask > limit_price + 1e-9)
            )
            at_touch = self.best_ask is not None and abs(self.best_ask - limit_price) <= 1e-9

        if crossed:
            fills: list[tuple[Order, float]] = []
            for o in ordered:
                o.ahead_qty = 0.0
                if o.remaining_qty > 0.0:
                    fills.append((o, o.remaining_qty))
            return fills

        if not at_touch:
            return []

        flow = self.remaining_sell_flow if side == Side.BUY else self.remaining_buy_flow
        if flow <= 0.0:
            return []

        # 1. Drain the shared external queue standing ahead of the earliest own order.
        external_ahead = max(0.0, ordered[0].ahead_qty)
        ext_drain = min(flow, external_ahead)
        if ext_drain > 0.0:
            for o in ordered:
                o.ahead_qty = max(0.0, o.ahead_qty - ext_drain)
            flow -= ext_drain

        # 2. Cascade remaining tape flow through own orders in strict FIFO order.
        fills = []
        for idx, o in enumerate(ordered):
            if flow <= 1e-12:
                break
            if o.remaining_qty <= 0.0:
                continue
            take = min(flow, o.remaining_qty)
            o.ahead_qty = 0.0
            fills.append((o, take))
            flow -= take
            # Later own orders advance forward by the quantity filled ahead of them.
            for later in ordered[idx + 1 :]:
                later.ahead_qty = max(0.0, later.ahead_qty - take)

        if side == Side.BUY:
            self.remaining_sell_flow = max(0.0, flow)
        else:
            self.remaining_buy_flow = max(0.0, flow)
        return fills
