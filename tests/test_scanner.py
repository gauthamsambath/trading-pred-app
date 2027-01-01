import asyncio
import json
from datetime import date, datetime, timedelta

import httpx
import numpy as np
import pytest

from collector import market
from collector.config import CollectorError
from display import scanner as module
from display.scanner import SavedScans, Scanner, ScannerPage
from engine import own_rules
from engine.shares import (
    READY,
    Prices,
    Scan,
    bars,
    found,
    levels,
    on_days_only,
    past,
    read,
    technicals,
)
from engine.track import DAY

TODAY = date(2026, 12, 31)  # a Thursday


def value(id, candle=DAY, **more):
    more |= {"line": "close"} if id == "price" else {}
    return {"id": id, "candle": candle, "style": "usual", "back": 0, **more}


def number(n):
    return {"id": "number", "value": n}


def compare(left, way, *right, signs=()):
    return {
        "what": "compare", "left": {"of": [left], "signs": []}, "is": way,
        "right": {"of": list(right), "signs": list(signs)},
    }  # fmt: skip


def scan(*parts, name="Mine"):
    return read({"name": name, "parts": list(parts)})


ABOVE_105 = compare(value("price"), "above", number(105))


def workdays(count, last=TODAY - timedelta(days=1)):
    days = []
    while len(days) < count:
        if last.weekday() < 5:
            days.append(last)
        last -= timedelta(days=1)
    return days[::-1]


def daily(closes, volume=1000):
    c = np.asarray(closes, float)
    return np.stack([c, c + 1, c - 1, c, np.full(len(c), volume)], axis=1)


def minutes(day, closes, first=0, volume=10):
    start = market.at(day, 9, 15) + timedelta(minutes=first)
    return [(start + timedelta(minutes=n), c, c + 0.5, c - 0.5, c, volume)
            for n, c in enumerate(closes)]  # fmt: skip


def share(closes=(100,) * 40, now=()):
    prices = Prices(workdays(len(closes)), daily(closes), [])
    prices.today(minutes(TODAY, now))
    return prices


# Candles


def test_today_joins_the_day_candles_and_an_unfinished_candle_waits():
    prices = share(now=[101, 103, 102, 104, 105, 106, 107])
    o, h, low, c, v = prices.candles(DAY)
    assert (len(c), o[-1], h[-1], low[-1], c[-1], v[-1]) == (41, 101, 107.5, 100.5, 107, 70)
    assert list(prices.candles(5)[3]) == [105]  # minutes 6 and 7 are still one growing candle
    assert prices.dates[-1] == TODAY
    prices.today(minutes(TODAY, [101] * 10))
    assert list(prices.candles(5)[3]) == [101, 101]


def test_a_day_in_both_kinds_of_candles_counts_once():
    days = workdays(3)
    prices = Prices(days, daily([100, 101, 102]), minutes(days[-1], [50] * 30))
    assert list(prices.candles(DAY)[3]) == [100, 101, 102]


def test_the_quote_compares_with_the_days_before():
    quote = share(now=[110] * 100).quote()
    assert (quote["price"], quote["before"], quote["busy"]) == (110, 100, 1)
    assert round(quote["week"]) == 10 and quote["day"] == str(TODAY)
    assert Prices([], np.zeros((0, 5)), []).quote() is None


def test_the_chart_shows_the_candle_that_is_still_growing():
    prices = share(now=[101] * 7)
    assert [row[1] for row in bars(prices, 5)] == [0, 5]
    assert len(bars(prices, DAY)) == 41
    assert bars(share(), 5) == []


# Scans


def test_a_scan_looks_at_now():
    assert found(share(now=[106]), scan(ABOVE_105))
    assert not found(share(now=[106, 104]), scan(ABOVE_105))


def test_a_crossing_is_only_true_in_its_own_candle():
    crossing = scan(compare(value("price", 5), "crosses_above", number(100)))
    assert found(share(now=[99] * 5 + [101] * 5), crossing)
    assert not found(share(now=[99] * 5 + [101] * 10), crossing)


def test_volume_can_be_compared_with_its_usual_size():
    busy = next(s for s in READY if s.id == "busy")
    assert found(share(now=[100] * 210), busy)
    assert not found(share(now=[100] * 190), busy)


