# trading-pred-app

Desktop app for Nifty 50 and Bank Nifty intraday options. Live call and put meters show buy, hold or sell signals, backed by daily model training and backtesting on historical data.

**Built so far: the data collector, the training engine, the signal screen, a paper trading window, a practice market and a replay of past days.** The collector records live prices from Upstox and downloads past option prices from Dhan. The engine trains on that data every evening, backtests on days it has not seen, and decides whether a model is good enough. The screen shows wait, buy, hold or sell for a call and a put. Paper trades use pretend money at live prices. Nothing here can place a real order.

To see how the parts fit together, open `docs\architecture.html` in a browser.

## Set up on Windows

1. Download this repository into `C:\gautham\Projects\Trading-Pred-App`.
2. Create the Upstox key. Open the [Upstox Developer Apps page](https://account.upstox.com/developer/apps), choose the **Analytics** tab, then **Generate Token**. This token is free, read-only and lasts one year.
3. Double-click `scripts\setup.bat`. It installs what is needed and opens `secrets.toml` in Notepad.
4. Paste the token between the quotes after `analytics_token`, save, and close Notepad. Setup then tests the connection and shows the current Nifty 50 and Bank Nifty prices.

`secrets.toml` stays on your computer because git ignores it. Never paste its contents into a chat or a web page.

## Use the app on another laptop

The code is public. Prices, recordings and paper accounts are in a private repository, because the brokers don't allow their prices to be published. Its name is under `[backup]` in `config.toml`.

**On the laptop you use now**, double-click `scripts\save-to-github.bat` after 3:55 pm. It sends only what is new or changed. It never sends `secrets.toml`, and sends nothing if the repository is public. The first time takes a while, and GitHub may ask you to sign in.

**On the new laptop:**

1. Install [Git](https://git-scm.com/download/win) with its standard choices.
2. Open Command Prompt and run `git clone https://github.com/gauthamsambath/trading-pred-app C:\gautham\Projects\Trading-Pred-App`.
3. Double-click `scripts\setup.bat` in that folder, and put your keys in `secrets.toml` as described above. Keys are never saved on GitHub.
4. Double-click `scripts\get-from-github.bat`. Sign in to GitHub when it asks. It fetches about 2 GB, then groups the option prices by contract.

To go back and forth, save on one laptop when you finish and fetch on the other before you start. Nothing is ever deleted. If a file was changed on both, both versions stay where they are and the window lists them. Record live prices on one laptop only.

The trained models are public too, in `models`, and `get-from-github.bat` puts them where the app reads them unless that laptop has its own. The paper trades in `paper-trades` are there to read; the app uses the private copy.

A full day of live recording is about 240 MB, and GitHub advises to stay under 5 GB. The window warns you in time.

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

What differs between the two indexes is in `src\collector\indexes.py`: keys, strike steps, expiry rules, shares, and proposed stops and targets.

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

## Save real option prices every day

Upstox gives real one-minute prices of options that have not expired yet, for free. After the close, `record-today.bat` saves them by itself, which takes a few minutes. If you did not record that day, double-click `scripts\save-option-prices.bat` in the evening instead. Once a contract has expired, its prices may no longer be available, so run one of them at least every few days, and always on the evening of an expiry.

It keeps the two nearest expiries of each index, plus any that expire within 16 days, up to 40 days back, for strikes near the money. The training engine uses these days as real option prices.

## Download option history

This needs a Dhan account with the paid Data API plan.

1. On [web.dhan.co](https://web.dhan.co), open **My Profile**, then the Trading and Data APIs section, and generate an access token. It lasts 24 hours.
2. Put the client ID and the token in `secrets.toml` under `[dhan]`.
3. Run `scripts\test-dhan.bat`. It makes a few small requests and reports how far back each index goes and how long the full download will take.
4. If the result looks right, run `scripts\download-history.bat`. It can be stopped and run again, and it continues where it left off. If the token expires, create a new one and run it again.

It first gets what training needs most, for both indexes and every month: strikes up to 4 from the money, and next week's contract on days that one expires. Strikes further away follow. Dhan gives two days of one strike per request, and stops answering for a while after about 10,000 requests. The download then waits and tries again every 15 minutes, so leave the window open.

The history has no buy and sell quotes, so spreads must be estimated in backtests.

## Where the data goes

Everything is in the `data` folder, as Parquet files that DuckDB and pandas can read.

| Folder | Contents |
|---|---|
| `data\live\ticks` | One file of live updates per day |
| `data\live\contracts` | That day's contracts of both indexes, with lot size and expiry |
| `data\live\events` | Connections, drops and reconnections |
| `data\live\signals` | Every minute, signal and trade from the signal screen |
| `data\live\zerodha` | Your Zerodha option trades, one file per day |
| `data\live\paper` | The paper trading account, one file per day |
| `data\live\trials` | The accounts of the rules on trial, with a folder for each rule |
| `data\mock\live` | Practice recordings with invented prices, in the same layout |
| `data\replay` | Days opened in the replay, and the pretend trades made there. Those you made by hand are in `by-hand`, for training later |
| `data\history\options` | Dhan's data as downloaded, by distance from the money, with a folder for each index |
| `data\history\contracts` | The same prices regrouped by real strike, with a folder for each index and one file per expiry |
| `data\history\upstox_contracts` | Real one-minute option prices from Upstox, in the same layout |
| `data\history\index` | One-minute Nifty 50, Bank Nifty and India VIX from Dhan |
| `data\history\upstox_index` | The same from Upstox, which is free |
| `data\engine` | Training results, models and reports, kept apart for real and estimated data |

Dhan does not send expiry dates. They are worked out from NSE's expiry-day rules and checked against the prices: an option should have almost no time value left when it expires. Expiries that fail this check are listed after the build.

## Train and backtest

Double-click `scripts\train-now.bat`. It fetches index prices, trains, tests and opens a one-page report. The first run trains on every past month and takes a while. Later runs only work on what is new. Nifty 50 and Bank Nifty are trained one after the other, each on its own prices, with its own report. To train only one, run `uv run --extra engine engine train --index NIFTY`.

After the close it also fetches the same day's index prices, so an evening's training includes that day.

To run it by itself at 4:15 pm each day, right-click `scripts\train-every-evening.ps1` and choose **Run with PowerShell**.

The engine picks the best data it has:

| Data | When | What the result means |
|---|---|---|
| Estimated | Until 312 days of option prices are stored | Real index and India VIX prices from Upstox (free, from 2022, no token needed), with option prices worked out by formula. How much options move by time of day and days to expiry is measured on real prices. Shows whether direction was predictable. No model can go live from this. |
| Real | Once 312 days of option prices are stored | Real option prices from Dhan, Upstox or your own recordings. Only days that really have prices count. Only these can put a model on the meters. |

### What it does

1. For each minute from 9:21 am to 3:25 pm, it works out what buying a call or put would have made. It picks the first in-the-money strike up to a price limit (₹275 a unit for Nifty 50, ₹600 for Bank Nifty), or else the nearest cheaper strike with a delta of at least 0.45. This includes all charges, slippage, one minute for you to act, the stop, the target and the 3:29 pm exit. The report scores the time before 9:30 am and after 2:30 pm apart from the middle of the day.
2. It trains three methods on past days only, then tests each on the next month, and repeats this through the whole history.
3. It replays those unseen days with the daily loss rules: 55% confidence to trade, more after losses, no more trades once the day is 10% down, and no limit on profit.
4. It learns when holding is no longer worth its risk, and would show SELL before the stop or target. This is switched on only if it clearly improves trades on unseen days. The report says whether it did.
5. A method must pass every check in the report: profit after costs, profit with slippage doubled, better than simple rules, growth of an account that carries each day's gain or loss into the next without ever halving, at least 200 trades, several market conditions, a 95% chance that it is skill and not luck, and honest confidence.
6. It chooses between the methods by that carried account. Each year starts with your capital, each trade buys as many whole lots as the account can pay for (at most 100), and larger orders pay more slippage. A gain can be used from the next day. The report shows what every year ended with.
7. A model that passes is frozen and judged on at least 20 new trading days. Only then is it marked live. A live model that loses money over 40 signals is switched off.

If nothing passes, the meters should stay neutral.

### Learning from your own trades

When you sell, the signal screen saves the trade with its prices and your profit or loss after charges, for Paper and for Zerodha. The evening training reads these from `data\live\journal`. Practice trades on simulated prices are never read.

- **What is learned:** what the market looked like when you bought, and whether the target came before the stop. A sale at the target or higher shows that it did. For any other sale the engine looks up what the market did, because a paper trade without a target can pass it and still end at the stop. One trade counts as much as 20 minutes of market history.
- **What is not changed:** the unseen days that judge a model. Your trades only add to what it learns, so a lucky streak cannot make a model pass.
- **Trades made by a program in a separate account** can be added as `<day>-contest.json` in the same folder and format. One counts as 5 minutes of history, and all of a day's together never for more than one of yours, because a program can buy many times in one market move. Leave out trades that aim for a few points within seconds, because the models learn about the target and the stop.
- **Zerodha trades** can only be read on the day you make them, with the signal screen open and signed in at some point after the sale.

The report has a section on your own trades, and `uv run engine status` counts them.

### What it does not do yet

- **Heavyweight shares, order book and event days:** these are not used, because the history does not contain them. The recorder is saving the shares and order book for later.
- **Estimated prices are too smooth:** real options can move before the index does, and volatility is assumed: India VIX for Nifty 50, and 1.2 times that for Bank Nifty. Treat good estimated results with suspicion.

Trades that your capital cannot pay for are left out of the backtest. An option is paid for in full, so ₹20,000 buys one lot of Nifty 50 only when the premium is ₹307 or less, and one lot of Bank Nifty up to ₹666.

Your capital and lots are in `config.toml` under `[engine]`. The target, stop and price limit are under `[engine.NIFTY]` and `[engine.BANKNIFTY]`. On a Nifty 50 expiry day the engine uses the following week's options. Changing the target, stop, slippage or delay starts the training again.

## The signal screen

Double-click `scripts\practice-app.bat` to try it on simulated prices at any hour. `scripts\open-app.bat` opens it on live Upstox prices during market hours. Closing the black window stops the app. The screens keep working while you use other tabs and windows. Your trades and capital for the day are saved and come back when you open it again.

When the market is closed, `scripts\open-app.bat` opens a page with your past trades instead, one day at a time. You can only look there, not trade. It closes by itself at 8 am, so it is never in the way of the live app.

- **Index:** choose Nifty 50 or Bank Nifty at the top left. The app opens on Nifty 50. Both are followed all the time, so changing is instant. While you hold an option the screen stays on its index. The daily loss limit counts trades in both together.
- **Bars and line:** a bar is the confidence that the trade reaches its target before its stop. The line is the confidence needed right now, and it rises as the day's losses grow. BUY shows after two finished minutes in a row above the line.
- **Strike:** each side shows the strike the backtest would buy: the first in-the-money one, or a cheaper one if that costs more than `max_premium`.
- **Paper or Zerodha:** you trade somewhere else, and the screen follows. The switch at the top picks whose trades it shows. Each has its own capital, trades and daily limits, so paper losses never count against real money. The screen starts on Paper, unless you still have a Zerodha trade open from earlier that day.
- **Paper:** trades you make in the paper trading window show here by themselves. **Sell now, on paper** sells what you hold straight from this screen, at the market price. **Buy in paper trading** brings the paper window to the front with the option picked, and you confirm there. If you pick an option in the paper window yourself, it tells you when that is not what the signal screen says to buy, and offers to switch. After each sale the pick is cleared.
- **Zerodha:** trade in the Zerodha app. Your option trades show here within a few seconds once you have [connected it](#connect-zerodha). Without that, press **I bought this call** or **I bought this put** and save the price you paid.
- **Your money:** a side stays off when one lot costs more than your capital for the day, less any losses so far.
- **Keep the laptop plugged in with the lid open.** The app keeps the screen on, but Windows can still sleep on battery or with the lid closed, and prices stop while it sleeps.
- **The whole market day:** while you follow Paper, signals run from the open until the shares stop at 3:30 pm. The trend rule needs a few minutes of prices first, so the earliest BUY is at about 9:22 am. Options trade until 3:45 pm, so you can buy in the paper window until 3:42 pm. On the day an option expires it stops at 3:30 pm, so signals and buying end at 3:27 pm. In a test of the trend rule on past Nifty 50 days, buying before 9:30 am lost money, and the screen says so on those signals. The evening training covers signals from 9:21 am to 3:25 pm. While you follow Zerodha, signals run from 9:30 am to 2:30 pm, and SELL shows at 3:10 pm.
- **Holding:** the screen shows HOLD until the stop, the target or the end of the day. With signals switched on, it also says SELL when the trend turns against you for a minute.
- **Sold at once at the stop or the target:** a paper trade is sold by the app as soon as it falls 6 points on Nifty 50, or 13 on Bank Nifty. There is no target, so a winner runs until you, a selling model or the end of the day sells it. You can add a target in `config.toml`, and then it sells at once there too. This holds for trades you bought and for automatic ones, whatever else is switched on. Only [one of your own rules](#make-your-own-rules), chosen for selling, brings its own stop and target instead. The numbers are under `[display.paper_exits]` in `config.toml`. [How this did on past days](#stop-target-and-exit-tests).
- **Profit or loss in percent:** while a paper trade is open, the band in both windows, the meter in the middle of the signal screen and the holding box show it as a percentage of the money you paid for the option, with the rupees beside it. Charges are already taken off, so it starts a little below zero. The meter also shows what the stop would cost in percent.
- **Letting winners run:** this counts only for an index without a line under `[display.paper_exits]`. With `let_winners_run_in_paper = true` in `config.toml`, paper trades have no profit target and no early SELL. They are held until the stop or the end of the day. Expect many small losses and a few large wins. In tests on past days this lost far less than the 18-point target, but no version was proven to make money. Zerodha trades keep the target.
- **Signals on live prices are untested.** No model has passed its tests yet. While you follow Paper, a simple trend rule gives signals so there is something to practise with, and the top of the screen says they are untested. While you follow Zerodha, both sides stay off. To switch the untested signals off, set `untested_signals_in_paper = false` in `config.toml`.
- **The trend rule** is in `display.practice`. In practice, too, signals can start 5 minutes after the practice market opens.

### What was recommended today

Open **Recommended today** on the signal screen to see every BUY and SELL it showed for the index on screen, and whether you acted on each one. The counts show without opening it. A trade counts when it is on the same side and was asked for while the signal was on screen, or up to two minutes after. Another strike counts too. The list is kept when you close the app, and the page for past trades shows it for earlier days.

### Choose the models

Three lists at the top of both windows choose who decides: the model that buys, the model that sells, and the stop loss. They count for the BUY and SELL on the screen, for auto mode and for the after-buy guide, on live prices and in a replay. They are for paper trades only.

| Model that buys | When it buys |
|---|---|
| Simple trend | Its confidence is at or above the line for two minutes. This is how the app starts |
| Steady, Midday, Midday trend rule | The [rules on trial](#rules-on-trial). Only their buying is used, with the stop of the screen, so results differ from their trial accounts |
| model-recommend, with a date and time | The trained buy model. The date and time are when it was trained. It buys about once a day |
| [Your own rules](#make-your-own-rules) | When all their conditions are true |
| Mixed: average of all models | When the average of all the models reaches 35% and beats the other side. The line rises after losses. 35% was picked from seven tested, so it is not proven. Your own rules are not asked |
| Strict Mixed: two must agree | When two of them want the same side within 5 minutes and none wants the other. Your own rules are not asked. Not proven to beat one model alone |

The two bars always show what the chosen model needs to buy, as a line, and how close the call and the put are to it:

| Model that buys | The bars show | The line |
|---|---|---|
| Simple trend | Its confidence | 55%, more after losses |
| Mixed | The average of the models: Simple trend's own percentage, and 100% for yes or 0% for no from the others | 35%, more after losses |
| Strict Mixed | How many models said buy in the last 5 minutes | 2 of 5 |
| A trained model | How many points its score is short of its buying mark. This is not a chance of winning | Its buying mark, in points, higher after losses. This can be below zero |
| A fixed rule, or your own | Yes or No, because it has no percentage | A yes |

With either Mixed, your own rules are not asked, and "See each model’s own view" under the bars opens a table with each model's part, what it says, and how often its past buys ended in profit.

| Model that sells after a buy | When it sells |
|---|---|
| Simple trend | The target if there is one, and what the after-buy guide says when that is on |
| Simple sell rules | Once a trade has been 20 points up, when a third of its best gain is lost. Otherwise it holds to the stop or 3:29 pm. This limits what a winner gives back. In past tests it was about 0.4 points a trade behind holding on, too close to call |
| model-after-buy, with a date and time | When the trained sell model finds holding on worse than selling. **That is rare.** In past tests it sold early in 2 of 365 trades, and the rest ran to the stop or to 3:29 pm. It is not made to take profits |
| [Your own rules](#make-your-own-rules) | By their own stop, target and other exits. These replace the numbers under `[display.paper_exits]`, and the stop and target still sell at once |
| Mixed: any one model | As soon as one of them says sell. Your own rules are not asked |

| Stop loss | What it does |
|---|---|
| Fixed points | Sells at once when the option has fallen the points under `[display.paper_exits]`: 6 on Nifty 50, 13 on Bank Nifty. This is how the app starts |
| Keep Half | Sells at once when the trade has lost half of today's profit, charges included. While there is no profit, it may lose 2% of the money in the account, ₹400 of ₹20,000. There is no target |

- **Keep Half, trade by trade:** after +₹300 the next trade may lose ₹150. If that one makes ₹150, the profit is ₹450 and the next may lose ₹225. If it loses them, ₹225 is left and the next may lose ₹112. It starts again each day. The list shows what the next trade may lose, and for an open trade the price of its stop.
- **Half can be too little to trade with.** Charges for two lots are about ₹90, so after a small profit the next trade would be sold again at once. The screen says so, and auto mode then waits. If you buy by hand, the order box warns you first, and you press Buy again if you still want it.
- **Half is not guaranteed.** The sale fills at the next price, so a fast fall can cost a little more. [How it did on past days](#stop-target-and-exit-tests).
- **Always on, whatever you choose:** the stop and the target (your choice of stop loss, a target under `[display.paper_exits]`, or of your own rule), the 10% day loss, and the sale before the close. Without a target, the simple sell rules act once a trade has been 20 points up, also when Mixed is chosen for selling. **On past days that cost most of what the big winners earned** ([numbers](#stop-target-and-exit-tests)). With model-after-buy-a or Simple trend chosen for selling, those rules are not asked.
- **What each model says now** is under the lists, and the trades and orders say who bought and who sold.
- **Only Nifty 50.** For Bank Nifty there is only the simple trend.
- **A newly trained model:** the newest one is in `models\NIFTY`. Save it as `pair.json` in `data\engine\NIFTY` in place of the old one, and move the old one out of that folder as a backup. The names in both lists then show when the new one was trained. A file from before times were kept shows a letter instead. To keep two at once, save the second as `pair-b.json`. Mixed does not ask that one, because a retrained copy would count one opinion twice. Another kind of model is added in `src\display\models.py`.
- **None of them is proven** to make money.

### Make your own rules

Double-click `scripts\my-rules.bat`, at any hour, or press **Make and test your own rule** under the two model lists of the app or the replay. No code is needed.

1. Pick one of the examples and press **Test on past years**. It uses the real Nifty 50 option prices on your computer, so download the Dhan history first. The first test gets the days ready, which takes a few minutes. After that a test takes about a second.
2. Change one thing and test again: the conditions, the time of day, or when to sell. The box above the button says the whole rule in words.
3. When a rule passes, check it on 2026. Those days are kept apart from the first test.
4. Give it a name and save it. It joins both model lists, in the live app within a few seconds. Choose it in both to trade it as it was tested. Chosen only for buying, its trades are sold at the 6-point stop and 18-point target of the app. It trades on paper only, by itself when auto mode is on.

- **Call or put:** write the conditions for the call. The put is bought when each one that points up or down is the other way round. Or make a rule for only one side.
- **Compare any two values:** under **Add a condition**, pick a value such as RSI, MACD, Supertrend, Bollinger bands or an average, and say what it must be above, below or cross. Each value has its own candles, from 1 minute to a day, and can use Heikin Ashi candles or an earlier candle (**More**). **Add + − × ÷** does maths with up to four values, from left to right. There are 55 values and 14 candlestick patterns.
- **And, or:** all conditions must be true. **Or…** on a condition makes a group of which one is enough.
- **A cross and a candlestick pattern are true for one minute only,** the minute in which their candle ends.
- **When to sell:** the stop, target and trailing stop can be in points or in percent of the price paid, and the trailing stop can wait until the trade is up by some amount. You can also add your own conditions for selling. **Sell on the opposite** copies a buying condition there, turned round.
- **Which strike:** the app's usual one, up to three strikes in or out of the money, or the one whose price is nearest to an amount you type. The first test with another strike gets the days ready once more.
- **Not there yet:** volume indicators such as VWAP (the Nifty index has no volume), open interest and Greeks as values, and Renko candles.
- **Your money rules are in the test:** ₹20,000 at the start of each year (`capital` in `config.toml`), as many lots as the money buys, everything sold at a 10% day loss, and no limit on profit. Charges and 0.25 points a side for the spread are taken off.
- **One lot of every trade** is shown too, because with all the money in each trade one lucky or unlucky day changes a whole year.
- **Your own dates:** leave **On which days** empty for the usual test, or choose a first and last day. Dates that reach into 2026 count as the second check.
- **Every trade:** under the result you find the average and biggest win and loss, the longest rows of wins and losses, and the list of all trades. Download the list for Excel, or press **Chart** to see where a trade was bought and sold on Nifty and on the option.
- **From the price chart:** **Test as a rule**, at the bottom of the large chart, opens this page with the indicators of your chart filled in.
- **It counts how many rules you test.** With enough tries a useless rule looks good by luck, so each new try asks for a steadier gain. Examples that came out of a big search on these days are held to the size of that search.
- **A saved rule never changes.** Save a change under a new name. Rules are small files in `data\engine\NIFTY\own-rules`, and removed ones go to its folder `removed`.
- **Comparisons carry on from day to day,** so a slow average is ready at 9:15. A day's candle counts from the next morning. The ready conditions in the list start new each morning.
- **The replay is close to the test, not equal.** It fills in the path inside each minute, its prices come from Upstox instead of Dhan, and its account stops at the 10% day loss.
- **No result here proves a rule.** Only days that are still to come can.

### The after-buy guide

It follows the paper option you hold and says when to sell. While a trade is open, a band stays on top of the signal screen and of the paper trading window. It says hold, exit or sell, and has a button to sell. Switch it on or off at the top of the signal screen. It starts switched on, in **Suggest only**.

- **EXIT** is a suggestion. The band turns orange, and the name of the window starts with EXIT. It shows when the trend has been against you for two finished minutes, or when there was no better price for 10 minutes, with what the option has lost since its best. It shows whichever model is chosen for selling, and it never sells by itself. After 5 minutes without a better price, the band already counts the minutes.
- **Suggest only:** SELL shows on the screen, and you press the button. The stop and the target under `[display.paper_exits]` still sell at once. With auto mode on, the sale is placed for you in either mode.
- **Full control:** it sells by itself, also what you bought by hand. It never buys, and it cannot reach Zerodha.
- **The stop only moves closer.** Once the option could have been sold for `target_points` more than you paid (18 for Nifty 50), the stop moves up to the price you paid. If the price falls back to it, the guide says SELL.
- **May still reach** and **On a good run** move with the price, the trend, the volatility and the time left. Of 277,000 moments on past Nifty 50 days, about half rose at least to the first within 30 minutes, and one in four to the second. That used estimated option prices. On the few days with real ones, it was 55 to 60% and 34 to 39%. They are not promises, and the price can fall first.
- **When the trend turns** it shows EXIT. That is not a SELL unless you tick **Also sell when the trend turns**.
- **Candles and pace** lists patterns in the index's last five-minute candles. Across those same days, none of them reliably told what the next 15 minutes brought, so they never cause a SELL.

**None of this is proven to make money.** These are the results of one lot of Nifty 50 with the screen's own BUY signals, after charges, with estimated option prices:

| When to sell | 2022 to 2024 | 2025 to 2026 |
|---|---|---|
| At the first stop or 3:10 pm (guide off) | +₹79,000 | −₹35,000 |
| Stop moves up to the price paid (the guide) | +₹61,000 | −₹26,000 |
| When the trend turns (the extra tick) | −₹63,000 | −₹1,26,000 |

Two later tests corrected for real options losing value faster than these estimates assume. One had moving the stop up behind holding (−₹2,56,000 against −₹1,77,000 over 2023 to 2026). The other, which also used the smaller gap between buyers and sellers recorded on 30 December, had it slightly ahead (+₹90,000 and −₹22,000 against +₹69,000 and −₹40,000 for the two periods above). Treat the two as equal until real option prices settle it.

The guide works in a replay too, with switches of its own. The rules are in `src\display\guide.py`.

### Stop, target and exit tests

One lot of Nifty 50 on 936 days with real option prices, 3 March 2023 to 28 December 2026, ₹20,000 fresh each day, after charges, with 0.25 points lost on each side. Every sale is at once, at the stop or the target. Results in rupees, by the model that buys:

| Stop and target | Mixed (average at 35%) | Mixed before 31 December | Simple trend | Trained model |
|---|---|---|---|---|
| 12 points, no target | +1,57,073 | +1,20,732 | +1,60,096 | +1,40,059 |
| **6 points, no target (the settings now)** | **+91,803** | **−20,274** | **−32,813** | **+1,24,704** |
| 12 points, target 18 | not tested | −4,36,433 | −2,45,681 | −76,666 |
| 6 points, target 18 | −49,439 | −6,00,381 | −3,34,032 | −68,044 |

Without a target a few large winners make all of the profit, so none of this is proven to make money. With 6 points and no target, Mixed won 12% of 456 trades. With 1 point lost on each side it made +20,565, against +1,07,225 for the 12-point stop.

**Does an option that is 6 points down come back?** Of 383 buys of Mixed held to a 12-point stop, 334 fell 6 points at some time. After that, 49% got back to the price paid before falling 12, and 50% fell 12 first. 43 of the 89 winning trades had been 6 points down.

**With the simple sell rules on top,** which Mixed asks when it is chosen for selling, 6 points and no target went from +91,803 to −4,397, because the large winners were sold early.

Seven signs for a trend that turned or stalled were tried on top of 6 and 18. Selling at every sign was about equal or worse in all of them. No better price for 10 minutes cost the least, so EXIT uses it. On top of a 12-point stop without a target, selling at every EXIT sign turned the profit into a loss. After a sign, the option was higher 10 minutes later about half of the time.

**Keep Half** on 937 days, 3 March 2023 to 29 December 2026, with as many lots as ₹20,000 buys each day and Mixed buying at 35%. Results in rupees, with 0.25 and with 1 point lost on each side:

| How winners are sold | Keep Half | 6 points | 12 points |
|---|---|---|---|
| Held to the close | +1,65,871 / +24,235 | +1,82,535 / +82,868 | +3,21,697 / +2,36,096 |
| By model-after-buy | +1,70,499 / +27,285 | +1,96,986 / +93,812 | +2,94,794 / +2,19,910 |
| By the simple sell rules | +72,091 / −67,943 | +24,400 / −67,823 | +1,53,709 / +21,636 |
| By hand at +₹300 (a stand-in) | −70,579 / −1,18,986 | −1,25,195 / −2,05,519 | −93,132 / −1,71,203 |

It did keep half: in the ₹300 row none of 140 trades after a profit broke the promise, against 127 of 296 with 6 points. But its stop is about 3 points wide with all lots, so most trades are stopped within a minute or so. With small profits taken by hand it lost less than the fixed stops, and still lost. A 12-point stop with winners held was best.

These tests buy at the app's own signals. They say nothing about moments you choose yourself.

### Trend and chart pattern

Right under the chart, the signal screen always says in words where the index has been going, and names the chart pattern in it right now. It says what the books expect next, draws the book's version, and marks the same shape on the real five-minute candles. It is there before and after a buy, whether anything is recommended or not. The switch on the section turns it on or off, and the app remembers your choice. It starts switched on.

- **Before a buy it only informs.** It says whether the pattern points up or down. It never says BUY.
- **Trend now** is what the price has done over the last 5 and 15 minutes and against today's average. It is not a forecast.

- **While a paper trade is open, a pattern against it suggests selling.** Press **Follow it** to sell on paper, or **Ignore it** to keep it quiet until the pattern changes.
- **A pattern that helps your trade suggests holding.** There is nothing to press.
- **The times beside the name** say from when to when the pattern is there on the chart: from its first turn to the candle that completed it, or to now while it is forming. The picture shades the same stretch. A break of yesterday's high or low has only one time.
- **Forming** means the price is still inside the pattern. The screen says which price would complete it.
- **It never sells by itself.** Auto mode, the after-buy guide and Mixed do not use it.
- **What it knows:** double and triple tops and bottoms, head and shoulders, triangles, rectangles, wedges, channels, flags, levels that broke or held, and breaks of yesterday's range and of the first half hour. It uses only finished candles, and a complete pattern counts for 30 minutes unless the price closes back over the broken line.

**The patterns are not proven.** Each one is shown with its own record on 1,229 past days, 2022 to 2026. Nearly all had moved the way the books say about half of the time after 30 minutes. On Nifty 50 the large head and shoulders did better, 83% of 24 cases, but on Bank Nifty it was 50% of 18, so it may be luck. In an earlier test on real option prices, selling whenever a pattern went against the trade did not beat holding.

The detector is `src\engine\patterns.py`. To measure the records again on newer days, run `uv run python -m engine.patterns`.

Trades are kept in the `journal` folder beside the live recordings, one file per day for each of Paper and Zerodha.

## The price chart

The chart at the bottom of the signal screen can also fill the screen (**Expand**, or the F key) or open in a browser tab of its own (**New tab**). Open as many tabs as you like, for example one for the index and one for the call. While any of them is open, the small chart is blurred, and it comes back by itself when the last one closes. **Show it here too** brings it back sooner. It works the same on live prices, on the practice market and in a replay.

- **What to show:** Nifty 50, Bank Nifty, India VIX, or any call or put near the money.
- **Intervals:** 1, 2, 3, 4, 5, 10, 15 and 30 minutes, 1 to 4 hours, day, week and month.
- **Styles:** candles, hollow candles, bars, line, area and Heikin Ashi, on a normal, log or percent scale.
- **Move around:** drag to go back in time, and scroll the mouse wheel to zoom. Drag the price scale to stretch it. Older prices load by themselves, back to January 2022 for minutes and about nine years for days.
- **Indicators:** moving averages, Bollinger Bands, Supertrend, VWAP, parabolic SAR, day pivots, volume, RSI, MACD, stochastic, ADX, ATR, CCI and on-balance volume, each with its own settings. An index has no volume, so VWAP and volume only work on options.
- **Drawing:** under **Draw**, above the small chart and to the left of the big one. Press **Trend line**, click where it starts, then click where it ends. There is also a ray, horizontal and vertical line, channel, Fibonacci levels, rectangle, and a measure for points and percent. Drag a drawing or its ends to move it. Right-click a drawing to remove it. Drawings and settings are kept in the browser on this computer.
- **Your trades** are marked on the index and on the option. The chart of the option you hold also shows the price you paid, the stop and the target. When many trades are close together only the newest are named. Point at a candle to read all of its trades at the top.

Past prices come from Upstox. Expired contracts, and most options in a replay, only have the day itself. A replay never shows anything after the replayed moment. The indicators are there for you to read: the signals do not use them.

The drawing is done by [KLineChart](https://github.com/klinecharts/KLineChart) 10.1.2 (Apache 2.0), which is included in `src\display\web\vendor`, so nothing is loaded from the internet. `src\display\web\indicators.js` replaces its RSI, MACD and SAR with the formulas most trading apps use.

## Connect Zerodha

This lets the signal screen read your own option trades. It uses Zerodha's official API, which is free for personal use, and only asks for the list of your orders. It never places, changes or cancels one.

Once:

1. Sign up at [developers.kite.trade](https://developers.kite.trade/signup), choose the free **Personal** plan and create an app with your Zerodha client ID.
2. As the redirect URL, enter exactly `http://127.0.0.1:8770/zerodha`.
3. Copy the API key and API secret into `secrets.toml` under `[zerodha]`. If that part is missing, copy it from `secrets.example.toml`.

Each trading day: open the app with `scripts\open-app.bat`, switch to **Zerodha** and press **Sign in to Zerodha**. You sign in on Zerodha's own page, so this app never sees your password. Zerodha ends every sign-in at 6 am.

- An order shows when it has finished filling. Charges are worked out by the app and can differ slightly from the contract note.
- Only the expiry on the screen is followed. Shares, futures, other expiries and options you sold first are counted as not shown.
- If you hold several options, one is on screen and the rest are listed. One that should be sold comes to the front.
- Trades typed in earlier that day are replaced by Zerodha's record.
- It is off on the practice market, where prices are invented.

## Paper trading

Press **Open paper trading** on the signal screen. It is a pretend trading account that starts with the capital in `config.toml`, ₹20,000, and carries its money from day to day. On live Upstox prices it works during market hours, and on the practice market at any hour.

- **Prices:** an order fills two seconds after you press the button. Buying pays the sellers' prices and selling gets the buyers' prices, using all five levels when the order is large. Zerodha's charges are taken off.
- **Orders:** market or limit. You can buy options and sell what you hold, one option at a time. It does not write options.
- **Open interest and volume:** the table shows both for every strike, in lakh units, with the change in open interest since yesterday's close. The line below it says where they are largest among all strikes with live prices. This is for you to read. It is not a signal and changes no signal. A replay does not show them.
- **End of the day:** SELL shows 3 minutes before the options stop trading, and buying stops. Anything still held is sold 1 minute before they stop: at 3:44 pm, or at 3:29 pm on their expiry day.
- **Reset** starts again with any amount you type.
- **Not the same as real trading:** your order does not move the market, never waits in a queue and is never rejected by a broker. Expect real results to be a little worse.

### Auto mode

Turn on **Auto mode** at the top of the signal screen or the paper trading window, and the app makes the paper trades for you. It is one switch, shown in both places.

- **Buys** when the [chosen model](#choose-the-models) says BUY on the index you have on screen. It buys as many lots as the money pays for, and holds one option at a time.
- **Sells** when the chosen after-buy model says SELL, or at the stop, the target, the 10% day loss or the end of the day. It also sells an option you bought yourself, and cancels a waiting limit order of yours if that is in the way.
- **Limits:** after the 10% day loss it buys nothing more that day. After smaller losses, the simple trend and the trained model ask for more before they buy.
- **Paper only.** It cannot place an order at Zerodha. It does not buy while the screen follows Zerodha, but still sells what the paper account holds.
- **The app has to be open** with the laptop awake. Auto mode does not start the app. The switch stays as you left it when you close the app. If you turn it off while holding, selling is up to you again.
- **Its signals are untested,** like all signals on live prices today. Orders it placed say so in the list of orders.
- **In a replay** it works too, so you can watch it trade a past day in a few minutes. That switch is separate from the live one and starts switched off.

### Rules on trial

At the bottom of the paper trading window, three fixed rules trade Nifty 50 by themselves, each in a paper account of its own. They run whenever the app is open on live prices, whether auto mode is on or off, and never touch your paper account. Set `trial_rules_in_paper = false` in `config.toml` to stop them.

| Rule | Buys | Sells |
|---|---|---|
| Steady rule | When Nifty has run straight for 30 minutes, in the direction of a strong 15-minute move. Otherwise, on a small dip within an hour-long move | At a 20-point stop. A dip trade is also sold when the rule points the other way |
| Midday rule | Between 11:30 am and 2:00 pm, in the direction of a very strong 15-minute move | At a 12-point stop |
| Midday trend rule | Between 11:30 am and 2:00 pm, when the trend score is 65% or more for two minutes in a row | At an 8-point stop |

- **The money is carried from day to day.** Each account starts with the money in `config.toml` and buys as many lots as it can pay for, keeping 2% back because the price can rise before the order fills.
- **A day ends at a 10% loss,** measured on the money that day opened with. What is held is sold at once and nothing more is bought until the next day. The sale takes two seconds, so the loss can end a little above 10%.
- **Profit has no cap.** Whatever is still held is sold at 3:29 pm.
- **They are not proven.** They were among the best of about 134,000 variants on days up to 30 December 2026, so good results before then say little. Only new days count, and only while their numbers stay the same. To try other numbers, add a new rule in `src/display/trial.py`.
- **In a replay** they trade the replayed day too, so you can see what they would have done.
- The training engine does not read these trades.

**Trained models** is a fourth account, shown first, when `data\engine\NIFTY\pair.json` is on the computer. It has two models trained on real option prices. The first says how many points a call or a put should earn, and buys the better one when that is enough. The second alone decides when to sell, apart from a safety stop, the 10% day loss and the close at 3:29 pm. The money rules are the same as above. The file says when it was trained and how much a trade must promise. Delete it to stop the account. **These models are not proven.** The buy model expects a small loss even at its best moments, so the mark a trade must reach is set at the best 5% of moments of the last 250 days instead of at a gain.

### Run many of your rules at once

On [the page for your own rules](#make-your-own-rules), press **Run on paper** beside a saved rule. From then on it trades by itself whenever the app is open, next to your other rules, each on a paper account of its own. Up to 20 can run. It does not matter which models are chosen in the two lists or whether auto mode is on, and your own paper account is not touched.

- **The results** are at the bottom of the paper trading window, above the rules on trial. The money rules are the same: as many lots as the money buys, the balance is carried to the next day, and a day ends at a 10% loss.
- **It buys and sells by its own conditions,** with its own strike, stop and target.
- **Stop** means that it buys nothing more. What it holds is sold by its own conditions, and then it leaves the list. Its account is kept for when you run it again.
- **In a replay** the same rules trade the replayed day, on separate accounts.

### Alerts

Under auto mode, tick what you want to hear about: **Rules trading by themselves** (on from the start) and **BUY and SELL on the signal screen**. They come as notifications of Windows, also when the app's windows are behind others. The first time, press **Allow on this computer**. One of the two windows has to be open. A signal that goes off and on again is told once in five minutes. Alerts only tell: they never buy or sell.

**On your phone:** tick **Also on my phone** and follow the three steps. Install the free app ntfy, give it the name shown on the screen, and send a test. The name is random and made on your computer. Keep it to yourself, because anyone who knows it can read along. The messages pass through ntfy's server (ntfy.sh) and have the rule, the option and the price, but not your name, the number of lots or what a trade made. Its free limit is 250 messages a day. The laptop has to be on, with the app open and connected to the internet.

### Strategies of several options

The link "Strategies of several options" in the paper window (or on the page of `scripts\my-rules.bat`)
opens a page for spreads, straddles, condors and your own mix of up to eight Nifty 50 options.

- **The graph** shows what it makes at every price of Nifty, at expiry and when closed the same day,
  with the most it can make and lose, and the Greeks of the whole strategy in rupees.
- **The test** opens one set every past day at your time and closes it the same day, at real option
  prices after charges. Days on which one of its options has no price are left out and counted.
  Before May 2026 the history has only the four strikes on each side of Nifty.
- **On paper** all options are bought and sold together, in an account of their own that starts
  with ₹3,00,000, because selling options needs far more money than buying them. A stop and a target
  look at the whole strategy. A saved one can open by itself every day, and that stops for the day
  when the account has lost 10%. Nothing is held overnight.
- **Money blocked** is an estimate: what a 9.3% move of Nifty would cost, plus 2% of what each sold
  option stands for, and 2% more on expiry day. The exchange sets the real amount every day.

The option table in the paper window has a button for the Greeks and the volatility of each strike.

### Scalping screen

The link "Scalping screen" in the paper window opens the index, a call and a put side by side in one browser tab, each with its own live chart. It trades the same paper account as the paper window, so a trade made in one place shows in the other. It works on live prices, on the practice market and in a replay.

- **Pick the strikes** with the list or the − and + buttons above each chart. **Near** goes back to the first strike in the money. The buttons 1m to 15m set the candles of all three charts.
- **At the market:** press **Buy call** or **Buy put**. It buys as many lots as the free money allows, or the number you type. **Sell all now** sells everything.
- **At the price I click:** click a chart below the price to place a buy that waits there. Once you hold that option, click above the price to place a sale that waits there. The order shows as a line on the chart. A click on the wrong side of the price, where it would fill at once, places nothing.
- **Keys** are off until you tick the box: C buys the call, P buys the put, S sells.
- The stop, the target and what you paid show as lines on the option’s chart, and the band above the charts says what the signal screen advises for the open trade.

It is for practice only. It never sends an order to Zerodha.

### Scanner and watchlists

The link "Scanner and watchlists" in the paper window opens a page with the Nifty 50 shares, the bank shares and the sector indexes. It is also there when you start only the rules page with `scripts\my-rules.bat`. It uses Upstox's public candles, which need no token.

- **Lists:** the price, today's change, the volume against its usual size, and where the price is in its year, as a table or a heatmap. Make up to 10 lists of your own and add any share on the NSE.
- **Ready-made scans:** 18 of them, such as a new 52-week high, a busy break of the 20-day high, or RSI below 30. The number beside each is how many shares fit now.
- **Your own scan:** press **Change it** on a ready-made one, or add conditions below. They are the same comparisons and candlestick patterns as in your own rules, and volume as well.
- **Alert me** tells you, in the same way as the other alerts, when a share is new in a scan. This needs the app itself, not only the rules page.
- **Check the past** shows what the 50 shares did 1, 5 and 20 trading days after the scan was true, next to buying on any day. It works for scans on day candles.
- **Test as a rule on Nifty** opens the conditions on the page for your own rules.
- **Click a share** for its chart, a count of indicators on four candle sizes, and support and resistance.

All shares together take two to three minutes the first time each day. After that one share is read every 1.5 seconds, so each is at most about two minutes old. In the app the prices themselves also follow the live feed while the page is open.

A scan says what fits its conditions, not what to buy. In the years 2019 to 2026 none of the ready-made day scans did clearly better than buying on any day. The page never buys anything.

### What is saved for training

Every minute, signal and trade goes into `data\live\signals`, one file per day with one JSON row per line. Signals you did not act on are saved too, because learning only from the trades you picked would teach the engine your choices, not the market. The training engine does not read these files yet. Practice market data goes to `data\mock\live\signals`.

| Row | Contents |
|---|---|
| `minute` | At the end of each minute: index, VIX, the rule's inputs, and for the call and the put the strike, confidence, what the screen showed, and five levels of prices |
| `signal` | The same, at the moment a side changes, such as WAIT to BUY |
| `fill` | Each paper order that filled: price, charges, when you pressed the button, what the screen showed, and whether auto mode or the after-buy guide placed it |
| `trade` | Each finished trade, paper or Zerodha: prices, result after charges, the best price it could have been sold at, and why the screen said to sell |
| `held` | Each minute of an open paper trade: the price, the best price so far, the stop, the trend, and what the after-buy guide said |
| `pattern` | Each chart pattern shown, before a buy and during a paper trade: its name, whether it pointed up or down or suggested selling or holding, the prices then, and whether you followed or ignored it |

## Replay a past day

Double-click `scripts\replay-day.bat` to trade a past market day as if it were live. It needs no account, and opens beside the live app in a window of its own.

1. Pick a date and press **Open day**, or press **Random day**. It starts at 9:15 am with a fresh paper account.
2. Press **Play** and choose a speed from 1× to 75×. At 75× the market day, 9:15 to 3:30, takes five minutes. The slider and the box beside it set any other speed, up to 300×. A slow computer may not keep up with the fastest ones. You can pause at any moment, and pick an option while paused. The order fills when you press **Play**.
3. The signals and paper trading work as on a live day, and see only what had happened up to that moment.

**Watch the models trade.** Choose them in the two lists, turn **Auto mode** on, and press **Play**. Only the models you chose trade the account on screen. You can change them at any moment, pause, or press **Sell** yourself. `scripts\watch-models.bat` does the same with the trained models already chosen, auto mode on and 75× set.

**Compare models on one day.** `replay --models mixed simple trained` starts with Mixed. When the day is over, a button plays it again with the next choice and a fresh account. The result of every round of that day stays in a table at the top.

**Only signals, and you trade.** `replay --models strict --by-hand`, or `scripts\watch-signals.bat`, starts paused with auto mode off. You place the orders in the paper window. Tick **Pause at each new signal** if you want the day to stop there; an order then fills when you press Play. The stop and target of paper trades sell at once by themselves, and whatever is left is sold just before the close. The rest of the selling is yours.

The line under the buttons says which prices are real:

| Prices | When |
|---|---|
| Real ticks and quotes | Days your own recorder saved in full |
| Real index and option prices for each minute | Nifty 50 back to January 2022, from the prices downloaded from Dhan (Bank Nifty too, where stored), and recent days, while Upstox still lists the contracts traded that day |
| Real index and India VIX, estimated options | Days without either. A day saved this way is made again once its real prices are stored |

- **Inside a minute:** one-minute prices give the open, high, low and close. The path between them, and the gap between buyers and sellers, are filled in, so do not read anything into moves of a few seconds. While you hold an option the replay looks at the price every second, so a stop is sold as soon as it is touched. The order then takes two seconds, as in the live app, so a fast fall still costs more than the stop says.
- **Expired contracts:** Upstox removes a contract from its list after it expires. A day opened before that keeps its real option prices for good. Nifty 50 contracts expire weekly, so open a day within the week if you want to keep it.
- **Lot sizes** of older days are today's, because that is what you would trade now.
- **Signals** come from the models you chose, as on live prices.
- **New days** are not fetched between 9:00 am and 3:45 pm on weekdays, so that live prices are never disturbed. Days you have opened before still work.
- **Why you traded:** after you buy or sell by hand, a row at the top offers a few reasons, such as **The move slowed down** or **App's signal**. Tapping one is optional, and neither the order nor the replay waits for it. Tap it again to take it back.
- **Training:** trades you make by hand are kept in `data\replay\by-hand`, one file for each round, with the reason and what the app was showing when you pressed. Each file also lists the signals you did not act on, when you paused and how far you played, and says whether the day was picked at random, how often you had played it before, whether you had the app open that day while the market was live, and whether its option prices are real, because knowing how a day ends makes a trade look better than it is. The training engine does not read these files yet. Trades that auto mode bought and sold are left out.
- **Were your sells good?** `scripts\my-sells.bat` compares every sell you made by hand with holding the same option to the safety stop, or to 3:29 pm, on the same prices and after charges. Only first rounds of days you did not watch live, with real option prices, count. It takes about 110 of them before a difference can show, and it says so until then. A sell model should be trained on them only if they beat holding.

## For developers

```
uv sync
uv run pytest
uv run ruff check .
```

The tests run against simulated Upstox and Dhan servers and need no account. The engine is tested on invented prices: it must find a pattern that was planted, and must refuse to trade when prices are random. `engine.features` and `engine.risk` are shared with the signal screen. Settings are in `config.toml`.

`uv run mock-upstox --help` lists the practice market's options, such as `--real-hours`, `--close-after 10` and `--seed 1`. New code should get prices through `collector.upstox.api.open_upstox(config)`, which follows `UPSTOX_SOURCE`.
