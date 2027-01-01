"""Which strike a rule of your own buys, when it does not leave that to the app.

By place: 1 is the first strike in the money, 2 the next one, 0 the nearest to the index, and −1 the
first out of the money. By price: the option whose price is nearest to an amount.
"""

import numpy as np

from collector.config import CollectorError

from .pricing import CALL

DEEPEST, FARTHEST = 3, -3
LOWEST, HIGHEST = 5, 2000  # rupees


def checked(choice) -> dict | None:
    if choice is None:
        return None
    if isinstance(choice, dict) and choice.get("by") == "place":
        place = choice.get("place")
        if type(place) is int and FARTHEST <= place <= DEEPEST:
            return {"by": "place", "place": place}
    elif isinstance(choice, dict) and choice.get("by") == "price":
        price = choice.get("price")
        if type(price) not in (int, float) or not LOWEST <= price <= HIGHEST:
            raise CollectorError(f"The option’s price must be from ₹{LOWEST} to ₹{HIGHEST}.")
        return {"by": "price", "price": price}
    raise CollectorError("Choose which strike to buy.")


def words(choice: dict) -> str:
    if choice["by"] == "price":
        return f"the option priced nearest to ₹{choice['price']:g}"
    place = choice["place"]
    if place == 0:
        return "the strike nearest to Nifty"
    number = ("first", "second", "third")[abs(place) - 1]
    return f"the {number} strike {'in' if place > 0 else 'out of'} the money"


def wanted(
    choice: dict, side: int, spot: np.ndarray, strikes: np.ndarray, close: np.ndarray, step: int
) -> np.ndarray:
    """The strike to buy at each minute, or NaN where there is none with a price. `close` has the
    option prices as (minute, strike)."""
    away = 1 if side == CALL else -1  # the way out of the money
    with np.errstate(invalid="ignore"):
        if choice["by"] == "price":
            far = np.where(np.isfinite(close), np.abs(close - choice["price"]), np.inf)
            column = far.argmin(1)
            return np.where(np.isfinite(far.min(1)), strikes[column], np.nan)
        place = choice["place"]
        if place == 0:
            strike = np.round(spot / step) * step
        else:
            # The index exactly on a strike: that one is neither in nor out of the money.
            edge = np.ceil(away * spot / step) * step * away
            strike = edge - away * step * place if place > 0 else edge - away * step * (place + 1)
            if place < 0:
                strike = np.where(edge == spot, strike + away * step, strike)
        column = np.where(np.isfinite(strike), (strike - strikes[0]) / step, -1).astype(int)
    inside = (column >= 0) & (column < len(strikes))
    price = close[np.arange(len(close)), np.where(inside, column, 0)]
    return np.where(inside & np.isfinite(price), strike, np.nan)
