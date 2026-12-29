"""Choose which contracts to record, using the broker's daily contract file."""

from dataclasses import dataclass
from datetime import date

from ..config import CollectorError, RecorderConfig
from ..indexes import VIX_KEY, Index
from ..market import from_ms, trading_expiry


@dataclass(frozen=True)
class Instrument:
    key: str
    symbol: str
    kind: str  # INDEX, EQ, FUT, CE or PE
    expiry: date | None = None
    strike: float | None = None
    lot_size: int | None = None
    underlying: str | None = None  # the index id, for futures and options


class Universe:
    """One index with its contracts and shares, and India VIX."""

    def __init__(self, rows: list[dict], today: date, config: RecorderConfig, index: Index):
        self.index = index
        self._config = config
        self.contracts: list[Instrument] = []
        shares: dict[str, Instrument] = {}
        for row in rows:
            segment, kind = row.get("segment"), row.get("instrument_type")
            if segment == "NSE_FO" and row.get("underlying_symbol") == index.id:
                expiry = from_ms(row["expiry"]).date()
                if expiry >= today and kind in ("CE", "PE", "FUT"):
                    self.contracts.append(
                        Instrument(
                            key=row["instrument_key"],
                            symbol=row["trading_symbol"],
                            kind=kind,
                            expiry=expiry,
                            strike=float(row["strike_price"]) if kind != "FUT" else None,
                            lot_size=int(row["lot_size"]),
                            underlying=index.id,
                        )
                    )
            elif segment == "NSE_EQ" and row.get("trading_symbol") in index.stocks:
                if kind == "EQ":
                    symbol = row["trading_symbol"]
                    shares[symbol] = Instrument(row["instrument_key"], symbol, "EQ")

        options = [c for c in self.contracts if c.kind != "FUT"]
        if not options:
            raise CollectorError(f"The Upstox contract file has no {index.name} options today.")
        self.expiries = sorted({c.expiry for c in options})
        self.trading_expiry = trading_expiry(index, today, self.expiries)
        self.missing_stocks = [s for s in index.stocks if s not in shares]
        futures = sorted((c for c in self.contracts if c.kind == "FUT"), key=lambda c: c.expiry)
        self.future = futures[0] if futures else None
        self.base = [Instrument(key, key.split("|")[1], "INDEX") for key in (index.key, VIX_KEY)]
        self.base += futures[:1] + list(shares.values())

    @property
    def lot_size(self) -> int:
        return next(c.lot_size for c in self.contracts if c.expiry == self.trading_expiry)

    def options_around(self, spot: float) -> list[Instrument]:
        """Options within the configured distance of the money, for the first two expiries."""
        near, following = self._config.near_expiry_strikes, self._config.next_expiry_strikes
        chosen = []
        for expiry in self.expiries[:2]:
            wide = expiry in (self.expiries[0], self.trading_expiry)
            width = near if wide else following
            chain = [c for c in self.contracts if c.expiry == expiry and c.kind != "FUT"]
            strikes = sorted({c.strike for c in chain})
            middle = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))
            wanted = set(strikes[max(0, middle - width) : middle + width + 1])
            chosen += [c for c in chain if c.strike in wanted]
        return chosen
