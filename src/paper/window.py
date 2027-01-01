"""What the paper trading window shows, and what its buttons do."""

from datetime import datetime

import numpy as np

from collector.config import CollectorError
from collector.market import from_ms
from display.board import Board
from display.greeks import chain
from engine.pricing import CALL, PUT

from .account import BUY, SELL, Account, Depth, charges, walk
from .fills import Contract

SIDES = {"call": CALL, "put": PUT}
ROWS = 7  # strikes shown on each side of the index
LAST_MINUTES = 3  # buying stops and SELL shows this long before the options stop trading
SOLD_MINUTES = 1  # anything still held is sold this long before
AUTOMATIC = "Sold automatically before the close"


class Window:
    def __init__(self, boards: list[Board], account: Account, mock: bool, replay: bool = False):
        """One account trades every index. The first board is on screen at the start."""
        self._boards = {board.index.id: board for board in boards}
        self._chosen = boards[0].index.id
        self.account = account
        self._real = not (mock or replay)
        self._source = "Replay" if replay else "Simulated prices" if mock else "Live Upstox prices"

    @property
    def _board(self) -> Board:
        """What is on screen. While an option is held or ordered it is always that index."""
        busy = self.account.holding or self.account.waiting
        return self._boards[busy.contract.index if busy else self._chosen]

    def update(self, now: datetime) -> None:
        if self._board.left(now) <= SOLD_MINUTES:
            if self.account.holding or self.account.waiting:
                self.account.close_out(now, AUTOMATIC)
        else:
            self.account.update(now, lambda contract: self._boards[contract.index].fresh(now))

    def act(self, action: dict, now: datetime) -> None:
        kind = action.get("type")
        if kind == "cancel":
            self.account.cancel(now)
        elif kind == "sell_held":
            self.sell_held(now)
        elif kind == "reset":
            self.account.reset(action.get("value"), now)
        elif kind == "index":
            name = action.get("value")
            if name not in self._boards:
                raise CollectorError("That index is not available.")
            if name != self._board.index.id and (self.account.holding or self.account.waiting):
                raise CollectorError(
                    "Sell what you hold and cancel waiting orders before changing the index."
                )
            self._chosen = name
        elif kind in (BUY, SELL):
            option = (action.get("side"), action.get("strike"), action.get("lots"))
            self.trade(kind, self._board.index.id, *option, action.get("limit"), now)
        else:
            raise CollectorError("That button no longer applies.")

    def trade(
        self,
        kind: str,
        index: str,
        side: str,
        strike: float,
        lots: int,
        limit: float | None,
        now: datetime,
        auto: bool = False,
        by: str = "auto mode",
    ) -> None:
        board = self._boards[index]
        if side not in SIDES or strike not in board.strikes:
            raise CollectorError("That option is not in today’s list.")
        if not board.fresh(now):
            raise CollectorError("Prices are not arriving, so the order was not placed.")
        if kind == BUY and board.left(now) <= LAST_MINUTES:
            raise CollectorError("The market is about to close, so nothing new can be bought.")
        contract = Contract(index, side, float(strike), str(board.expiry), board.lot_size)
        self.account.place(kind, contract, lots, limit, now, by if auto else "")
        self._chosen = index  # stay there after it is sold

    def sell_held(self, now: datetime, auto: bool = False, by: str = "auto mode") -> None:
        """Sell all of what is held at the market price, in place of any limit order waiting."""
        held, order = self.account.holding, self.account.waiting
        if not held:
            raise CollectorError("There is nothing left to sell in the paper account.")
        if self.selling:
            return  # already on its way
        option = held.contract
        if not self._boards[option.index].fresh(now):
            raise CollectorError("Prices are not arriving, so the order was not placed.")
        if order:
            self.account.cancel(now, f"Cancelled by {by if auto else 'you'}, to sell now")
        what = (option.index, option.side, option.strike, held.lots)
        self.trade(SELL, *what, None, now, auto, by)

    @property
    def selling(self) -> bool:
        """A sale at the market price has been placed and is about to fill."""
        order = self.account.waiting
        return bool(order and order.action == SELL and order.limit is None)

    def snapshot(self, now: datetime) -> dict:
        board, account = self._board, self.account
        value, held = account.cash, None
        if holding := account.holding:
            contract, units = holding.contract, holding.lots * holding.contract.lot_size
            depth = depth_on([board], contract)
            bid = walk(depth.bids, units) if depth and depth.bids else holding.price
            value += bid * units - charges(SELL, bid, units)
            paid = holding.price * units + charges(BUY, holding.price, units)
            result = bid * units - charges(SELL, bid, units) - paid
            held = {
                "side": contract.side,
                "strike": contract.strike,
                "lots": holding.lots,
                "paid": holding.price,
                "bid": bid,
                "rupees": result,
                "percent": result / (holding.price * units) * 100,
            }
        notice = ""
        if not board.fresh(now) and board.session.start <= now < board.session.end:
            notice = "Prices are not arriving. Orders wait until they return."
        return {
            "source": self._source,
            "real": self._real,
            "notice": notice,
            "note": account.note,
            "time": f"{now:%I:%M:%S %p}".lstrip("0").lower(),
            "id": board.index.id,
            "name": board.index.name,
            "indexes": [{"id": k, "name": b.index.name} for k, b in self._boards.items()],
            "expiry": f"{board.expiry:%d %b %Y}".lstrip("0"),
            "index": board.spot,
            "lot_size": board.lot_size,
            "account": {
                "opening": account.opening,
                "cash": account.cash,
                "value": value,
                "result": value - account.opening,
            },
            "holding": held,
            "waiting": bool(account.waiting),
            "chain": self._chain(),
            "interest": self._interest(),
            "volatility": self._volatility(now),
            "orders": [
                {
                    "time": f"{from_ms(o.placed_ms):%I:%M:%S}".lstrip("0"),
                    "action": o.action,
                    "index": self._boards[o.contract.index].index.name,
                    "side": o.contract.side,
                    "strike": o.contract.strike,
                    "lots": o.lots,
                    "limit": o.limit,
                    "state": o.state,
                    "note": o.note or (f"By {o.by or 'auto mode'}" if o.auto else ""),
                    "price": prices.get(n),
                }
                for prices in [self._fill_prices()]
                for n, o in reversed(list(enumerate(account.orders)))
            ],
        }

    def _fill_prices(self) -> dict[int, float]:
        """Fills are in the same order as the orders that filled."""
        filled = [n for n, order in enumerate(self.account.orders) if order.state == "filled"]
        return dict(zip(filled, (f.price for f in self.account.fills), strict=True))

    def _chain(self) -> list[dict]:
        board = self._board
        if board.spot is None:
            return []
        middle = min(range(len(board.strikes)), key=lambda n: abs(board.strikes[n] - board.spot))
        rows = []
        for strike in board.strikes[max(0, middle - ROWS) : middle + ROWS + 1]:
            row = {"strike": strike, "middle": strike == board.strikes[middle]}
            for side, number in SIDES.items():
                quote = board.quote(number, strike)
                row[side] = quote and {
                    "bid": quote.bid,
                    "ask": quote.ask,
                    "traded": quote.traded,
                    "interest": quote.interest,
                    "added": self._added(number, strike),
                }
            rows.append(row)
        return rows

    def _volatility(self, now: datetime) -> dict | None:
        """The Greeks of each strike in the table, and the call and put at the middle strike
        together. None until there are prices."""
        found = chain(self._board, now)
        if found is None:
            return None
        sides = {name: found.greeks(number) for name, number in SIDES.items()}
        rows = {}
        for n, strike in enumerate(found.strikes):
            if np.isfinite(found.vols[n]) and abs(n - found.middle) <= ROWS:
                each = {
                    name: {greek: round(float(values[n]), 6) for greek, values in side.items()}
                    for name, side in sides.items()
                }
                rows[f"{strike:g}"] = {"vol": float(found.vols[n])} | each
        middle = float(found.strikes[found.middle])
        return {"rows": rows, "strike": middle, "straddle": found.straddle}

    def _added(self, side: int, strike: float) -> float | None:
        """How much the open interest has changed since yesterday's close."""
        quote = self._board.quote(side, strike)
        before = self._board.earlier_interest.get(self._board.key(side, strike))
        if before is None or quote is None or quote.interest is None:
            return None
        return quote.interest - before

    def _interest(self) -> dict | None:
        """Where open interest is largest and has grown most, among all strikes with live prices.
        None when it is not known, as in a replay."""
        board, result = self._board, {}
        strikes = board.quoted()
        for name, side in SIDES.items():
            held = {k: q.interest for k in strikes if (q := board.quote(side, k)) and q.interest}
            if not held:
                return None
            most = max(held, key=held.get)
            added = {k: a for k in held if (a := self._added(side, k)) is not None}
            grown = max(added, key=added.get) if len(added) == len(held) else None
            result[name] = {
                "strike": most,
                "units": held[most],
                "added": {"strike": grown, "units": added[grown]}
                if grown is not None and added[grown] > 0
                else None,
            }
        totals = [
            sum(q.interest for k in strikes if (q := board.quote(side, k)) and q.interest)
            for side in (CALL, PUT)
        ]
        return result | {"strikes": len(strikes), "ratio": totals[1] / totals[0]}


def depth_on(boards: list[Board], contract: Contract) -> Depth | None:
    """Live prices for a contract, if one of these boards follows it."""
    for board in boards:
        if (contract.index, contract.expiry) == (board.index.id, str(board.expiry)):
            quote = board.quote(SIDES[contract.side], contract.strike)
            return Depth(quote.bids, quote.asks) if quote else None
    return None
