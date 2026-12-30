"""A pretend trading account. It behaves like a broker, and no order ever leaves this computer.

Orders fill two seconds after they are placed, at the prices then on offer: buying pays the
sellers' prices and selling gets the buyers' prices, level by level. Charges are Zerodha's.
Like the real plan, it only buys options and sells what it holds.
"""

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from pathlib import Path

from collector.config import CollectorError
from collector.files import Saver
from engine.costs import BROKERAGE, GST, round_trip

from .fills import BUY, SELL, Contract, Fill

DELAY_MS = 2000  # from pressing the button to the order reaching the market
WAIT_MS = 20_000  # a market order that finds no price for this long is cancelled
TICK = 0.05
WAITING, FILLED, CANCELLED = "waiting", "filled", "cancelled"


@dataclass(frozen=True)
class Depth:
    """Prices on offer right now, best first, as (price, units)."""

    bids: list[tuple[float, int]]
    asks: list[tuple[float, int]]


@dataclass(frozen=True)
class Order:
    id: int
    action: str
    contract: Contract
    lots: int
    limit: float | None  # None is a market order
    placed_ms: int
    state: str = WAITING
    note: str = ""
    resting: bool = False  # it has reached the market and is waiting for its limit price
    auto: bool = False  # placed by auto mode or the after-buy guide
    by: str = ""  # which of the two


@dataclass(frozen=True)
class Holding:
    contract: Contract
    lots: int
    price: float  # average paid


def charges(action: str, price: float, units: int) -> float:
    """One order's share of the round trip."""
    both = round_trip(price, 0, units) if action == BUY else round_trip(0, price, units)
    return float(both - BROKERAGE * (1 + GST))


def walk(levels: list[tuple[float, int]], units: int) -> float:
    """Average price for `units`. If the levels run out, the rest get the worst one."""
    left, total = units, 0.0
    for price, size in levels:
        take = min(left, size)
        total += take * price
        left -= take
    return (total + left * levels[-1][0]) / units


