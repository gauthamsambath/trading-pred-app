# trading-pred-app

Desktop app for BankNifty intraday options. Live call and put meters show buy, hold or sell signals, backed by daily model training and backtesting on historical data.

**Built so far: the data collector (phase 1).** It records live prices from Upstox and downloads past option prices from Dhan. It only reads data and cannot place orders. The meters and the training engine come later.

## Set up on Windows

1. Download this repository into `C:\gautham\Projects\Trading-Pred-App`.
2. Create the Upstox key. Open the [Upstox Developer Apps page](https://account.upstox.com/developer/apps), choose the **Analytics** tab, then **Generate Token**. This token is free, read-only and lasts one year.
3. Double-click `scripts\setup.bat`. It installs what is needed and opens `secrets.toml` in Notepad.
4. Paste the token between the quotes after `analytics_token`, save, and close Notepad. Setup then tests the connection and shows the current Bank Nifty price.

`secrets.toml` stays on your computer because git ignores it. Never paste its contents into a chat or a web page.

## Record live prices

Double-click `scripts\record-today.bat` before 9:15 am and leave the window open. It stops by itself after the close and reports any gaps. Keep the laptop plugged in with the lid open.

To start it automatically at 8:55 am each day, right-click `scripts\record-every-day.ps1` and choose **Run with PowerShell**.

`scripts\check-today.bat` checks today's recording for gaps at any time.

What is recorded:

| Data | Detail |
|---|---|
| Nearest expiry options | 20 strikes each side of the money, calls and puts |
| Next expiry options | 5 strikes each side |
| Bank Nifty index, India VIX, nearest future | Every update |
| The 14 Bank Nifty shares | Every update |

Each option update has the price, five levels of buyers and sellers, volume, open interest, implied volatility and Greeks. If the index moves, new strikes are added and the old ones continue.

## Download option history

This needs a Dhan account with the paid Data API plan.

1. On [web.dhan.co](https://web.dhan.co), open **My Profile**, then the Trading and Data APIs section, and generate an access token. It lasts 24 hours.
2. Put the client ID and the token in `secrets.toml` under `[dhan]`.
3. Run `scripts\test-dhan.bat`. It makes a few small requests and reports how far back Bank Nifty goes and how long the full download will take.
4. If the result looks right, run `scripts\download-history.bat`. It can be stopped and run again, and it continues where it left off. If the token expires, create a new one and run it again.

The history has no buy and sell quotes, so spreads must be estimated in backtests.

## Where the data goes

Everything is in the `data` folder, as Parquet files that DuckDB and pandas can read.

| Folder | Contents |
|---|---|
| `data\live\ticks` | One file of live updates per day |
| `data\live\contracts` | That day's Bank Nifty contracts, with lot size and expiry |
| `data\live\events` | Connections, drops and reconnections |
| `data\history\options` | Dhan's data as downloaded, by distance from the money |
| `data\history\contracts` | The same prices regrouped by real strike, one file per expiry |
| `data\history\index` | One-minute Bank Nifty and India VIX |

Dhan does not send expiry dates. They are worked out from NSE's expiry-day rules and checked against the prices: an option should have almost no time value left when it expires. Expiries that fail this check are listed after the build.

## For developers

```
uv sync
uv run pytest
uv run ruff check .
```

The tests run against simulated Upstox and Dhan servers and need no account. Settings are in `config.toml`.
