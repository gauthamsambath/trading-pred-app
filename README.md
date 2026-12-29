# trading-pred-app

Desktop app for Nifty 50 and Bank Nifty intraday options. Live call and put meters show buy, hold or sell signals, backed by daily model training and backtesting on historical data.

**Built so far: the data collector, the training engine, the signal screen and a practice market.** The collector records live prices from Upstox and downloads past option prices from Dhan. The engine trains on that data every evening, backtests on days it has not seen, and decides whether a model is good enough. The screen shows wait, buy, hold or sell for a call and a put. None of them can place orders.

## Set up on Windows

1. Download this repository into `C:\gautham\Projects\Trading-Pred-App`.
2. Create the Upstox key. Open the [Upstox Developer Apps page](https://account.upstox.com/developer/apps), choose the **Analytics** tab, then **Generate Token**. This token is free, read-only and lasts one year.
3. Double-click `scripts\setup.bat`. It installs what is needed and opens `secrets.toml` in Notepad.
4. Paste the token between the quotes after `analytics_token`, save, and close Notepad. Setup then tests the connection and shows the current Nifty 50 and Bank Nifty prices.

`secrets.toml` stays on your computer because git ignores it. Never paste its contents into a chat or a web page.

## Record live prices

Double-click `scripts\record-today.bat` before 9:15 am and leave the window open. It stops by itself after the close and reports any gaps. Keep the laptop plugged in with the lid open.

To start it automatically at 8:55 am each day, right-click `scripts\record-every-day.ps1` and choose **Run with PowerShell**.

`scripts\check-today.bat` checks today's recording for gaps at any time.

Nifty 50 and Bank Nifty are recorded together. What is recorded for each:

| Data | Detail |
|---|---|
| Nearest expiry options | 20 strikes each side of the money, calls and puts |
| Next expiry options | 5 strikes each side |
| The index, India VIX, nearest future | Every update |
| The 50 Nifty shares and 14 Bank Nifty shares | Every update |

Each option update has the price, five levels of buyers and sellers, volume, open interest, implied volatility and Greeks. If the index moves, new strikes are added and the old ones continue. On a Nifty 50 expiry day, both expiries get 20 strikes, because the app will trade the following week's contract that day.

What differs between the two indexes is in `src\collector\indexes.py`: keys, strike steps, expiry rules, shares, and proposed stops and targets. The training engine and the signal screen still use Bank Nifty only.

## Practice without an Upstox account

The practice market is a stand-in for Upstox that runs on your own computer. It sends live prices in the same format as Upstox, but every price is invented. It is open at any hour.

1. Double-click `scripts\practice-market.bat` and leave the window open. A page opens with the current prices and buttons to make the market calm, wild, rising or falling, to make it jump, or to cut the connection.
2. Double-click `scripts\practice-record.bat` to record it, just like a real day.

The environment variable `UPSTOX_SOURCE` chooses where prices come from:

| Value | Prices |
|---|---|
| `real`, or not set | Upstox, with your token |
| `mock` | The practice market |

`practice-record.bat` sets it for its own window only, so `record-today.bat` always uses real Upstox unless you set the variable for all of Windows. Practice recordings go to `data\mock\live`, which the training engine never reads. Your real token is never sent to the practice market.

What is realistic: contract names, lot size, expiry days, share keys, the message format, the limit of two connections, and options that follow the index, volatility and time. What is not: the price level, and any pattern you think you see. The moves are random, so profit in practice says nothing about real trading. It does not know NSE holidays or imitate the closing auction, and it takes no orders.

## Download option history

This needs a Dhan account with the paid Data API plan.

1. On [web.dhan.co](https://web.dhan.co), open **My Profile**, then the Trading and Data APIs section, and generate an access token. It lasts 24 hours.
2. Put the client ID and the token in `secrets.toml` under `[dhan]`.
3. Run `scripts\test-dhan.bat`. It makes a few small requests and reports how far back each index goes and how long the full download will take.
4. If the result looks right, run `scripts\download-history.bat`. It can be stopped and run again, and it continues where it left off. If the token expires, create a new one and run it again.

The history has no buy and sell quotes, so spreads must be estimated in backtests.

## Where the data goes

Everything is in the `data` folder, as Parquet files that DuckDB and pandas can read.

| Folder | Contents |
|---|---|
| `data\live\ticks` | One file of live updates per day |
| `data\live\contracts` | That day's contracts of both indexes, with lot size and expiry |
| `data\live\events` | Connections, drops and reconnections |
| `data\mock\live` | Practice recordings with invented prices, in the same layout |
| `data\history\options` | Dhan's data as downloaded, by distance from the money, with a folder for each index |
| `data\history\contracts` | The same prices regrouped by real strike, with a folder for each index and one file per expiry |
| `data\history\index` | One-minute Nifty 50, Bank Nifty and India VIX from Dhan |
| `data\history\upstox_index` | The same from Upstox, which is free |
| `data\engine` | Training results, models and reports, kept apart for real and estimated data |

Dhan does not send expiry dates. They are worked out from NSE's expiry-day rules and checked against the prices: an option should have almost no time value left when it expires. Expiries that fail this check are listed after the build.

## Train and backtest

Double-click `scripts\train-now.bat`. It fetches index prices, trains, tests and opens a one-page report. The first run trains on every past month and takes a while. Later runs only work on what is new. Nifty 50 and Bank Nifty are trained one after the other, each on its own prices, with its own report. To train only one, run `uv run --extra engine engine train --index NIFTY`.

To run it by itself at 4:15 pm each day, right-click `scripts\train-every-evening.ps1` and choose **Run with PowerShell**.

The engine picks the best data it has:

| Data | When | What the result means |
|---|---|---|
| Estimated | Until 312 days of option prices are stored | Real index and India VIX prices from Upstox (free, from 2022, no token needed), with option prices worked out by formula. Shows whether direction was predictable. No model can go live from this. |
| Real | After the Dhan download | Real option prices. Only these can put a model on the meters. |

### What it does

1. For each minute from 9:30 am to 2:30 pm, it works out what buying a call or put would have made. It picks the first in-the-money strike up to a price limit (₹275 a unit for Nifty 50, ₹600 for Bank Nifty), or else the nearest cheaper strike with a delta of at least 0.45. This includes all charges, slippage, one minute for you to act, the stop, the target and the 3:10 pm exit.
2. It trains three methods on past days only, then tests each on the next month, and repeats this through the whole history.
3. It replays those unseen days with the daily loss rules: 55% confidence to trade, more after losses, half size at 5% down, and a stop at 10%.
4. It learns when holding is no longer worth its risk, and would show SELL before the stop or target. This is switched on only if it clearly improves trades on unseen days. The report says whether it did.
5. A method must pass every check in the report: profit after costs, profit with slippage doubled, better than simple rules, at least 200 trades, several market conditions, a 95% chance that it is skill and not luck, and honest confidence.
6. A model that passes is frozen and judged on at least 20 new trading days. Only then is it marked live. A live model that loses money over 40 signals is switched off.

If nothing passes, the meters should stay neutral.

### What it does not do yet

- **Heavyweight shares, order book and event days:** these are not used, because the history does not contain them. The recorder is saving the shares and order book for later.
- **Estimated prices are too smooth:** real options can move before the index does, and volatility is assumed: India VIX for Nifty 50, and 1.2 times that for Bank Nifty. Treat good estimated results with suspicion.

Trades that your capital cannot pay for are left out of the backtest. An option is paid for in full, so ₹20,000 buys one lot of Nifty 50 only when the premium is ₹307 or less, and one lot of Bank Nifty up to ₹666.

Your capital and lots are in `config.toml` under `[engine]`. The target, stop and price limit are under `[engine.NIFTY]` and `[engine.BANKNIFTY]`. On a Nifty 50 expiry day the engine uses the following week's options. Changing the target, stop, slippage or delay starts the training again.

## The signal screen

Double-click `scripts\practice-app.bat` to try it on simulated prices at any hour. `scripts\open-app.bat` opens it on live Upstox prices during market hours. Closing the black window stops the app. Your trades and capital for the day are saved and come back when you open it again.

- **Bars and line:** a bar is the confidence that the trade reaches its target before its stop. The line is the confidence needed right now, and it rises as the day's losses grow. BUY shows after two finished minutes in a row above the line.
- **Buying:** the app cannot place orders. Buy at your broker, then press **I bought this call** or **I bought this put** and save the price you paid.
- **Strike:** each side shows the strike the backtest would buy: the first in-the-money one, or a cheaper one if that costs more than `max_premium`.
- **Your money:** a side stays off when one lot costs more than your capital for the day, less any losses so far.
- **Keep the laptop plugged in with the lid open.** The app keeps the screen on, but Windows can still sleep on battery or with the lid closed, and prices stop while it sleeps.
- **Holding:** the screen shows HOLD until the stop, the target or 3:10 pm. With simulated prices it also says SELL when the trend turns against you for a minute.
- **Live prices show no BUY yet.** No model has passed its tests, so both sides stay off. You can still record a trade and follow it to its stop or target.
- **Simulated signals** come from a simple trend rule in `display.practice` that has never been tested on real prices. In practice, signals can start 5 minutes after the practice market opens, instead of at 9:30 am.

Trades are kept in the `journal` folder beside the live recordings, one file per day.

## For developers

```
uv sync
uv run pytest
uv run ruff check .
```

The tests run against simulated Upstox and Dhan servers and need no account. The engine is tested on invented prices: it must find a pattern that was planted, and must refuse to trade when prices are random. `engine.features` and `engine.risk` are shared with the signal screen. Settings are in `config.toml`.

`uv run mock-upstox --help` lists the practice market's options, such as `--real-hours`, `--close-after 10` and `--seed 1`. New code should get prices through `collector.upstox.api.open_upstox(config)`, which follows `UPSTOX_SOURCE`.
