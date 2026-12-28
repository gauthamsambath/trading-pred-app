"""Choose which contracts to record, using the broker's daily contract file."""

from dataclasses import dataclass
from datetime import date

from ..config import CollectorError, RecorderConfig
from ..market import from_ms


@dataclass(frozen=True)
class Instrument:
    key: str
    symbol: str
    kind: str  # INDEX, EQ, FUT, CE or PE
    expiry: date | None = None
    strike: float | None = None
    lot_size: int | None = None


class Universe:
    """Bank Nifty contracts plus the indices and shares that go with them."""

    def __init__(self, rows: list[dict], today: date, config: RecorderConfig):
        self._config = config
        self.contracts: list[Instrument] = []
        shares: dict[str, Instrument] = {}
        for row in rows:
            segment, kind = row.get("segment"), row.get("instrument_type")
            if segment == "NSE_FO" and row.get("underlying_symbol") == "BANKNIFTY":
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
                        )
                    )
            elif segment == "NSE_EQ" and row.get("trading_symbol") in config.stocks:
                if kind == "EQ":
                    symbol = row["trading_symbol"]
                    shares[symbol] = Instrument(row["instrument_key"], symbol, "EQ")

        options = [c for c in self.contracts if c.kind != "FUT"]
        if not options:
            raise CollectorError("The Upstox contract file has no Bank Nifty options today.")
        self.expiries = sorted({c.expiry for c in options})
        self.missing_stocks = [s for s in config.stocks if s not in shares]
        futures = sorted((c for c in self.contracts if c.kind == "FUT"), key=lambda c: c.expiry)
        self.future = futures[0] if futures else None
        self.base = [Instrument(key, key.split("|")[1], "INDEX") for key in config.indices]
        self.base += futures[:1] + list(shares.values())

    @property
    def lot_size(self) -> int:
        return next(c.lot_size for c in self.contracts if c.expiry == self.expiries[0])

    def options_around(self, spot: float) -> list[Instrument]:
        """Options within the configured distance of the money, for the first two expiries."""
        widths = (self._config.near_expiry_strikes, self._config.next_expiry_strikes)
        chosen = []
        for expiry, width in zip(self.expiries, widths, strict=False):
            chain = [c for c in self.contracts if c.expiry == expiry and c.kind != "FUT"]
            strikes = sorted({c.strike for c in chain})
            middle = min(range(len(strikes)), key=lambda i: abs(strikes[i] - spot))
            wanted = set(strikes[max(0, middle - width) : middle + width + 1])
            chosen += [c for c in chain if c.strike in wanted]
        return chosen
