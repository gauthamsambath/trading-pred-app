"""Invented contracts, in the layout of the contract file Upstox publishes each morning.

Index and share keys are the real ones. Contract numbers are invented: they have eight digits,
which real ones do not, so a practice contract can never be mistaken for a real one.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from collector import market

LOT_SIZE = 30
STEP = 100
STRIKES_EACH_SIDE = 90
EXPIRIES = 3
BANK_NIFTY, VIX = "NSE_INDEX|Nifty Bank", "NSE_INDEX|India VIX"

# Symbol: ISIN, tick size in paise, rough price, and how strongly it follows the index.
SHARES = {
    "HDFCBANK": ("INE040A01034", 5, 1000, 1.0),
    "ICICIBANK": ("INE090A01021", 10, 1400, 1.0),
    "SBIN": ("INE062A01020", 10, 1000, 1.1),
    "AXISBANK": ("INE238A01034", 10, 1250, 1.1),
    "KOTAKBANK": ("INE237A01036", 5, 420, 0.9),
    "FEDERALBNK": ("INE171A01029", 5, 260, 1.0),
    "INDUSINDBK": ("INE095A01012", 5, 860, 1.3),
    "AUBANK": ("INE949L01017", 10, 980, 1.1),
    "IDFCFIRSTB": ("INE092T01019", 1, 82, 1.1),
    "BANKBARODA": ("INE028A01039", 5, 290, 1.2),
    "PNB": ("INE160A01022", 1, 122, 1.2),
    "CANBK": ("INE476A01022", 1, 148, 1.2),
    "UNIONBANK": ("INE692A01016", 1, 152, 1.2),
    "YESBANK": ("INE528G01035", 1, 22, 1.0),
}


@dataclass(frozen=True)
class Contract:
    key: str
    symbol: str
    kind: str  # INDEX, EQ, FUT, CE or PE
    tick: float  # smallest price step, in rupees
    lot: int = 1
    expiry: date | None = None
    strike: float = 0.0


def expiries_from(day: date) -> list[date]:
    """The next monthly expiries. Holidays are not known here, so they are ignored."""
    days = [day + timedelta(days=n) for n in range(100)]
    return [e for e in market.monthly_expiries(d for d in days if d.weekday() < 5) if e >= day][
        :EXPIRIES
    ]


def contracts_for(day: date, spot: float) -> list[Contract]:
    result = [
        Contract(BANK_NIFTY, "BANKNIFTY", "INDEX", 0.05),
        Contract(VIX, "INDIA VIX", "INDEX", 0.01),
    ]
    for symbol, (isin, paise, _, _) in SHARES.items():
        result.append(Contract(f"NSE_EQ|{isin}", symbol, "EQ", paise / 100))
    middle = round(spot / STEP)
    for expiry in expiries_from(day):
        name = f"{expiry:%d %b %y}".upper()
        month = f"{expiry:%y%m}"
        future = f"NSE_FO|{month}0000"
        result.append(Contract(future, f"BANKNIFTY FUT {name}", "FUT", 0.2, LOT_SIZE, expiry))
        for step in range(middle - STRIKES_EACH_SIDE, middle + STRIKES_EACH_SIDE + 1):
            for digit, side in enumerate(("CE", "PE"), 1):
                strike = step * STEP
                result.append(
                    Contract(
                        f"NSE_FO|{month}{step:03d}{digit}",
                        f"BANKNIFTY {strike} {side} {name}",
                        side,
                        0.05,
                        LOT_SIZE,
                        expiry,
                        float(strike),
                    )
                )
    return result


def file_rows(contracts: list[Contract]) -> list[dict]:
    """The same contracts as rows of the Upstox contract file."""
    rows = []
    for contract in contracts:
        segment, token = contract.key.split("|")
        row = {
            "segment": segment,
            "exchange": "NSE",
            "instrument_type": contract.kind,
            "instrument_key": contract.key,
            "trading_symbol": contract.symbol,
            "exchange_token": token,
            "name": token if contract.kind == "INDEX" else contract.symbol,
        }
        if contract.kind != "INDEX":
            row |= {"lot_size": contract.lot, "tick_size": round(contract.tick * 100, 2)}
        if contract.expiry:
            end_of_day = market.at(contract.expiry, 23, 59) + timedelta(seconds=59)
            row |= {
                "name": "BANKNIFTY",
                "weekly": False,
                "asset_symbol": "BANKNIFTY",
                "underlying_symbol": "BANKNIFTY",
                "asset_key": BANK_NIFTY,
                "underlying_key": BANK_NIFTY,
                "asset_type": "INDEX",
                "underlying_type": "INDEX",
                "expiry": int(end_of_day.timestamp() * 1000),
                "strike_price": contract.strike,
                "minimum_lot": contract.lot,
                "freeze_quantity": 600.0,
                "qty_multiplier": 1.0,
            }
        rows.append(row)
    return rows
