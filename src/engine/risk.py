"""Gautham's daily risk rules: the further down the day is, the better a trade must be.

Used by the backtest now and by the live meters later. Losses are measured on that day's
total trading capital, and profit has no limit.
"""

from dataclasses import dataclass

NORMAL = 0.55
AFTER_THREE_WINS = 0.52
EXCEPTION = 0.85
CAUTION_AT, STOP_AT, END_AT = 0.05, 0.10, 0.12
ABOVE_BREAK_EVEN = 0.02


@dataclass(frozen=True)
class Permission:
    line: float  # confidence needed right now
    lots: int


@dataclass
class DayRisk:
    capital: float
    full_lots: int
    worst_loss_per_lot: float  # rupees, if a trade hits its stop
    result: float = 0.0  # rupees made or lost today
    wins_in_a_row: int = 0
    exception_used: bool = False

    def permission(self, break_even: float) -> Permission | None:
        """None means no more trades today."""
        loss = round(max(0.0, -self.result / self.capital), 9)
        lots = self.full_lots
        if loss >= END_AT:
            return None
        if loss >= STOP_AT:
            after = loss + self.worst_loss_per_lot / self.capital
            if self.exception_used or after > END_AT:
                return None
            line, lots = EXCEPTION, 1
        elif loss >= CAUTION_AT:
            line = 0.65 + 0.10 * (loss - CAUTION_AT) / (STOP_AT - CAUTION_AT)
            lots = max(1, lots // 2)
        elif self.wins_in_a_row >= 3 and self.result > 0:
            line = AFTER_THREE_WINS
        else:
            line = NORMAL + 2 * loss
        return Permission(max(line, break_even + ABOVE_BREAK_EVEN), lots)

    @property
    def cash(self) -> float:
        """Money that can buy options now. Today's profit is not counted, to stay careful."""
        return self.capital + min(self.result, 0.0)

    def lots_that_fit(self, premium: float, lot_size: int, lots: int) -> int:
        """How many of `lots` the cash can buy. An option is paid for in full."""
        return min(lots, int(self.cash // (premium * lot_size)))

    def record(self, rupees: float) -> None:
        if -self.result / self.capital >= STOP_AT - 1e-9:
            self.exception_used = True
        self.result += rupees
        self.wins_in_a_row = self.wins_in_a_row + 1 if rupees > 0 else 0