class Account:
    """One day of the account, kept in one file. A new day starts with the last day's money."""

    def __init__(
        self,
        folder: Path,
        day: date,
        start: float,
        depth: Callable[[Contract], Depth | None],
    ):
        self._folder, self._depth = folder, depth
        self._file = folder / f"{day}.json"
        self.opening = self.cash = float(start)
        self.orders: list[Order] = []
        self.fills: list[Fill] = []
        self.holding: Holding | None = None
        self.earlier: tuple[str, list[Fill]] | None = None  # the last day traded, and its fills
        self._last_bid: float | None = None
        self._last_seen_ms = 0  # when that bid was seen
        self._saved_ms = 0
        self._saver = Saver()
        self.note = ""
        if self._file.exists():
            self._load(self._file)
        else:
            self._carry_over(day)

    # Orders

    def place(
        self,
        action: str,
        contract: Contract,
        lots: int,
        limit: float | None,
        now: datetime,
        by: str = "",
    ) -> Order:
        if action not in (BUY, SELL):
            raise CollectorError("An order must be a buy or a sell.")
        if type(lots) is not int or lots < 1:
            raise CollectorError("Lots must be a whole number, 1 or more.")
        if limit is not None:
            if type(limit) not in (int, float) or not 0 < limit < 1e7:
                raise CollectorError("Enter a limit price above zero.")
            limit = round(round(limit / TICK) * TICK, 2)
        if self.waiting:
            raise CollectorError("An order is still waiting. Cancel it first.")
        depth, held = self._depth(contract), self.holding
        if action == SELL:
            if not held or held.contract != contract or lots > held.lots:
                raise CollectorError("You can only sell what you hold.")
        else:
            if held and held.contract != contract:
                raise CollectorError("Sell the option you hold before buying another.")
            if depth is None or not depth.asks:
                raise CollectorError("There is no live price for this option right now.")
            units = lots * contract.lot_size
            price = limit or walk(depth.asks, units)
            cost = price * units + charges(BUY, price, units)
            if cost > self.cash:
                raise CollectorError(
                    f"This needs ₹{cost:,.0f} and the account has ₹{self.cash:,.0f}."
                )
        now_ms = int(now.timestamp() * 1000)
        order = Order(
            len(self.orders) + 1, action, contract, lots, limit, now_ms, auto=bool(by), by=by
        )
        self.orders.append(order)
        self._save(now_ms)
        return order

    @property
    def waiting(self) -> Order | None:
        return self.orders[-1] if self.orders and self.orders[-1].state == WAITING else None

    def cancel(self, now: datetime, note: str = "Cancelled by you") -> None:
        if not self.waiting:
            raise CollectorError("That order has already been filled or cancelled.")
        self._finish(CANCELLED, note, now)

    def reset(self, value: float, now: datetime) -> None:
        if type(value) not in (int, float) or not 0 < value < 1e12:
            raise CollectorError("Enter an amount above zero.")
        if self.holding or self.waiting:
            raise CollectorError("Sell what you hold and cancel waiting orders first.")
        self.opening = self.cash = float(value)
        self._save(int(now.timestamp() * 1000))

    def _finish(self, state: str, note: str, now: datetime) -> None:
        self.orders[-1] = replace(self.orders[-1], state=state, note=note)
        self._save(int(now.timestamp() * 1000))

    # The market

    def update(self, now: datetime, fresh: Callable[[Contract], bool]) -> None:
        """Call this about twice a second. `fresh` says whether live prices are arriving."""
        self._saver.retry()
        now_ms = int(now.timestamp() * 1000)
        if order := self.waiting:
            self._try(order, now, now_ms, fresh(order.contract))
        if self.holding:
            depth = self._depth(self.holding.contract)
            if depth and depth.bids:
                self._last_bid, self._last_seen_ms = depth.bids[0][0], now_ms
            if now_ms - self._saved_ms > 60_000:
                self._save(now_ms)

    def _try(self, order: Order, now: datetime, now_ms: int, fresh: bool) -> None:
        age = now_ms - order.placed_ms
        if age < DELAY_MS:
            return
        depth = self._depth(order.contract) if fresh else None
        levels = (depth.asks if order.action == BUY else depth.bids) if depth else []
        units = order.lots * order.contract.lot_size
        if not levels:
            if order.limit is None and age > WAIT_MS:
                self._finish(CANCELLED, "No live price arrived", now)
            return
        price = walk(levels, units)
        if order.limit is not None:
            good = price <= order.limit if order.action == BUY else price >= order.limit
            if not good:
                if not order.resting:
                    self.orders[-1] = replace(order, resting=True)
                return
            if order.resting:
                price = order.limit  # others were first in the queue, so no better than asked
        self._fill(order, price, now_ms, levels, "")

    def _fill(self, order: Order, price: float, now_ms: int, levels: list, note: str) -> None:
        units, held = order.lots * order.contract.lot_size, self.holding
        fee = charges(order.action, price, units)
        if order.action == BUY:
            if price * units + fee > self.cash:
                cancelled = replace(order, state=CANCELLED, note="The price rose above your cash")
                self.orders[-1] = cancelled
                self._save(now_ms)
                return
            self.cash -= price * units + fee
            before = held.lots if held else 0
            paid = (held.price * before if held else 0) + price * order.lots
            lots = before + order.lots
            self.holding = Holding(order.contract, lots, paid / lots)
        else:
            self.cash += price * units - fee
            left = held.lots - order.lots
            self.holding = replace(held, lots=left) if left else None
        self.orders[-1] = replace(order, state=FILLED, note=note)
        best = levels[0][0] if levels else None
        fill = Fill(
            f"paper-{len(self.fills) + 1}", now_ms, order.action, order.contract, order.lots,
            price, fee, order.placed_ms, best, order.auto,
        )  # fmt: skip
        self.fills.append(fill)
        self._save(now_ms)

    def close_out(self, now: datetime, note: str) -> None:
        """What the broker does to intraday trades shortly before the market closes."""
        if self.waiting:
            self._finish(CANCELLED, note, now)
        if held := self.holding:
            depth = self._depth(held.contract)
            levels = depth.bids if depth else []
            units = held.lots * held.contract.lot_size
            price = walk(levels, units) if levels else self._last_bid or held.price
            now_ms = int(now.timestamp() * 1000)
            order = Order(len(self.orders) + 1, SELL, held.contract, held.lots, None, now_ms)
            self.orders.append(order)
            self._fill(order, price, now_ms, levels, note)

    # Kept on disk

    def _save(self, now_ms: int) -> None:
        self._write(self._file)
        self._saved_ms = now_ms

    def _write(self, file: Path) -> None:
        values = {
            "opening": self.opening,
            "cash": self.cash,
            "holding": asdict(self.holding) if self.holding else None,
            "last_bid": self._last_bid,
            "last_seen_ms": self._last_seen_ms,
            "orders": [asdict(order) for order in self.orders],
            "fills": [asdict(fill) for fill in self.fills],
        }
        self._saver.save(file, values)

    def _load(self, file: Path) -> None:
        saved = json.loads(file.read_text(encoding="utf-8"))

        def contract(row: dict) -> dict:
            return row | {"contract": Contract(**row["contract"])}

        self.opening, self.cash = saved["opening"], saved["cash"]
        self.holding = Holding(**contract(saved["holding"])) if saved["holding"] else None
        self._last_bid = saved["last_bid"]
        self._last_seen_ms = saved.get("last_seen_ms", 0)
        self.orders = [Order(**contract(row)) for row in saved["orders"]]
        self.fills = [Fill(**contract(row)) for row in saved["fills"]]

    def _carry_over(self, day: date) -> None:
        names = sorted(p.stem for p in self._folder.glob("????-??-??.json"))
        before = [name for name in names if name < str(day)]
        if not before:
            return
        file = self._folder / f"{before[-1]}.json"
        self._load(file)
        if held := self.holding:
            # The app was closed while holding, so nobody saw the end of that day. The sale
            # belongs to that day, and is written there so that it happens only once.
            units, price = held.lots * held.contract.lot_size, self._last_bid or held.price
            fee = charges(SELL, price, units)
            sold_ms = max(self._last_seen_ms, self.fills[-1].time_ms)
            note = "Sold at the last price seen, because the app was closed"
            if self.waiting:
                self.orders[-1] = replace(self.waiting, state=CANCELLED, note=note)
            number = len(self.orders) + 1
            self.orders.append(
                Order(number, SELL, held.contract, held.lots, None, sold_ms, FILLED, note)
            )
            self.fills.append(
                Fill(
                    f"paper-{len(self.fills) + 1}",
                    sold_ms,
                    SELL,
                    held.contract,
                    held.lots,
                    price,
                    fee,
                    sold_ms,
                )  # fmt: skip
            )
            self.cash += price * units - fee
            self.holding = None
            self._write(file)
            self.note = (
                f"You still held an option when the app closed on {before[-1]}. "
                f"It was sold at the last price seen, ₹{price:,.2f}."
            )
        self.earlier = (before[-1], self.fills)
        self.opening, self._last_bid, self._last_seen_ms = self.cash, None, 0
        self.orders, self.fills = [], []
