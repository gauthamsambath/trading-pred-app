"""What any trading app tells the recommender: which option was bought or sold, and the price.

Paper trading produces these now. A reader for Zerodha's official API only has to produce the
same list for its trades to show on the signal screen.
"""

from dataclasses import dataclass
from typing import Protocol

BUY, SELL = "buy", "sell"


@dataclass(frozen=True)
class Contract:
    index: str  # the index the option belongs to, such as BANKNIFTY
    side: str  # call or put
    strike: float
    expiry: str  # YYYY-MM-DD
    lot_size: int


@dataclass(frozen=True)
class Fill:
    id: str
    time_ms: int
    action: str  # buy or sell
    contract: Contract
    lots: int
    price: float  # average for the whole fill
    charges: float
    asked_ms: int | None = None  # when the button was pressed
    best: float | None = None  # best price on offer when it filled
    auto: bool = False  # placed by auto mode or the after-buy guide


class TradeSource(Protocol):
    """Today's fills, oldest first. The list only grows, and starts empty each day."""

    fills: list[Fill]
    opening: float  # money in the account at the start of the day
    earlier: tuple[str, list[Fill]] | None  # the last day traded before today, with its fills
