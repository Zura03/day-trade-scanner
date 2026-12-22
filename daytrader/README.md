# Day Trade Scanner

Finds stocks to day trade in two markets, **US small caps** and **India (NSE
F&O stocks)**. For each one it gives a setup with entry, stop, target and share
size, sends BUY and SELL alerts to your phone, tracks the shares you buy, and
re-checks every morning which of 13 strategies has been working.

> Educational tool, not financial advice. It never places orders: you trade in
> your broker app and record what you did. Day trading is risky; always use a
> stop and size for the loss.

**Contents:**
[Start](#start) ·
[Data sources](#data-sources) ·
[Every morning](#every-morning-one-command) ·
[The dashboard](#the-dashboard) ·
[Commands](#commands) ·
[How a stock becomes BUY NOW](#how-a-stock-becomes-buy-now) ·
[Setup odds](#setup-odds) ·
[News and earnings](#news-and-earnings) ·
[Strategies](#strategies) ·
[Exits and R](#exits-and-r) ·
[Your positions](#your-positions-and-when-to-sell) ·
[Daily capital and costs](#daily-capital-and-costs) ·
[Risk limits](#daily-risk-limits) ·
[Strategy switching](#strategy-switching) ·
[Edge check](#edge-check) ·
[Automation and alerts](#running-automatically-and-alerts) ·
[Phone access](#open-the-dashboard-from-your-phone) ·
[India](#india-whats-different) ·
[Configuration](#configuration) ·
[Limits to know](#limits-to-know)

## Start

```bash
./run.sh            # first run creates .venv (needs Python 3.10+), then opens http://localhost:8501
```

It works straight away on free Yahoo data. Copy `.env.example` to `.env` and
add keys for better data (next section). To have everything run by itself
every market day, see [Automation and alerts](#running-automatically-and-alerts).

## Data sources

With `data_source: auto` (the default), each market uses the best source you
have keys for:

| Market | Order of preference |
|---|---|
| US | Schwab for today, Alpaca for past days and backtests (`data_source: schwab`). `auto` means Alpaca, then Schwab, then Yahoo |
| India | Fyers (once logged in today), then Groww (once today's approval is done), then Zerodha Kite, then Yahoo NSE |

### Alpaca (US, recommended, free)

1. Sign up at <https://app.alpaca.markets>. A **paper** account is enough: no
   funding or approval needed.
2. In the Paper dashboard, open **API Keys** and press **Generate**.
3. Put the values in `.env` as `ALPACA_API_KEY_ID` and `ALPACA_API_SECRET_KEY`.

On the free plan the tool combines two Alpaca feeds:
- full-market (SIP) 1-minute bars up to 16 minutes ago, with years of history;
  the backtests use these;
- live bars from the IEX exchange for the newest minutes. IEX is a small share
  of volume, so the latest small-cap bars can be thin.

Before 9:30 ET, premarket gainers come from Yahoo. The Alpaca keys also
provide the US news feed. With a paid Algo Trader Plus plan, set
`alpaca.feed: sip` for fully real-time data.

### Schwab (US, optional)

1. At <https://developer.schwab.com>, create an app with **Market Data
   Production** and **Accounts and Trading Production** (for the trade sync),
   the lowest order limit it accepts, and the callback URL
   `https://127.0.0.1:8182`. Wait for "Ready For Use"; approval can take a few
   days.
2. Put the key and secret in `.env` as `SCHWAB_APP_KEY` and `SCHWAB_APP_SECRET`.
3. Run `./run.sh auth` and log in to Schwab in the browser that opens. Click
   through the security warning at the end quickly: the code it carries lasts
   about 30 seconds. Repeat this every 7 days.

This login can reach your account, so keep `.env` and `data/schwab_token.json`
to yourself. The tool only reads from it and never places orders.

What Schwab supplies, with `data_source: schwab`:

- **Today's quotes and minute bars.** Quotes are real-time with premarket volume,
  which Alpaca's free plan doesn't give. Schwab's bars start at 7:00 ET, not 4:00,
  so a premarket high set before 7:00 is missed, and their volume ran 4-21% below
  Alpaca's full-market bars on four stocks checked, so relative volume reads a
  little lower than in backtests. Prices matched.
- **Not the rest.** Past days, track records and market-wide backtests stay on
  Alpaca, so those results don't change. Schwab's movers list is only about 20
  stocks, so Alpaca's and Yahoo's are added to it.
- **Limits.** Calls are held to 100 a minute (of about 120 allowed), shared by the
  dashboard and monitor, and today's bars for a stock are reused for 55 seconds.
  A refusal for going too fast waits and retries.
- **If the login expires or Schwab fails**, the dashboard and monitor fall back to
  Alpaca and tell you. The monitor warns a day before expiry at its start, and
  switches back once you've run `./run.sh auth`.

### Fyers (India, free)

1. Open a Fyers account, then go to the API dashboard
   (<https://fyers.in/web/api-dashboard/user-apps>) and click **Create
   non-trading app**. Give it any name and set its redirect URL to
   `http://127.0.0.1:5011/fyers`. A non-trading app gets quotes and history
   and needs no static IP; the trading app (for placing orders) needs one, and
   this tool never places orders.
2. Put the app's **App ID** (looks like `XXXXXXXX-100`) and **App Secret** in
   `.env` as `FYERS_APP_ID` and `FYERS_SECRET_KEY`.
3. **Each trading morning between 6:30 and 9:15**, run `./run.sh today` (or
   just the login: `./run.sh --market india auth`).
   A browser opens the Fyers login; sign in yourself. The tool receives only
   a day token, never your password, PIN or TOTP. Tokens expire at 6:30 every
   morning.

The free plan allows 5 data calls a second, 50 a minute and **5,000 a day**,
and going over the per-minute limit more than 3 times blocks you for the rest
of the day. The tool keeps well inside that:

- calls are paced to 3 a second and 40 a minute, shared between the dashboard
  and the monitor;
- it stops at 4,500 calls a day (`data/india/fyers_calls.json`) and switches
  to Yahoo until the next day;
- live quotes cost 1 call per 50 stocks, but 1-minute bars cost 1 call per
  stock, so today's bars are refetched only as often as the remaining budget
  allows: with 30 candidates, about every 2 minutes. A signal can show up to
  about 2 minutes later than with an unlimited feed;
- the dashboard and the monitor share what they fetch: today's minute charts
  and live quotes (reused for 2.5 minutes) are saved to disk, and a stock one
  of them just fetched is reused by the other. Leaving the dashboard open with
  **Auto-refresh every 60 s** on adds almost nothing: measured, the monitor and
  an auto-refreshing dashboard together use about 14 calls a minute, and the
  pacing slows itself to make the budget last to the close, keeping 500 calls
  back for evening scans and backtests. Bars are final 2 minutes after the
  close, so each stock's are fetched once more and then reused. `./run.sh
  --market india today` shows the day's calls by source (live bars, history,
  daily, quotes). The first time a
  stock becomes buyable, its odds need its last 20 days of minute charts (up
  to 20 calls, once; they're kept on disk);
- don't run a second dashboard (`./run.sh`) next to the always-on one: it's
  a duplicate and shares the same budget;
- average volumes for the ~220 F&O stocks come from one Yahoo batch download
  instead of 220 Fyers calls, and backtest history before the open may not use
  more than 2,000 calls, keeping the rest for the session.

The official `fyers-apiv3` SDK isn't used: it pins old library versions that
break the Groww SDK, so the tool calls Fyers' REST API directly.

### Groww (India, about ₹499/month)

1. Subscribe to Groww's **Trading API**, then open **Groww Cloud → API Keys**.
2. Create an **API key + secret** and put them in `.env` as `GROWW_API_KEY` and
   `GROWW_API_SECRET`.
3. **Each trading morning, approve the key** on that page. The monitor picks
   up the approval within about 5 minutes and switches from Yahoo to Groww. To
   check right away, run `./run.sh --market india auth`.

Groww gives official live quotes and 1-minute history back to 2020. Its TOTP
option (`GROWW_TOTP_TOKEN` / `GROWW_TOTP_SECRET`) skips the daily approval,
but anyone with your `.env` could then trade on your account. Groww allows 150
token requests a day, so while approval is pending the tool retries at most
every 5 minutes.

### Zerodha Kite (India, alternative, ₹500/month)

1. Subscribe to the **Kite Connect** plan at <https://developers.kite.trade>.
   The free Personal plan has no market data.
2. Create an app with the redirect URL `http://127.0.0.1:5010/kite`, and put
   the key and secret in `.env` as `KITE_API_KEY` and `KITE_API_SECRET`.
3. **Each trading morning**, run `./run.sh --market india auth` and sign in to
   Zerodha yourself. The tool receives only a day token, never your password
   or TOTP.

If no broker is ready when the India monitor starts, it pushes a
reminder and uses Yahoo until you log in or approve.

### Every morning: one command

```bash
./run.sh today
```

Run it any time between 6:30 and 9:15 IST on a trading day. Fyers expires
every login at 6:30, so a login made earlier would die before the open; if
you run it between 5:15 and 6:30 it waits for 6:30 and then logs in. It then:

- opens the Fyers login in your browser (skipped if today's login is done,
  or the market is closed);
- records any Fyers trades not yet in My positions;
- starts the dashboard if it isn't running, and the India monitor if the
  market is already open and it isn't running;
- checks phone alerts are set up;
- prints today's strategy and what the switch hint says, your capital, risk
  and loss limit, any positions left open, and the dashboard links.

The US market needs nothing daily: Alpaca keys don't expire.

## The dashboard

Open `./run.sh` or http://localhost:8501. The sidebar switches between **US**
and **India**; each market keeps its own strategy, trades and settings. The
header shows whether the market is open, premarket or closed, and when it
next opens, plus the data source, active strategy and last scan time.

| Tab | What's there |
|---|---|
| **Picks** | **Buyable now** across all strategies, with odds, news and earnings. Then **Buyable today**, every setup that triggered today. Below it, your active strategy's scan table (status, gap, relative volume, levels) and a candle chart with VWAP, EMA 9, levels and the stock's latest headlines. A red banner lists positions to sell; an amber one shows when a risk limit has paused BUY alerts. |
| **My positions** | Today's limits; your open positions (HOLD or SELL NOW, P&L, current stop) with sell, edit and delete; **Record a buy**, prefilled from a current or recent setup; closed trades with realized P&L, win rate and average R. |
| **Backtest** | Run a backtest over N sessions; a summary per strategy, sorted best-first; equity curves (your active strategy and the best 3, up to 4); every trade. |
| **Switch hint** | Which strategy is working lately, and a button to apply the suggestion. |
| **Alerts** | The monitor's paper trades, the alert log and closed paper trades. |
| **Strategies** | A card per strategy with its rules and parameters. |
| **Settings** | Daily capital; risk per trade, max position, loss limit, max share price, trades per day and open positions auto-calculated from it (each can be set manually); broker; cost per trade and a broker comparison. |

Toggles in the sidebar: **Show all strategies in the scan table**, and
**Auto-refresh every 60 s**.

## Commands

Run them as `./run.sh <command>`, adding `--market india` for NSE. The
dashboard does the same things.

| Command | What it does |
|---|---|
| `scan` / `scan --all` / `scan --buyable` | Scan for your active strategy, for every strategy, or only what's buyable now (with odds, news and earnings). |
| `switch <strategy>` / `strategies` | Change or list strategies. |
| `backtest --days 30 [--strategy x] [--trades N]` | Replay recent sessions. |
| `hint [--refresh] [--apply]` | Which strategy is working lately; optionally switch. |
| `research [--days 30] [--rr 1.5,2,3]` | Edge check: targets, market-condition filters and the switch hint replayed day by day. Saved to `data/[india/]research.txt`. |
| `monitor [--once] [--session]` | Live alerts (`--session`: the daily job's mode). |
| `buy SYMBOL SHARES PRICE [--stop --target --strategy]` | Record a buy (default stop 2% below, target 2R above). |
| `positions` | Your positions: HOLD or SELL NOW and why. |
| `sync` | Record today's Schwab (US) or Fyers (India) buys and sells as positions. |
| `today` | India morning routine in one command: Fyers login (waits for 6:30 if it's earlier), trade sync, checks the dashboard, monitor and phone alerts, then shows today's plan. |
| `sell SYMBOL-or-id PRICE` | Record a sale. |
| `risk` | Today's P&L, trades and open positions against your limits. |
| `budget` | Daily capital and what it implies: risk per trade, max position, loss limit, price cap, cost per trade. |
| `auth` | Log in to Schwab (US) or Fyers / Groww / Zerodha (India). |

## How a stock becomes BUY NOW

1. **It's moving today (the universe).**
   - **US:** Alpaca's top gainers and losers plus the most-active stocks (with
     Yahoo's premarket gainers before 9:30 ET).
   - **India:** the ~220 NSE F&O stocks, ranked by % change and unusual volume.
   - **Both:** plus your watchlist and the last 3 sessions' movers.
2. **It passes the filters.**

   | | US | India |
   |---|---|---|
   | Price | $1–20 | ₹50–10,000 |
   | Move vs yesterday's close (either way) | ≥ 5% | ≥ 1.5% |
   | Volume vs 10-day average | ≥ 2× (not before the open) | ≥ 1.2× |
   | Float | ≤ 50M shares | not used |
   | Kept | top 25 | top 30 |

3. **A setup triggered.** Each strategy has a daily filter (for example, the
   gap size) and a minute-by-minute trigger, checked on **finished** minutes
   only. It sets the entry, a stop at the level that proves the setup wrong,
   and a 2R target. Setups with a stop more than 10% away are skipped, and so
   are entries after the cutoff (US 11:30 ET, India 13:00 IST).
4. **It's still buyable.** The trade is replayed from the trigger to now, with
   the same exits as the backtest. It's **BUY NOW** only while all of these
   hold:
   - the trade is still open;
   - price is above the stop;
   - price is **no more than 0.5R past the entry**;
   - it's before the cutoff.

Other statuses:
- **SETTING UP:** within 5% of the trigger.
- **triggered HH:MM [reason]:** no longer buyable, with what happened (stop,
  target, ran past entry, and so on).
- **qualifies:** passes the daily filter, but no setup yet.
- **no setup.**

**Buyable today**, under Buyable now, lists every setup that was buyable at some
point today across all strategies, newest first: when it triggered, what has
happened since, its levels, where the price sits against the entry, and when
the dashboard saw it buyable. It includes setups that triggered while the
dashboard was closed, as long as the stock is still in the latest scan.

**Buyable now**, at the top of Picks, lists every BUY NOW setup across all
strategies except those in `hide_from_buyable` (nine in the US, none in India;
your active strategy always shows), **sorted by Expected R**, with a banner naming the **best one right
now**, or saying **"Nothing worth buying right now"** when no setup's expected
R is above zero. The BUY NOW count and the monitor's BUY alerts cover your
**active strategy only**, so the banner says when the best setup isn't yours.

**Expected R** is what a setup is expected to earn per R risked if you buy at
the current price, after slippage and fees, using only what's known now
(`dtrader/ranking.py`):

- the strategy's recent results (backtest plus the monitor's paper trades,
  both net of costs) are pooled with **this stock's own track record** with
  that strategy over its last 20 sessions;
- the pool is shrunk toward zero by 20 trades of "no edge", so 5 lucky
  trades count for little and 200 trades count for a lot;
- the move already made past the entry is subtracted: if the trade is
  expected to end at entry + 0.1R and the price is already +0.3R past the
  entry, buying now is expected to lose.

The **Why this score** column shows the inputs. The [edge check](#edge-check)
tests whether the score picks better trades.

## Setup odds

Each buyable setup gets a **Verdict** with two readings behind it.

- **Reach (target / stop / neither):** from the current price, the rest of
  today is replayed 10,000 times using the stock's own 1-minute moves at the
  same time of day over its last 20 sessions, scaled to how volatile it is
  today. The replays assume **no trend**: 20 sessions can't measure one, and
  the average move per minute is mostly noise. So Reach answers "can price
  realistically get to the target, or the stop, before the time exit?"
- **Track record:** the same rule re-run on this stock's last 20 sessions: how
  often it fired, how many hit the target, and the average R.
- **Verdict:**
  - **Target out of reach** if it's 50% or more likely to still be open at the
    time exit;
  - **No track record** if the rule fired fewer than 5 times on this stock;
  - otherwise **Favourable** (average R ≥ +0.2), **Unfavourable** (≤ −0.1) or
    **Coin flip**.

The idea comes from the "Time Machine" in
[day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill). The
odds are a sanity check, not a forecast.

## News and earnings

Each buyable setup shows:
- **Earnings:** *today* (red) or *next session* (amber), when results could gap
  the stock through your stop; or *last session*, when the results are often
  the catalyst behind the move.
- **News:** the number of headlines since the previous close, and the latest
  one. A gap with fresh news tends to follow through better than one without.

The chart section lists the selected stock's recent headlines, with links, and
BUY alerts include the earnings warning and the latest headline.

Sources:
- US headlines: Alpaca's news API (with your Alpaca keys), else Yahoo RSS.
- India headlines: Google News, searched by company name.
- Earnings dates: Yahoo.

## Strategies

| Name | Idea | Entry | Stop |
|---|---|---|---|
| `gap_and_go` | 10%+ gap on a catalyst (NSE 2%) | first break of the premarket high (NSE: 5-min opening high), above VWAP | low of last 3 candles |
| `bull_flag` | first pullback on a stock up 10%+ | first candle to a new high after a 1–5 bar, light-volume pullback | pullback low |
| `orb` | opening range breakout (US 5 min, NSE 15) | break of the range high, above VWAP | range low (mid if wide) |
| `vwap_reclaim` | gapper dips under VWAP | close back above VWAP on volume | low of the dip |
| `red_to_green` | red on the day | cross back above yesterday's close | low of day |
| `oversold_bounce` | 8%+ flush, RSI < 25 | reversal candle | flush low, target VWAP |
| `vwap_bounce` | trending above VWAP, pulls back to it | long lower wick through VWAP on 1.5× volume, closes above | wick low |
| `first_hour_trend` | first hour closed 3%+ up (NSE 1.2%), above VWAP | break of a fresh 20 EMA pullback candle | low of last 3 candles |
| `stop_hunt` | dips below yesterday's low | reclaim of yesterday's low | sweep low |
| `rip_and_dip` | gapper breaks the premarket high, dips back, in the first 15 min | reclaim of the premarket high | dip low |
| `gap_down_bounce` | gap-down 15%+ (NSE 4%+) flushes to a new low | first green candle back over the 9 EMA | flush low |
| `opening_reversal` | sold off 2%+ from the open (NSE 0.8%) | first break of the last 3 candles' high, 15–35 min after the open | low of day |
| `orb_retest` | close above the 5-min range high (NSE 15), retest holds | break of the retest candle's high | retest low |

The last seven come from the r/Daytrading "strategies that actually work" post,
long side only. Not added from that post:
- short trades;
- anything needing options, Level 2 or dark-pool data;
- news-event trades (FOMC fade, earnings reversal);
- premarket and after-hours setups.

In the first backtests, none of the seven beat the leaders (US Gap & Go; India
ORB and Gap & Go). They stay in so the switch hint keeps measuring them.

Every strategy was checked for lookahead: each signal reappears identically
when the strategy only sees data up to that minute.

**Add your own:** copy a file in `dtrader/strategies/`, implement `check()`
(optionally `qualifies()` and `watch_level()`), and register it in
`dtrader/strategies/__init__.py`. The scanner, backtest, odds, hint, alerts and
dashboard pick it up automatically.

## Exits and R

**R** is the risk per share: entry minus stop. Results are in R, so +1R means
you made what you risked. The target is entry + 2R (`risk.reward_risk`).
Shares are your risk per trade divided by R, capped at 25% of the account.

All strategies, in the backtest, the paper trades and your positions, exit the
same way:
- the stop is hit (including the entry minute closing below it), or the target;
- at +1R the stop moves to the entry (breakeven);
- after +1R, a 1-minute close below the 9 EMA sells (trailing exit);
- time exit: US 15:50 ET, India 15:10 IST;
- at most 2 trades per stock per day (`exits.max_trades_per_day`).

**The target is a ceiling, not a prediction.** It's plain arithmetic (entry +
2 × risk; Oversold Bounce uses the VWAP), shown as **Max target**. Few trades
get there. In the 60-session India backtest only 4% of trades hit the target;
26% ended on the trailing exit (avg +0.80R, where nearly all the profit came
from), 31% at the 15:10 time exit (−0.15R) and 34% on the stop (−1.10R). The
dashboard shows this breakdown for your strategy under **Buyable now**, plus a
**Target hit lately** column per setup. Whether *today's* move can reach the
target is the job of the [odds](#setup-odds) verdict ("Target out of reach").

## Your positions and when to sell

Record each buy in **My positions → Record a buy** (pick a buyable setup to
prefill everything, then set your real fill price and time), or with
`./run.sh buy JSWENERGY 100 505.2 --stop 491 --target 532`.

The list includes setups that were buyable in the last hour, marked "was
buyable until HH:MM". The one you pick stays selected, with your typed values,
through refreshes.

Each position shows **HOLD** or **SELL NOW** with the reason, live P&L, R and
the current stop. It follows the exits above, and a position held overnight
is flagged.

The monitor pushes **"Sell your 100 JSWENERGY"** when an exit triggers,
for any strategy, and repeats it every 10 minutes until you record the sale. It
also sends a note when your stop moves. When you've sold, press
**Record sale**, or run `./run.sh sell JSWENERGY 512`; the trade moves to
Closed trades.

### Automatic recording from Fyers (India)

Once you've logged in to Fyers for the day, you don't need to record India
trades at all. The monitor (every minute) and the dashboard (every 30
seconds) read your Fyers tradebook and record each fill:

- **A buy** opens a position. If the stock was a buyable setup in the last 90
  minutes, its strategy, stop and target are used. Otherwise the stop is 1%
  below your price (`india.fyers.default_stop_pct`) with a 2R target, and
  the position is marked "check it", so adjust the stop in My positions.
- **Another buy** of a stock you hold from today adds to it at the average
  price. A buy you had already recorded by hand (same stock and shares, within
  10 minutes) is linked to that row instead of being added twice.
- **A sell** closes that stock's positions, oldest first, partly if you sold
  part.
- Futures and options, and sells with nothing to close (short selling), are
  ignored.

You get a phone push for each recorded trade. `./run.sh --market india sync`
does the same once from the terminal.

**Stop-loss check.** The same sync also reads your Fyers **order book** and
compares it with what you hold today. You get a **STOP** push (high priority,
once per problem) and a red banner in the dashboard when:

| Problem | What to do |
|---|---|
| You bought a stock (2+ minutes ago) and there's no pending stop-loss sell for it | Place an SL-M sell for those shares at the tool's stop, Intraday |
| The stop-loss covers fewer shares than you hold (e.g. you added to the position) | Change its quantity |
| The stop-loss trigger is below the tool's stop | Move it up, or accept losing more than planned |
| A stop-loss is still pending for a stock you no longer hold today | Cancel it, or it can sell shares you don't have (a short) |

SL-M and SL-L orders both count; delivery (CNC) stop-losses on shares you
already owned are left alone. It's read-only: the tool never places, changes
or cancels an order. Turn it off with `india.fyers.stop_check: false`. The tradebook is a user-info API with
its own 100,000-calls-a-day limit, so it doesn't use the 5,000 data calls.
Turn it off with `india.fyers.sync_trades: false`.

### Automatic recording from Schwab (US)

The same recording and stop-loss check work for the US once `./run.sh auth` is
done, with the same rules as above and these differences:

- **Stocks only.** Options, ETFs and funds are ignored. Any stock you buy at
  Schwab today is treated as a day trade, so list stocks you buy to keep under
  `schwab.ignore_symbols`.
- **Shares you already owned are left alone.** Only today's buys need a stop,
  and a stop counts as leftover only if the account holds none of that stock.
  Good-till-cancel stops and stops inside OCO and bracket orders all count.
- **The login lasts 7 days.** When it expires you get one push a day saying
  trades and stops aren't being checked, until you run `./run.sh auth`.

`./run.sh sync` does it once from the terminal. Turn it off with
`schwab.sync_trades: false` or `schwab.stop_check: false`.

Your positions are stored in `data/[india/]my_positions.json`, and closed
trades in `my_trades.jsonl`. These are separate from the monitor's paper
trades.

## Daily capital and costs

Set **one number, the amount you trade per day**, in the dashboard's
**Settings** tab. Every other money setting is **auto-calculated** from it and
shown as an editable value. Type over any of them to set it **manually**; a
manual value keeps your number when daily capital changes, and **Reset to
auto** brings back the rule. Settings are saved per market to
`data/[india/]settings.json`.

| Value | Auto rule | With ₹5,000 a day |
|---|---|---|
| Risk per trade | 1% of daily capital | ₹50 lost on a stop-out |
| Max position | 100% of daily capital | ₹5,000 in one trade |
| Daily loss limit | 3% of daily capital | ₹150, then BUY alerts pause |
| Max share price | max position ÷ 2 shares | ₹2,500 |
| Trades per day | daily loss limit ÷ risk per trade | 3 |
| Open positions | daily capital ÷ max position | 1 |

Each rule uses the final values above it: set risk per trade to ₹80 by hand
and trades per day becomes ₹150 ÷ ₹80 ≈ 2. The rule percentages themselves
(1%, 100%, 3%, 2 shares) live in `capital:` in `config.yaml`. The broker is
picked in the same tab; `./run.sh --market india budget` prints the current
values and marks each one auto or manual.

Share size is the lower of "risk per trade ÷ R" and "max position ÷ price".
Setups you couldn't buy the minimum number of shares of aren't sized, and the
backtest skips them.

**Costs:** the broker setting applies each broker's brokerage plus the NSE
statutory charges (STT, stamp duty, exchange, SEBI, IPFT, GST) to every
backtest trade at its real size. On small trades the broker matters a lot:

| Round trip | ₹2,500 trade | ₹5,000 trade | ₹25,000 trade |
|---|---|---|---|
| Groww (0.1%, ₹5 minimum per order) | ₹12.69 (0.51%) | ₹13.57 (0.27%) | ₹56.07 (0.22%) |
| Zerodha / Dhan / Fyers (0.03%) | ₹2.66 (0.11%) | ₹5.31 (0.11%) | ₹26.51 (0.11%) |

**Fee filter (India):** costs are about 0.1% of the trade value with Fyers,
so a stop 0.3% below the entry pays a third of its risk in fees before the
price moves. `india.risk.max_fee_r: 0.15` skips setups whose fees would be
more than 0.15R, which in practice means the stop must be at least about 0.7%
below the entry. In the [edge check](#edge-check) (52 sessions) the skipped
trades lost heavily (−0.76R and −0.65R per trade in the two halves) and the
kept ones much less (−0.28R, −0.02R): it cuts losses, it doesn't create an
edge. It applies to BUY NOW, alerts and the
backtest alike. A bigger daily capital doesn't change this: fees grow with the
trade size. Set `null` to turn it off.

In a 15-session India backtest at ₹5,000 a day, Groww's fees cost about 0.25R
per trade. Gap & Go fell from +0.33R with Fyers fees to +0.07R with Groww's,
and ORB went from +0.05R to −0.15R. `./run.sh --market india budget` prints
your numbers.

The US market has no `capital` section by default. It uses a $25,000 account
and $100 risk per trade, and trades are commission-free; set a daily capital
in Settings to switch the US to the same percentage-based scheme.

## Daily risk limits

Set in `risk_limits` (per market) and checked against **your recorded
positions**. India's loss limit comes from daily capital (above):

| Limit | US | India |
|---|---|---|
| `max_daily_loss`: today's realized + open P&L | $300 | auto: 3% of daily capital (₹150) |
| `max_trades_per_day`: buys recorded today | 4 | auto: loss limit ÷ risk per trade (3) |
| `max_open_positions` | 3 | auto: daily capital ÷ max position (1) |

In daily-capital mode these come from Settings and can be set manually there.

When a limit is hit:
- BUY alerts pause, and the monitor pushes "Risk limit reached" once;
- sell alerts keep working;
- the dashboard shows an amber notice and a warning in the buy form.

BUY alerts resume by themselves when the limit lifts, for example after you
close a position. `./run.sh risk` shows the status. Set a limit to 0 to turn it
off.

## Strategy switching

The **switch hint** compares each strategy's average R per trade over the last
`lookback_days` (10) finished sessions, combining backtest trades with the
monitor's paper trades, which count double. A strategy needs `min_trades` (10)
trades to be judged, and it suggests a switch when your strategy loses money
or trails the best one by `margin_r` (0.15R). If everything is negative, it
says so.

**Each morning** the daily job re-runs the backtest, pushes a "Strategy check"
with the top strategies. With `auto_switch: true` it also **switches
automatically** when the hint suggests it, pushing the reason. It's `false` in
both markets, so you switch by hand: over 90 US sessions, following the hint did
worse than staying on one strategy, and India had too few trades to judge. Set `refresh_before_session: false` to skip the morning backtest.

**The backtest universe:** with Alpaca (US) or any India source, it replays
the strongest gappers each day (up to 60 US / 40 India) from the whole market
or the F&O list. A stock counts as a gapper using only what's known at the
open: it gapped by at least the minimum move, or ran 20%+ the day before. The
backtest charges slippage per side (US 0.1%, India 0.05%, at least one tick), plus India's
broker and statutory fees at each trade's real size, and skips today until the
session has closed.

## Edge check

`./run.sh research --days 40` (or `--market india`) asks whether any of this
makes money, using only information a trader would have had at the time:

1. **Targets:** every strategy replayed with targets at 1.5R, 2R and 3R.
2. **Market conditions:** each backtest trade is tagged with what the index
   (SPY / Nifty 50) was doing just before entry: above its open, above
   yesterday's close, in a 20-day uptrend, VIX calm, plus the fee rule above.
3. **Walk-forward:** a rule only passes if the trades it keeps beat the ones
   it drops in the first 60% of sessions **and** in the rest, and the kept
   ones make money in the later part. The switch hint is replayed day by day,
   each pick made from the previous sessions only, to show what following it
   would have earned.

The backtest's saved trades (which feed the switch hint) aren't touched.

4. **Expected-R score:** each trade is scored from earlier sessions only,
   then two traders are replayed with one position at a time and the daily
   trade limit: one always takes the best-scoring setup (only if above zero),
   the other simply takes the first setup to trigger.

**Costs** are realistic: slippage is 0.1% (US) / 0.05% (India) per side but
at least one tick (`backtest.min_slippage`: 1 cent, 5 paise). A flat 0.1% made
$1–2 stocks look about 0.3R better than they are, since a 1-cent spread on a
$1.50 stock is 0.7%.

**Results on 2026-11-03** (US: 40 sessions, ~4,300 trades; India: 52
sessions from Fyers data, ~760 trades):

| | US | India |
|---|---|---|
| All strategies, every trade | −0.20R per trade | −0.49R per trade |
| Fees per trade | ~0 | 0.27R |
| Best target | no clear winner (1.5R, 2R, 3R within 0.02R) | no clear winner (within 0.03R) |
| Market-condition filters | none passed | none passed |
| Fee filter (≤ 0.15R) | not needed | cuts the loss to −0.15R per trade; now on |
| Following the switch hint day by day | about break-even (−0.4R over 142 trades) | sat out most days; −16.3R over the 22 trades it took |
| Expected-R score above zero vs below | **passes**: −0.03R / +0.04R kept vs −0.26R / −0.18R dropped | fails |
| Best-score trader vs first-setup trader | −0.01R vs −0.10R per trade (72 vs 86 trades) | +0.07R vs +0.17R (33 vs 59 trades) |

US results by share price, with the realistic costs: $1–2 −0.31R, $2–5
−0.19R, $5–10 −0.09R, $10–20 −0.19R per trade.

So: nothing here has a proven edge after realistic costs. In the US the score
does its job as a filter, steering away from the setups that lose most and
landing near break-even, but not into profit; the cheapest stocks are the
worst. In India the score doesn't help; taking the first fee-filtered setup
of the day did better on 59 trades, too few to trust. Paper trade both for
now, and rerun this every week or two: a month or two of data is a small
sample.

## Running automatically and alerts

Before sending a BUY, the monitor checks the live price again, because working
out the odds and news takes time. If the price is already at the stop or too far
past the entry, it logs why and sends nothing. If checks fail 5 times in a row,
your phone gets a "Monitor checks failing" push, and another when they recover.

```bash
./scripts/autostart.sh install         # US monitor 18:00, India 09:00 (local, Mon–Fri), dashboard always on
./scripts/autostart.sh status          # what's scheduled and running, last log lines, phone URLs
./scripts/autostart.sh run-now india   # start today's India (or us) job now
./scripts/autostart.sh uninstall
```

Change the start times with, for example,
`START_TIME=17:30 START_TIME_INDIA=08:55 ./scripts/autostart.sh install`.

Each job:
1. runs the morning strategy check;
2. monitors every minute until 5 minutes after the close;
3. skips that market's holidays and knows its early closes, using the market's
   own timezone, so US daylight saving needs no edits;
4. keeps the Mac awake (`caffeinate`).

Logs are in `data/monitor.log` and `data/india/monitor.log`.

**You don't start the app yourself.** After `install`, the dashboard is always
on (it starts when you log in to the Mac and restarts if it stops) and each
monitor starts at its time on trading days. `./run.sh` starts a dashboard by
hand, but don't run it while the always-on one is running: both use port 8501.
`./run.sh today` doesn't start a second dashboard either; it only starts the
background one if it has stopped.

**Stopping it:**

| To stop | Command | Comes back |
|---|---|---|
| Everything (dashboard + both monitors) | `./scripts/autostart.sh uninstall` | after `./scripts/autostart.sh install` |
| Today's India monitor only | `launchctl kill TERM gui/$(id -u)/com.daytrader.monitor.india` | by itself at the next start time |
| Today's US monitor only | `launchctl kill TERM gui/$(id -u)/com.daytrader.monitor` | by itself at the next start time |

The dashboard can't be stopped on its own this way: it restarts whenever it
stops, so use `uninstall`. Settings, positions, trades and your Fyers login
are kept either way.

**Battery and sleep:**

- The monitors do a little work once a minute and the dashboard idles (well
  under 1% CPU) unless a browser has it open. The real cost is staying awake:
  while a monitor runs, `caffeinate -i` stops idle sleep (the screen still
  turns off), which costs roughly a few percent of battery an hour.
- The India monitor keeps the Mac awake about 09:00 to 15:35 IST, and the US
  one about 18:00 to 02:35 IST, overnight. If you only trade one market, turn
  the other off to save the most battery.
- **Closing the lid sleeps the Mac anyway,** on battery or not, unless it's
  in clamshell mode (plugged in, with an external display and keyboard). While
  it sleeps there are no BUY/SELL alerts, no dashboard on your phone and no
  Fyers trade recording. Nothing is lost when it wakes: the monitor carries on
  with fresh prices, sends any SELL whose stop or target was hit while it
  slept, and records Fyers trades made meanwhile. BUY and SHORT signals more
  than 10 minutes old are never sent (`alerts.max_signal_age_minutes`, 0 turns
  that off), so setups from while it slept are missed; any still buyable show
  under Buyable now on the dashboard. If the Mac was asleep at a start time, that job
  runs when it wakes.
- **During market hours, keep the Mac plugged in with the lid open** (screen
  off is fine) if you want alerts while you're away from it.

**Phone alerts (ntfy):**
1. Install the free **ntfy** app.
2. Subscribe to the topic in `NTFY_TOPIC` in `.env`; keep it hard to guess.
3. Choose which alerts reach your phone with `alerts.ntfy_kinds`: BUY, SELL,
   WATCH, INFO.

**WATCH alerts carry an order plan.** From 5 minutes before the open, a "near
trigger" alert includes the buy-stop price, a limit, the estimated stop-loss and
target, and the size, so you can place the order before the break. Stop and target
can move until it triggers. VWAP Reclaim enters on a bar's close, so it gets no plan.

**SELL repeats** every 10 minutes for a position you still hold
(`alerts.sell_reminder_minutes`, 0 = once only).

Pushes for India start with `[India]`. macOS notifications and sounds also
fire on the Mac.

## Open the dashboard from your phone

The always-on dashboard is reachable from other devices only when
`DASHBOARD_PASSWORD` is set in `.env`. After you log in, the URL carries a
sign-in token valid for 30 days, so you can bookmark it. Delete
`data/dashboard_secret` to sign out every device.

- **Same Wi-Fi:** use the "Phone on same Wi-Fi" address from `autostart.sh
  status`. It's plain HTTP and the address can change.
- **Anywhere (recommended, encrypted):**
  1. Install Tailscale on the Mac and your phone, signed in to the same account.
  2. Restart the dashboard:
     `launchctl kickstart -k gui/$(id -u)/com.daytrader.dashboard`
  3. Use the "Phone anywhere (Tailscale)" address from `status`.

## India: what's different

- **Universe:** ~220 NSE F&O stocks: liquid, no fixed circuit limits, and
  intraday leverage. The list refreshes daily from NSE.
- **No premarket:** Gap & Go and Rip & Dip use the first 5 minutes' high
  instead of the premarket high.
- **Smaller moves:** thresholds are scaled for large caps (see `india:` in
  `config.yaml`).
- **Hours:** 9:15–15:30 IST, with no new entries after 13:00 and flat by
  15:10, before the brokers' intraday (MIS) square-off around 15:20.
- **Rupees:** sized from ₹5,000 of daily capital by default (₹50 risk per
  trade, stocks up to ₹2,500). Change it in Settings.
- **Separate everything:** strategy, backtest, positions and alerts live in
  `data/india/`.

## Futures

Two more markets, picked in the dashboard's Market control or with `--market`:

- **India futures** (`india_fut`): NIFTY and BANKNIFTY futures through Fyers
  (FINNIFTY and MIDCPNIFTY too, if you add them to the watchlist). Same login
  and the same 5,000-calls-a-day budget as the stock feed.
- **US futures** (`us_fut`): MES and MNQ through Schwab (ES and NQ too: the same
  charts at 10x the size). 9:30–16:00 ET only.

How it differs from stocks:

- **A fixed list, every session**, instead of a scan for movers. The backtest
  replays each one on every session.
- **The front-month contract**, rolling to the next on expiry day. India's
  contracts and lot sizes come from Fyers' public contract list; history is
  Fyers' continuous series, so it spans earlier contracts. Schwab's `/MES`
  is always the front month; its minute history reaches back only about
  30–45 days, so US backtests are thin.
- **Sized in whole lots** (contracts in the US), capped by an estimated
  margin (`futures:` in `config.yaml` - check your broker's real figure). A
  setup that needs more than your capital still shows and alerts, with why:
  "1 lot risks ₹13,000, over your ₹2,500" or "needs ~₹2 lakh margin". The
  backtest judges such setups at one lot.
- **Costs:** India futures pay 0.05% STT on the sell (Budget 2026, from
  1 April 2026), so a tight stop can cost more than it risks; setups whose
  costs are over 15% of the risk are skipped. US futures pay a commission
  and exchange fees per contract.
- **Shorts.** Every strategy also runs as a short (`orb_short`, ...): the same
  rules on the chart turned upside down around the previous close, so a
  breakout becomes a breakdown. VWAP and the EMAs flip exactly, so the exits,
  the backtest and the odds are the same code for both sides. Alerts say
  SHORT and COVER. Shorts have no track record yet: let the backtest and the
  switch hint judge them before you rely on one.
- **Monitors:** `./scripts/autostart.sh install-futures` adds an India futures
  monitor (09:00) and a US futures monitor (18:00). With no free feed to fall
  back on, each waits for your Fyers or Schwab login and asks for it once.
- **Fyers futures trades** are recorded like stock trades, in the India
  futures market: a sell with nothing to close opens a short, a buy covers it,
  and the stop check wants a BUY stop-loss over a short. Schwab futures trades
  aren't read.

**India stock futures.** The India stock scanner also shows each buyable setup
as the stock's front-month future (under Buyable now, and as a line on India
alerts): contract, futures price, basis, the levels moved by the basis, lots,
costs and margin, using the India futures market's capital. India stocks also
get the short setups; a stock can't be held short, so those are futures
trades ("futures only" on the alert). The India monitor still switches itself
only among the long strategies.

## Configuration

Everything is in `config.yaml`. The top level is the US; the `india:` section
overrides any key for NSE.

| Section | Controls |
|---|---|
| `data_source`, `alpaca`, `schwab`, `india.fyers`, `india.kite` | where data comes from |
| `universe` | price range, minimum move, relative volume, float, number of candidates, watchlist |
| `capital`, `broker` | daily capital and the rules for its auto-calculated values (manual overrides from Settings live in `data/…/settings.json`); broker for exact fees |
| `risk` | account size, risk per trade, max position %, reward:risk (derived from `capital` when set) |
| `risk_limits` | daily loss, trades per day, open positions |
| `exits` | breakeven and trailing thresholds, time exit, entry cutoff, trades per stock per day |
| `strategies` | per-strategy parameters |
| `switch_hint` | lookback, minimum trades, margin, morning refresh, auto-switch |
| `alerts` | poll interval, desktop notifications, sound, which kinds go to ntfy |
| `backtest` | slippage, universe mode, liquidity floor, stocks per day |

Keys and passwords go in `.env` (see `.env.example`). The theme is in
`.streamlit/config.toml`.

## Tests

```bash
.venv/bin/python tests/run_all.py
```

They use made-up data, can't reach the network and leave your real data alone.

## Limits to know

- **Free data.** Alpaca's free plan shows the newest minutes from IEX only,
  which can be thin on small caps. Yahoo is unofficial, reports 0 premarket
  volume, and keeps only about 30 days of 1-minute history (Groww has
  history from 2020, Fyers 100 days per request). Fyers' free plan caps data
  calls at 5,000 a day, which slows how often today's bars refresh.
- **The Mac has to be awake.** With the lid closed (outside clamshell mode)
  the monitors pause and no alerts arrive until it wakes.
- **Backtests** are a ranking of strategies over recent sessions, not a
  forecast. **Avg R** assumes a buy-stop already waiting at the trigger. **Avg R
  after alert** buys 2 minutes after the entry bar closed
  (`backtest.alert_delay_minutes`), if the setup is still buyable by then.
- **Auto-switching** can still follow noise when samples are small. Raise
  `min_trades` or `margin_r` for steadier switching.
- **Setup odds** assume no trend and use simple stop, target and time exits.
- **News for India** is a name search, so it occasionally picks up an
  unrelated story.
- **Float** comes from Yahoo (US only) and is cached for a week.
