"""What the paper trading window shows, and what its buttons do."""

from datetime import datetime

from collector.config import CollectorError
from collector.market import from_ms
from display.board import Board
from engine.day import EXIT_BAR
from engine.pricing import CALL, PUT

from .account import BUY, SELL, Account, Depth, charges, walk
from .fills import Contract

SIDES = {"call": CALL, "put": PUT}
ROWS = 7  # strikes shown on each side of the index
CLOSE_BAR = EXIT_BAR + 10  # anything still held is sold ten minutes after the last SELL
AUTOMATIC = "Sold automatically before the close"


class Window:
    def __init__(self, board: Board, account: Account, index: str, lot_size: int, mock: bool):
        self._board, self.account, self._mock = board, account, mock
        self._index, self._lot_size = index, lot_size

    def _contract(self, side: str, strike: float) -> Contract:
        expiry = str(self._board.expiry)
        return Contract(self._index, side, float(strike), expiry, self._lot_size)

    def update(self, now: datetime) -> None:
        if self._board.bar(now) >= CLOSE_BAR:
            if self.account.holding or self.account.waiting:
                self.account.close_out(now, AUTOMATIC)
        else:
            self.account.update(now, lambda contract: self._board.fresh(now))

    def act(self, action: dict, now: datetime) -> None:
        kind = action.get("type")
        if kind == "cancel":
            self.account.cancel(now)
        elif kind == "reset":
            self.account.reset(action.get("value"), now)
        elif kind in (BUY, SELL):
            side, strike = action.get("side"), action.get("strike")
            if side not in SIDES or strike not in self._board.strikes:
                raise CollectorError("That option is not in today’s list.")
            if not self._board.fresh(now):
                raise CollectorError("Prices are not arriving, so the order was not placed.")
            if kind == BUY and self._board.bar(now) >= EXIT_BAR:
                raise CollectorError("It is too late in the day to buy.")
            limit = action.get("limit")
            self.account.place(kind, self._contract(side, strike), action.get("lots"), limit, now)
        else:
            raise CollectorError("That button no longer applies.")

    def snapshot(self, now: datetime) -> dict:
        board, account = self._board, self.account
        value, held = account.cash, None
        if holding := account.holding:
            contract, units = holding.contract, holding.lots * holding.contract.lot_size
            depth = depth_on(board, contract, self._index)
            bid = walk(depth.bids, units) if depth and depth.bids else holding.price
            value += bid * units - charges(SELL, bid, units)
            paid = holding.price * units + charges(BUY, holding.price, units)
            held = {
                "side": contract.side,
                "strike": contract.strike,
                "lots": holding.lots,
                "paid": holding.price,
                "bid": bid,
                "rupees": bid * units - charges(SELL, bid, units) - paid,
            }
        notice = ""
        if not board.fresh(now) and board.session.start <= now < board.session.end:
            notice = "Prices are not arriving. Orders wait until they return."
        return {
            "source": "Simulated prices" if self._mock else "Live Upstox prices",
            "real": not self._mock,
            "notice": notice,
            "note": account.note,
            "time": f"{now:%I:%M:%S %p}".lstrip("0").lower(),
            "name": self._index,
            "expiry": f"{board.expiry:%d %b %Y}".lstrip("0"),
            "index": board.spot,
            "lot_size": self._lot_size,
            "account": {
                "opening": account.opening,
                "cash": account.cash,
                "value": value,
                "result": value - account.opening,
            },
            "holding": held,
            "waiting": bool(account.waiting),
            "chain": self._chain(),
            "orders": [
                {
                    "time": f"{from_ms(o.placed_ms):%I:%M:%S}".lstrip("0"),
                    "action": o.action,
                    "side": o.contract.side,
                    "strike": o.contract.strike,
                    "lots": o.lots,
                    "limit": o.limit,
                    "state": o.state,
                    "note": o.note,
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
                row[side] = {"bid": quote.bid, "ask": quote.ask} if quote else None
            rows.append(row)
        return rows


def depth_on(board: Board, contract: Contract, index: str) -> Depth | None:
    """Live prices for a contract, if this board follows it."""
    if contract.index != index or contract.expiry != str(board.expiry):
        return None
    quote = board.quote(SIDES[contract.side], contract.strike)
    return Depth(quote.bids, quote.asks) if quote else None