def test_the_usual_volume_leaves_out_the_candle_itself():
    prices = Prices(workdays(30), daily([100] * 30, np.arange(30)), [])
    asked = read({"parts": [compare(value("volume_average", length=20), "above", number(18.4))]})
    usual = compare(value("volume_average", length=20), "above", number(18.6))
    assert found(prices, asked) and not found(prices, scan(usual))  # the mean of 9 to 28


def test_the_first_fifteen_minutes():
    above = next(s for s in READY if s.id == "range-up")
    rising = list(np.linspace(100, 110, 60))
    before = workdays(40)
    prices = Prices(before, daily([100] * 40), minutes(before[-1], [100] * 375))
    prices.today(minutes(TODAY, rising))
    assert found(prices, above)
    prices.today(minutes(TODAY, rising[:10]))
    assert not found(prices, above)  # the range is not known yet


def test_every_ready_made_scan_can_be_asked():
    random = np.random.default_rng(1)
    closes = 100 * np.exp(np.cumsum(random.normal(0, 0.01, 400)))
    prices = share(closes, closes[-1] * np.exp(np.cumsum(random.normal(0, 0.001, 200))))
    for ready in READY:
        assert found(prices, ready) in (True, False)
    assert len({s.id for s in READY}) == len(READY) == 18


@pytest.mark.parametrize(
    "given",
    [None, {"parts": []}, {"parts": [None]}, {"parts": [{"what": "any", "of": 3}]},
     {"parts": [{"what": "move"}]}, {"parts": [ABOVE_105] * 9},
     {"parts": [ABOVE_105], "name": "x" * 41}],
)  # fmt: skip
def test_an_odd_scan_is_refused(given):
    with pytest.raises(CollectorError):
        read(given)


def test_rules_for_the_index_refuse_volume():
    busy = next(s for s in READY if s.id == "busy")
    with pytest.raises(CollectorError, match="no volume"):
        own_rules._conditions(busy.parts)
    assert own_rules._conditions([ABOVE_105])


# The past


def test_the_past_counts_new_hits_and_buys_the_next_morning():
    closes = np.full(400, 100.0)
    closes[300:302] = 106  # two days in a row is one time
    closes[303:] = 101
    prices = share(closes)
    prices.daily[302] = [102, 103, 99, 100, 1000]
    prices.daily[301, 0] = 105
    report = past({"A": prices}, scan(ABOVE_105))
    assert report["times"] == 1 and report["shares"] == 1
    one = report["after"][0]
    assert one["times"] == 1 and one["average"] == pytest.approx(100 * (106 / 105 - 1))


def test_a_split_is_not_a_gain():
    closes = np.full(400, 100.0)
    closes[300] = 106
    closes[304:] = 1060
    after = past({"A": share(closes)}, scan(ABOVE_105))["after"]
    # It is true again after the jump. Of the first time, only the day before the jump counts.
    assert [row["times"] for row in after] == [2, 1, 1]
    assert after[1]["average"] == pytest.approx(0)
    assert after[2]["usual"] == pytest.approx(0, abs=0.1)


def test_short_candles_cannot_be_checked_in_the_past():
    short = scan(compare(value("price", 15), "above", number(1)))
    assert not on_days_only(short) and on_days_only(scan(ABOVE_105))
    with pytest.raises(CollectorError, match="day candles"):
        past({}, short)


# One share


def test_the_summary_counts_a_rising_share_as_up():
    rising = share(100 * 1.004 ** np.arange(300))
    assert technicals(rising, DAY)["word"] == "Strongly up"
    assert technicals(rising, 5)["word"] == "Too few candles"
    assert technicals(share(100 * 0.996 ** np.arange(300)), DAY)["word"] == "Strongly down"


def test_levels_are_sorted_and_show_where_it_turned():
    closes = 100 + 5 * np.sin(np.arange(200) / 6)
    rows = levels(share(closes, [100]))
    assert [r["price"] for r in rows] == sorted((r["price"] for r in rows), reverse=True)
    assert any(r["touches"] >= 2 for r in rows)
    assert all((r["away"] > 0) == (r["price"] > 100) for r in rows)


# Saved lists and scans


def test_lists_and_scans_are_kept(tmp_path):
    saved = SavedScans(tmp_path)
    assert saved.lists() == {"My list": []}
    saved.change("My list", "TCS", True)
    saved.new_list("Banks")
    id = saved.save(scan(ABOVE_105))
    saved.alert(id, True)
    again = SavedScans(tmp_path)
    assert again.lists() == {"My list": ["TCS"], "Banks": []}
    assert [s.name for s in again.scans()] == ["Mine"] and again.alerts() == [id]
    again.remove(id)
    again.remove_list("Banks")
    assert (saved.scans(), saved.alerts(), list(saved.lists())) == ([], [], ["My list"])


