"""What the live option prices say: volatility for each strike, and the Greeks from it."""

from dataclasses import dataclass
from datetime import datetime

import numpy as np

from collector.market import at
from engine.legs import greeks
from engine.pricing import CALL, PUT, implied_vol

from .board import Board, Quote

NEAR = 2  # strikes on each side of the index that tell what the future is worth


@dataclass(frozen=True)
class Chain:
    strikes: np.ndarray
    prices: np.ndarray  # (side, strike): between the best buyer and the best seller
    vols: np.ndarray  # (strike,)
    spot: float
    ahead: float
    years: float

    @property
    def middle(self) -> int:
        """The strike nearest to the index."""
        return int(np.abs(self.strikes - self.spot).argmin())

    @property
    def straddle(self) -> float | None:
        """What the call and the put at that strike cost together."""
        total = float(self.prices[:, self.middle].sum())
        return total if np.isfinite(total) else None

    def greeks(self, side: int) -> dict[str, np.ndarray]:
        return greeks(side, self.spot + self.ahead, self.strikes, self.years, self.vols)

    def vol(self, strikes) -> np.ndarray:
        """For strikes without a price of their own, the nearest one that has it."""
        known = np.isfinite(self.vols)
        return np.interp(strikes, self.strikes[known], self.vols[known])


def years_left(board: Board, now: datetime) -> float:
    return max((at(board.expiry, 15, 30) - now).total_seconds(), 60) / (365 * 86400)


def _price(quote: Quote | None) -> float:
    if quote is None:
        return float("nan")
    return (quote.bid + quote.ask) / 2 if quote.bid and quote.ask else quote.price


def chain(board: Board, now: datetime) -> Chain | None:
    """None until there are prices near the index."""
    strikes = np.array(board.quoted())
    if board.spot is None or not len(strikes):
        return None
    prices = np.array([[_price(board.quote(side, k)) for k in strikes] for side in (CALL, PUT)])
    middle = int(np.abs(strikes - board.spot).argmin())
    near = slice(max(middle - NEAR, 0), middle + NEAR + 1)
    forwards = (strikes + prices[CALL] - prices[PUT])[near]
    forwards = forwards[np.isfinite(forwards)]
    if not len(forwards):
        return None
    forward, years = float(np.median(forwards)), years_left(board, now)
    # An option out of the money says more about volatility than the one in the money beside it.
    vols = np.array([implied_vol(side, prices[side], forward, strikes, years) for side in (0, 1)])
    outer = np.where(strikes >= forward, vols[CALL], vols[PUT])
    other = np.where(strikes >= forward, vols[PUT], vols[CALL])
    vols = np.where(np.isfinite(outer), outer, other)
    if not np.isfinite(vols).any():
        return None
    return Chain(strikes, prices, vols, board.spot, forward - board.spot, years)
