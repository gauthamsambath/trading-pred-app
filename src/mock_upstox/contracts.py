"""Invented contracts, in the layout of the contract file Upstox publishes each morning.

Index and share keys are the real ones. Contract numbers are invented: they have eight digits
or more, which real ones do not, so a practice contract can never be mistaken for a real one.
"""

from dataclasses import dataclass
from datetime import date, timedelta

from collector import market
from collector.indexes import INDEXES, VIX_KEY, Index

MONTHS, WEEKS = 3, 4
STRIKES_EACH_SIDE = {"NIFTY": 60, "BANKNIFTY": 90}
FUTURE_TICKS = {"NIFTY": 0.1, "BANKNIFTY": 0.2}
FREEZE_QUANTITIES = {"NIFTY": 1755.0, "BANKNIFTY": 600.0}

# Symbol: ISIN, tick size in paise, rough price, and how strongly it follows its index:
# Bank Nifty for its own members, Nifty 50 for the rest.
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
    "ADANIENT": ("INE423A01024", 10, 2500, 1.0),
    "ADANIPORTS": ("INE742F01042", 10, 1860, 1.0),
    "APOLLOHOSP": ("INE437A01024", 50, 9200, 1.0),
    "ASIANPAINT": ("INE021A01026", 10, 2560, 1.0),
    "BAJAJ-AUTO": ("INE917I01010", 100, 10500, 1.0),
    "BAJAJFINSV": ("INE918I01026", 10, 1860, 1.0),
    "BAJFINANCE": ("INE296A01032", 10, 1070, 1.0),
    "BEL": ("INE263A01024", 5, 415, 1.0),
    "BHARTIARTL": ("INE397D01024", 10, 2060, 1.0),
    "BSE": ("INE118H01025", 10, 3950, 1.0),
    "CIPLA": ("INE059A01026", 10, 1520, 1.0),
    "COALINDIA": ("INE522F01014", 5, 400, 1.0),
    "DRREDDY": ("INE089A01031", 10, 1360, 1.0),
    "EICHERMOT": ("INE066A01021", 50, 8000, 1.0),
    "ETERNAL": ("INE758T01015", 5, 380, 1.0),
    "GRASIM": ("INE047A01021", 10, 3140, 1.0),
    "HCLTECH": ("INE860A01027", 10, 1480, 1.0),
    "HDFCLIFE": ("INE795G01014", 5, 595, 1.0),
    "HINDALCO": ("INE038A01020", 5, 920, 1.0),
    "HINDUNILVR": ("INE030A01027", 10, 2120, 1.0),
    "INDIGO": ("INE646L01027", 50, 5500, 1.0),
    "INFY": ("INE009A01021", 10, 1140, 1.0),
    "ITC": ("INE154A01025", 5, 300, 1.0),
    "JIOFIN": ("INE758E01017", 1, 217.5, 1.0),
    "JSWSTEEL": ("INE019A01038", 10, 1340, 1.0),
    "LT": ("INE018A01030", 10, 4150, 1.0),
    "M&M": ("INE101A01026", 10, 3300, 1.0),
    "MARUTI": ("INE585B01010", 100, 13300, 1.0),
    "MAXHEALTH": ("INE027H01010", 10, 1070, 1.0),
    "NESTLEIND": ("INE239A01024", 10, 1320, 1.0),
    "NTPC": ("INE733E01010", 5, 325, 1.0),
    "ONGC": ("INE213A01029", 1, 227, 1.0),
    "POWERGRID": ("INE752E01010", 5, 270, 1.0),
    "RELIANCE": ("INE002A01018", 10, 1300, 1.0),
    "SBILIFE": ("INE123W01016", 10, 1800, 1.0),
    "SHRIRAMFIN": ("INE721A01047", 5, 920, 1.0),
    "SUNPHARMA": ("INE044A01036", 10, 2020, 1.0),
    "TATACONSUM": ("INE192A01025", 10, 1150, 1.0),
    "TATASTEEL": ("INE081A01020", 1, 175, 1.0),
    "TCS": ("INE467B01029", 10, 2560, 1.0),
    "TECHM": ("INE669C01036", 5, 930, 1.0),
    "TITAN": ("INE280A01028", 10, 4750, 1.0),
    "TMPV": ("INE155A01022", 5, 275, 1.0),
    "TRENT": ("INE849A01020", 10, 3250, 1.0),
    "ULTRACEMCO": ("INE481G01011", 100, 12300, 1.0),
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
    underlying: str = ""  # the index id, for futures and options


def expiries_from(index: Index, day: date) -> list[date]:
    """Expiries that are listed. Holidays are not known here, so they are ignored."""
    days = [day + timedelta(days=n) for n in range(100)]
    days = [d for d in days if d.weekday() < 5]
    months = [e for e in market.monthly_expiries(days) if e >= day][:MONTHS]
    if not index.weekly:
        return months
    weeks = [e for e in market.weekly_expiries(days) if e >= day][:WEEKS]
    return sorted({*weeks, next(e for e in months if e >= weeks[-1])})


def contracts_for(day: date, spots: dict[str, float]) -> list[Contract]:
    """`spots` has the price of each index, by its id."""
    result = [Contract(i.key, i.id, "INDEX", 0.05) for i in INDEXES.values()]
    result.append(Contract(VIX_KEY, "INDIA VIX", "INDEX", 0.01))
    for symbol, (isin, paise, _, _) in SHARES.items():
        result.append(Contract(f"NSE_EQ|{isin}", symbol, "EQ", paise / 100))
    for index in INDEXES.values():
        result += _derivatives(index, day, spots[index.id])
    return result


def _derivatives(index: Index, day: date, spot: float) -> list[Contract]:
    result = []
    middle, each_side = round(spot / index.step), STRIKES_EACH_SIDE[index.id]
    expiries = expiries_from(index, day)
    for expiry in expiries:
        name = f"{expiry:%d %b %y}".upper()
        # Weekly contracts need the day too, which also keeps the two indexes apart.
        code = f"{expiry:%y%m%d}" if index.weekly else f"{expiry:%y%m}"
        common = {"lot": index.lot_size, "expiry": expiry, "underlying": index.id}
        if expiry in market.monthly_expiries([expiry]):
            tick = FUTURE_TICKS[index.id]
            symbol = f"{index.id} FUT {name}"
            result.append(Contract(f"NSE_FO|{code}0000", symbol, "FUT", tick, **common))
        for step in range(middle - each_side, middle + each_side + 1):
            strike = step * index.step
            for digit, side in enumerate(("CE", "PE"), 1):
                key, symbol = (
                    f"NSE_FO|{code}{step:03d}{digit}",
                    f"{index.id} {strike} {side} {name}",
                )
                result.append(Contract(key, symbol, side, 0.05, strike=float(strike), **common))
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
            index = INDEXES[contract.underlying]
            monthly = contract.expiry in market.monthly_expiries([contract.expiry])
            row |= {
                "name": index.id,
                "weekly": not monthly,
                "asset_symbol": index.id,
                "underlying_symbol": index.id,
                "asset_key": index.key,
                "underlying_key": index.key,
                "asset_type": "INDEX",
                "underlying_type": "INDEX",
                "expiry": int(end_of_day.timestamp() * 1000),
                "strike_price": contract.strike,
                "minimum_lot": contract.lot,
                "freeze_quantity": FREEZE_QUANTITIES[index.id],
                "qty_multiplier": 1.0,
            }
        rows.append(row)
    return rows