def test_what_cannot_be_kept_is_refused(tmp_path):
    saved = SavedScans(tmp_path)
    saved.save(scan(ABOVE_105))
    for wrong in (
        lambda: saved.save(scan(ABOVE_105, name="mine")),
        lambda: saved.save(scan(ABOVE_105, name="")),
        lambda: saved.save(scan(ABOVE_105, name="RSI below 30, day")),
        lambda: saved.new_list("my LIST"),
        lambda: saved.new_list(" "),
        lambda: saved.change("Other", "TCS", True),
        lambda: saved.alert("gone", True),
    ):
        with pytest.raises(CollectorError):
            wrong()


def test_a_damaged_file_does_not_stop_the_page(tmp_path):
    saved = SavedScans(tmp_path)
    saved._file.parent.mkdir(parents=True)
    saved._file.write_text('{"lists": 3, "scans": [{"name": "x"}]}')
    assert saved.lists() == {"My list": []} and saved.scans() == []
    saved._file.write_text("no")
    assert saved.alerts() == []


def test_different_scans_checked_are_counted_once(tmp_path):
    saved = SavedScans(tmp_path)
    assert [saved.count(scan(ABOVE_105)), saved.count(scan(ABOVE_105, name="B"))] == [1, 1]
    assert saved.count(scan(compare(value("price"), "above", number(1)))) == 2


# Reading prices


class Api:
    def __init__(self):
        self.now = {"RELIANCE": [100], "TCS": [100]}
        self.asked = []
        self.missing = set()

    async def instruments(self):
        return [
            {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": s,
             "instrument_key": f"NSE_EQ|{s}", "short_name": f"{s} Limited"}
            for s in ("RELIANCE", "TCS", "SMALLONE")
        ]  # fmt: skip

    async def candles(self, key, unit, first, last):
        self.asked.append((key, unit))
        if key in self.missing:
            request = httpx.Request("GET", "http://x")
            raise httpx.HTTPStatusError("", request=request, response=httpx.Response(400))
        if unit == "minutes":
            return []
        days = [market.at(day, 0, 0) for day in workdays(60)]
        return [(d, *row) for d, row in zip(days, daily([100] * 60).tolist(), strict=True)]

    async def candles_today(self, key):
        return minutes(TODAY, self.now.get(key.split("|")[1], [100]))


class Clock:
    def __init__(self, hour=11, minute=0):
        self.now = market.at(TODAY, hour, minute)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def made(tmp_path):
    api, clock = Api(), Clock()
    saved = SavedScans(tmp_path)
    return Scanner(api, tmp_path / "shares", saved, "Test prices", clock), api, clock


async def first_round(scanner):
    await scanner._step()
    while any(s not in scanner.prices for s in scanner._wanted):
        await scanner._step()


async def until_read(scanner, symbol):
    before = scanner._read_at[symbol]
    for _ in range(50):
        await scanner._step()
        if scanner._read_at[symbol] != before:
            return
    raise AssertionError("never read again")


def test_past_candles_are_fetched_once_a_day(made, tmp_path):
    scanner, api, clock = made
    asyncio.run(first_round(scanner))
    assert {"RELIANCE", "TCS", "Nifty 50"} <= set(scanner.quotes())
    count = len(api.asked)
    again = Scanner(api, tmp_path / "shares", scanner.saved, "Test prices", clock)
    asyncio.run(first_round(again))
    assert len(api.asked) == count
    assert again.quotes() == scanner.quotes()
    json.dumps(again.snapshot(clock()), allow_nan=False)


def test_a_share_without_prices_does_not_stop_the_others(made):
    scanner, api, _ = made
    api.missing = {"NSE_EQ|RELIANCE"}
    asyncio.run(first_round(scanner))
    assert "RELIANCE" not in scanner.quotes() and "TCS" in scanner.quotes()
    assert scanner.picture("RELIANCE", DAY) is None


