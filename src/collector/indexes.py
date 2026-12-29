"""The indexes the app can trade. Everything that differs between them is here.

Lot sizes, strike steps and keys were checked on 29 December 2026 in the contract file that Upstox
publishes each day. Live code must take the lot size and expiry dates from that file, through
`Universe`, because NSE changes them. The lot size here is only for backtests.
"""

from dataclasses import dataclass

from .config import CollectorError

VIX_KEY = "NSE_INDEX|India VIX"


@dataclass(frozen=True)
class Index:
    id: str  # NSE's short name, also used for folders, settings and saved trades
    name: str
    key: str  # at Upstox
    dhan_id: str
    step: int  # points between strikes
    lot_size: int
    weekly: bool  # options expire every week, not only every month
    # On expiry day, trade the following contract: options about to expire lose value fastest.
    skip_expiry_day: bool
    vol_over_vix: float  # how much more it moves than India VIX says, for estimated prices
    # Proposed trade rules for one lot and Rs 20,000, in points of option premium.
    target_points: float
    stop_points: float
    slippage_points: float
    max_premium: float
    min_delta: float
    # The shares in the index. NSE reviews them from time to time.
    stocks: tuple[str, ...]


NIFTY = Index(
    id="NIFTY",
    name="Nifty 50",
    key="NSE_INDEX|Nifty 50",
    dhan_id="13",
    step=50,
    lot_size=65,
    weekly=True,
    skip_expiry_day=True,
    vol_over_vix=1.0,
    target_points=18,
    stop_points=12,
    slippage_points=1,
    max_premium=275,
    min_delta=0.45,
    # fmt: off
    stocks=(
        "ADANIENT",
        "ADANIPORTS",
        "APOLLOHOSP",
        "ASIANPAINT",
        "AXISBANK",
        "BAJAJ-AUTO",
        "BAJAJFINSV",
        "BAJFINANCE",
        "BEL",
        "BHARTIARTL",
        "BSE",
        "CIPLA",
        "COALINDIA",
        "DRREDDY",
        "EICHERMOT",
        "ETERNAL",
        "GRASIM",
        "HCLTECH",
        "HDFCBANK",
        "HDFCLIFE",
        "HINDALCO",
        "HINDUNILVR",
        "ICICIBANK",
        "INDIGO",
        "INFY",
        "ITC",
        "JIOFIN",
        "JSWSTEEL",
        "KOTAKBANK",
        "LT",
        "M&M",
        "MARUTI",
        "MAXHEALTH",
        "NESTLEIND",
        "NTPC",
        "ONGC",
        "POWERGRID",
        "RELIANCE",
        "SBILIFE",
        "SBIN",
        "SHRIRAMFIN",
        "SUNPHARMA",
        "TATACONSUM",
        "TATASTEEL",
        "TCS",
        "TECHM",
        "TITAN",
        "TMPV",
        "TRENT",
        "ULTRACEMCO",
    ),
    # fmt: on
)

BANKNIFTY = Index(
    id="BANKNIFTY",
    name="Bank Nifty",
    key="NSE_INDEX|Nifty Bank",
    dhan_id="25",
    step=100,
    lot_size=30,
    weekly=False,
    skip_expiry_day=False,
    vol_over_vix=1.2,
    target_points=39,
    stop_points=26,
    slippage_points=2,
    max_premium=600,
    min_delta=0.45,
    # fmt: off
    stocks=(
        "HDFCBANK",
        "ICICIBANK",
        "SBIN",
        "AXISBANK",
        "KOTAKBANK",
        "FEDERALBNK",
        "INDUSINDBK",
        "AUBANK",
        "IDFCFIRSTB",
        "BANKBARODA",
        "PNB",
        "CANBK",
        "UNIONBANK",
        "YESBANK",
    ),
    # fmt: on
)

INDEXES = {index.id: index for index in (NIFTY, BANKNIFTY)}
DEFAULT = NIFTY


def find(name: str) -> Index:
    try:
        return INDEXES[name.strip().upper()]
    except KeyError:
        known = " or ".join(INDEXES)
        raise CollectorError(f'The index must be {known}, not "{name}".') from None
