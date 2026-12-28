"""Turn simulator quotes into the protobuf messages of the Upstox V3 feed."""

from collections.abc import Iterable

from collector.upstox.proto import MarketDataFeedV3_pb2 as pb

from .simulator import Bar, Quote

MODES = {"ltpc": pb.ltpc, "option_greeks": pb.option_greeks, "full": pb.full_d5}


def feed_message(kind: int, quotes: Iterable[tuple[Quote, str]], now_ms: int) -> bytes:
    message = pb.FeedResponse(type=kind, currentTs=now_ms)
    for quote, mode in quotes:
        _fill(message.feeds[quote.contract.key], quote, mode)
    return message.SerializeToString()


def status_message(statuses: dict[str, int], now_ms: int) -> bytes:
    message = pb.FeedResponse(type=pb.market_info, currentTs=now_ms)
    for segment, status in statuses.items():
        message.marketInfo.segmentStatus[segment] = status
    return message.SerializeToString()


def _fill(feed: pb.Feed, quote: Quote, mode: str) -> None:
    feed.requestMode = MODES[mode]
    if mode == "ltpc":
        _last_trade(feed.ltpc, quote)
    elif mode == "option_greeks":
        body = feed.firstLevelWithGreeks
        _last_trade(body.ltpc, quote)
        if quote.bids or quote.asks:
            _level(body.firstDepth, quote, 0)
        _greeks(body.optionGreeks, quote)
        body.vtt, body.oi, body.iv = quote.volume, quote.open_interest, quote.iv
    elif quote.contract.kind == "INDEX":
        body = feed.fullFeed.indexFF
        _last_trade(body.ltpc, quote)
        _bars(body.marketOHLC, quote)
    else:
        body = feed.fullFeed.marketFF
        _last_trade(body.ltpc, quote)
        for level in range(max(len(quote.bids), len(quote.asks))):
            _level(body.marketLevel.bidAskQuote.add(), quote, level)
        _greeks(body.optionGreeks, quote)
        _bars(body.marketOHLC, quote)
        body.atp, body.vtt = round(quote.average_price, 2), quote.volume
        body.oi, body.iv = quote.open_interest, quote.iv
        body.tbq, body.tsq = quote.buy_quantity, quote.sell_quantity


def _last_trade(last: pb.LTPC, quote: Quote) -> None:
    last.ltp, last.ltt, last.ltq = quote.price, quote.traded_ms, quote.quantity
    last.cp = quote.previous_close


def _level(target: pb.Quote, quote: Quote, level: int) -> None:
    # Like Upstox, a side with nobody quoting is sent as zero.
    if level < len(quote.bids):
        target.bidP, target.bidQ = quote.bids[level]
    if level < len(quote.asks):
        target.askP, target.askQ = quote.asks[level]


def _greeks(target: pb.OptionGreeks, quote: Quote) -> None:
    if quote.greeks:
        for name in ("delta", "theta", "gamma", "vega", "rho"):
            setattr(target, name, round(getattr(quote.greeks, name), 6))


def _bars(target: pb.MarketOHLC, quote: Quote) -> None:
    for interval, bar in (("1d", quote.day), ("I1", quote.minute)):
        if bar:
            _bar(target.ohlc.add(), interval, bar)


def _bar(target: pb.OHLC, interval: str, bar: Bar) -> None:
    target.interval, target.ts, target.vol = interval, bar.start_ms, bar.volume
    target.open, target.high, target.low, target.close = bar.open, bar.high, bar.low, bar.close