def test_only_a_share_that_is_new_in_a_scan_gives_an_alert(made):
    scanner, api, clock = made
    id = scanner.saved.save(scan(ABOVE_105))
    scanner.saved.alert(id, True)
    api.now["TCS"] = [106]  # it was so from the start

    async def go():
        await first_round(scanner)
        assert scanner.hits[id] == {"TCS": 0}
        api.now["RELIANCE"] = [100, 107]
        await until_read(scanner, "RELIANCE")
        scanner._send_news()
        assert not scanner.news  # waits for others, so that they come together
        clock.now += timedelta(seconds=31)
        scanner._send_news()
        assert [(n.title, n.text) for n in scanner.news] == [("Scan: Mine", "RELIANCE at ₹107.00.")]
        api.now["RELIANCE"] = [100, 107, 100]
        await until_read(scanner, "RELIANCE")
        api.now["RELIANCE"] = [100, 107, 100, 107]
        await until_read(scanner, "RELIANCE")
        clock.now += timedelta(seconds=31)
        scanner._send_news()
        assert len(scanner.news) == 1  # once a day for each share

    asyncio.run(go())


def test_the_feed_gives_newer_prices_only_while_the_page_is_open(made):
    scanner, _, clock = made
    asyncio.run(first_round(scanner))
    row = {"key": "NSE_EQ|TCS", "price": 110}
    scanner.feed([row], clock())
    assert scanner.feed_wants() == [] and scanner.quotes()["TCS"]["price"] == 100
    scanner.awake()
    scanner.feed([row, {"key": "other", "price": 5}], clock())
    assert any(i.key == "NSE_EQ|TCS" for i in scanner.feed_wants())
    quote = scanner.quotes()["TCS"]
    assert (quote["price"], quote["high"], round(quote["change"])) == (110, 110, 10)


def test_after_the_close_nothing_is_asked_again(made):
    scanner, _, clock = made
    clock.now = market.at(TODAY, 16, 0)
    asyncio.run(first_round(scanner))
    assert scanner.snapshot(clock())["finished"]
    assert asyncio.run(scanner._step()) == 2


def test_a_mistake_never_stops_the_app(made, monkeypatch):
    scanner, _, _ = made
    scanner.awake()
    calls = []

    async def broken():
        calls.append(1)
        raise RuntimeError("a mistake")

    async def quick(_):
        if len(calls) > 2:
            raise asyncio.CancelledError

    monkeypatch.setattr(scanner, "_step", broken)
    monkeypatch.setattr(module.asyncio, "sleep", quick)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(scanner.run())
    assert len(calls) == 3 and "problem" in scanner.note


def test_the_page_answers_its_buttons(made):
    scanner, _, _ = made
    page, sent, picked = ScannerPage(scanner), [], {"symbol": None, "size": DAY}

    async def send(**message):
        sent.append(json.loads(json.dumps(message, allow_nan=False)))

    async def act(**action):
        await page._act(action, picked, send)
        return sent[-1] if sent else None

    async def go():
        await first_round(scanner)
        draft = {"name": "Low", "parts": [compare(value("price"), "below", number(105))]}
        answer = (await act(type="draft", scan=draft))["draft"]
        assert "TCS" in answer["hits"] and answer["days"]
        assert "problem" in (await act(type="draft", scan={"parts": []}))["draft"]
        state = await act(type="save", scan=draft)
        id = state["mine"][0]["id"]
        assert "TCS" in scanner.hits[id]
        assert (await act(type="alert", id=id, on=True))["alerts"] == [id]
        found_ = (await act(type="find", text="small"))["matches"]
        assert found_ == [{"symbol": "SMALLONE", "name": "SMALLONE Limited"}]
        state = await act(type="list", name="My list", symbol="SMALLONE", on=True)
        assert state["lists"] == {"My list": ["SMALLONE"]}
        assert "SMALLONE" in scanner._wanted
        report = (await act(type="past", scan=draft))["past"]
        assert report["tried"] == 1 and report["shares"] == 0  # 60 days are too few
        await act(type="pick", symbol="TCS", size=5)
        assert picked == {"symbol": "TCS", "size": 5}
        picture = scanner.picture("TCS", 5)
        assert picture["name"] == "TCS Limited" and picture["bars"]
        json.dumps(picture, allow_nan=False)
        for wrong in ({"type": "list", "symbol": "NOPE"}, {"type": "what"}):
            with pytest.raises(CollectorError):
                await act(**wrong)

    asyncio.run(go())


def test_scan_text_is_about_any_share():
    for ready in [*READY, Scan("x", (ABOVE_105,))]:
        assert "Nifty" not in ready.text()
