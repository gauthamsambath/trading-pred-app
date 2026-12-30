"""What one round trip costs at Zerodha. Rates checked on 28 December 2026."""

import numpy as np

BROKERAGE = 20.0  # rupees an order
STT_SELL = 0.0015
EXCHANGE = 0.0003553
SEBI = 0.000001
STAMP_BUY = 0.00003
GST = 0.18
# The most units NSE takes in one order. A bigger trade is split, and each order pays brokerage.
ORDER_LIMIT = {"NIFTY": 1755, "BANKNIFTY": 600}
# Buying more takes offers further from the best price. In the Nifty 50 order book of 30 December
# 2026 the gap grew by less than this for each extra lot, as a share of the assumed slippage.
SLIPPAGE_PER_LOT = 0.01


def round_trip(buy, sell, units: int):
    """Charges in rupees for buying and selling `units` at these premiums.

    Today's rates are used for every year of history, because the question is what a
    trade like this would earn now.
    """
    bought, sold = np.asarray(buy) * units, np.asarray(sell) * units
    turnover = bought + sold
    fees = 2 * BROKERAGE + EXCHANGE * turnover + SEBI * turnover
    return fees * (1 + GST) + STT_SELL * sold + STAMP_BUY * bought


def extra_for_size(lots: int, lot_size: int, index: str, slippage_points: float) -> float:
    """Rupees a trade of `lots` costs more than `lots` separate trades of one lot.

    Usually below zero, because one order pays brokerage once however many lots it holds.
    """
    units = lots * lot_size
    orders = -(-units // ORDER_LIMIT[index])
    brokerage = 2 * BROKERAGE * (1 + GST) * (orders - lots)
    return brokerage + 2 * slippage_points * SLIPPAGE_PER_LOT * (lots - 1) * units
