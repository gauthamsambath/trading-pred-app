"""What one round trip costs at Zerodha. Rates checked on 28 December 2026."""

import numpy as np

BROKERAGE = 20.0  # rupees an order
STT_SELL = 0.0015
EXCHANGE = 0.0003553
SEBI = 0.000001
STAMP_BUY = 0.00003
GST = 0.18


def round_trip(buy, sell, units: int):
    """Charges in rupees for buying and selling `units` at these premiums.

    Today's rates are used for every year of history, because the question is what a
    trade like this would earn now.
    """
    bought, sold = np.asarray(buy) * units, np.asarray(sell) * units
    turnover = bought + sold
    fees = 2 * BROKERAGE + EXCHANGE * turnover + SEBI * turnover
    return fees * (1 + GST) + STT_SELL * sold + STAMP_BUY * bought
