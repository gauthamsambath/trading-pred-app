"""Gautham's daily risk rules: the further down the day is, the better a trade must be.

Used by the backtest now and by the live meters later. Losses are measured on that day's
total trading capital, and profit has no limit.
"""

from dataclasses import dataclass

NORMAL = 0.55
AFTER_THREE_WINS = 0.52
CAUTION_AT, STOP_AT = 0.05, 0.10
ABOVE_BREAK_EVEN = 0.02


@dataclass(frozen=True)
class Permission:
    line: float  # confidence needed right now
    lots: int


@dataclass
class DayRisk:
    capital: float
    full_lots: int
    result: float = 0.0  # rupees made or lost today
    wins_in_a_row: int = 0
    trades: int = 0

    def permission(self, break_even: float) -> Permission | None:
        """None means no more trades today."""
        loss = round(max(0.0, -self.result / self.capital), 9)
        if loss >= STOP_AT:
            return None
        if loss >= CAUTION_AT:
            line = 0.65 + 0.10 * (loss - CAUTION_AT) / (STOP_AT - CAUTION_AT)
        elif self.wins_in_a_row >= 3 and self.result > 0:
            line = AFTER_THREE_WINS
        else:
            line = NORMAL + 2 * loss
        return Permission(max(line, break_even + ABOVE_BREAK_EVEN), self.full_lots)

    @property
    def cash(self) -> float:
        """Money that can buy options now. Today's profit is not counted, to stay careful."""
        return self.capital + min(self.result, 0.0)

    def lots_that_fit(self, premium: float, lot_size: int, lots: int) -> int:
        """How many of `lots` the cash can buy. An option is paid for in full."""
        return min(lots, int(self.cash // (premium * lot_size)))

    def record(self, rupees: float) -> None:
        self.result += rupees
        self.trades += 1
        self.wins_in_a_row = self.wins_in_a_row + 1 if rupees > 0 else 0
