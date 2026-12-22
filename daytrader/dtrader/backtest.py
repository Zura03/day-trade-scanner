"""Replay recent sessions bar-by-bar and score every strategy the same way.

Universe per day = stocks that gapped >= universe.min_gap_pct at the open or
ran 20%+ the day before (both knowable pre-market). With Alpaca that is found
across every listed stock; other sources fall back to symbols the tool has
seen (scan history, watchlist, today's movers), which is a biased sample.
Treat results as relative (which strategy is working *lately*), not as a
promise of future returns.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd

from .data.base import DataProvider
from .indicators import add_indicators, build_context
from .markets import US, Market, get_market
from .scanner import history_symbols
from .strategies import MAX_CHASE_R, Position, Strategy


def completed_sessions(market: Market, n: int) -> list[date]:
    """Last n sessions that have finished. Today counts only after its close;
    replaying a half-finished day would force-close open trades at whatever
    the price is now."""
    days = market.sessions_back(n + 1)
    today = market.now().date()
    if days and days[-1] == today:
        hours = market.session_hours(today)
        if hours is None or market.now() < hours[1]:
            days = days[:-1]
    return days[-n:]


def trades_csv(market: Market = US):
    return market.path("backtest_trades.csv")


def trade_costs(cfg: dict, market: Market) -> dict:
    """simulate_day's cost arguments from config: slippage per side as a % of
    price with a floor of `min_slippage` (one tick: on a $1.50 stock a 1-cent
    spread is 0.7%, far more than a flat 0.1%), the broker's fees and the
    minimum share count. Shared by the backtest and the odds track record."""
    from .costs import round_trip
    from .futures import lot_units

    bt = cfg.get("backtest") or {}
    broker = cfg.get("broker")

    def fees(value: float, units: int = 0, symbol: str | None = None):
        lot = lot_units(market, symbol) if market.futures and symbol else 0
        return round_trip(market.key, broker, value, contracts=units // lot if lot else 0, symbol=symbol)

    return {"slippage": float(bt.get("slippage_pct", 0.1)) / 100,
            "tick": float(bt.get("min_slippage", 0.01)),
            "fees": fees,
            "delay": int(bt.get("alert_delay_minutes", 2)),
            # futures are sized in whole lots already: one lot is the minimum
            "min_shares": 1 if market.futures else int((cfg.get("derived") or {}).get("min_shares", 1))}


def simulate_day(strategy: Strategy, df: pd.DataFrame, ctx, slippage: float = 0.001,
                 fees=None, min_shares: int = 1, tick: float = 0.0, delay: int = 2) -> list[Position]:
    """Replay one session. Slippage is `slippage` of the price per side, at
    least `tick`. With `fees` (value -> costs.Cost) the trade is sized in real
    shares: setups you couldn't buy `min_shares` of are skipped, and the
    broker + statutory charges are folded into the entry and exit prices.
    Each trade also gets `alert_r`: its R when bought `delay` minutes after the entry
    bar closed, as someone acting on the alert would (NaN: no longer buyable by then).
    A short replays as its long on the mirrored chart (dtrader.mirror)."""
    if getattr(strategy, "side", 1) < 0:
        from .mirror import mirror_bars, mirror_ctx, mirror_position

        pivot = ctx.prev_close
        longs = simulate_day(strategy.base, mirror_bars(df, pivot), mirror_ctx(ctx), slippage, fees, min_shares, tick, delay)
        return [mirror_position(p, pivot, strategy.name) for p in longs]
    trades: list[Position] = []
    max_trades = strategy.max_trades_per_day
    sigs = strategy.entries(df, ctx)
    if not sigs:
        return trades
    pos_of = {ts: i for i, ts in enumerate(df.index)}
    reg_last = np.flatnonzero(df["regular"].to_numpy())[-1]
    after = None
    for s in sigs:
        if len(trades) >= max_trades:
            break
        if after is not None and s.time <= after:
            continue
        i = pos_of[s.time]
        shares = strategy.position_size(s)
        if shares <= 0 and strategy.market.futures:
            shares = strategy.lot(s.symbol)  # judge the setup at one lot even when your capital can't cover it
        if fees is not None and shares < min_shares:
            continue  # unaffordable at this account size: you couldn't have taken it
        p = Position.from_signal(s, shares)
        p.entry = s.entry + max(s.entry * slippage, tick)
        p.check_entry_bar(df.iloc[i])
        j = i + 1
        while p.is_open and j <= reg_last:
            p.step(df.index[j], df.iloc[j], strategy.exits)
            j += 1
        if p.is_open:
            p._close(df.index[reg_last], df["close"].iat[reg_last], "close")
        p.alert_r = _alert_r(p, s, df, i + delay, shares, slippage, tick, fees)
        p.exit_price -= max(p.exit_price * slippage, tick)
        if fees is not None and shares > 0:
            c = fees(shares * p.entry, shares, s.symbol)
            p.entry += c.buy_side / shares
            p.exit_price -= c.sell_side / shares
        trades.append(p)
        after = p.exit_time
    return trades


def _alert_r(p: Position, s, df: pd.DataFrame, j: int, shares: int, slippage: float, tick: float, fees) -> float:
    """R of the finished trade `p` when bought at bar j's close, by the alert's own rules:
    only while the trade is open, above its stop and within MAX_CHASE_R of the entry."""
    if j >= len(df) or p.exit_time <= df.index[j]:
        return np.nan
    px = float(df["close"].iat[j])
    if px <= s.stop or px - s.entry > MAX_CHASE_R * s.risk:
        return np.nan
    paid, got = px + max(px * slippage, tick), p.exit_price - max(p.exit_price * slippage, tick)
    if fees is not None and shares > 0:
        c = fees(shares * paid, shares, s.symbol)
        paid, got = paid + c.buy_side / shares, got - c.sell_side / shares
    return (got - paid) / (max(px, s.entry) - s.stop)  # sized on the entry or worse, as the alert is


def _mover_days(d: pd.DataFrame, sessions: list[date], u: dict, min_avg_vol: float) -> list[tuple[date, float]]:
    """Days this stock was in play, using only what is known at the open:
    it gapped >= min_gap_pct, or ran 20%+ the day before (day-2 play).
    Returns (day, rank score) pairs."""
    if len(d) < 3:
        return []
    d = d.copy()
    d["prev_close"] = d["close"].shift(1)
    d["avg_vol"] = d["volume"].shift(1).rolling(10, min_periods=3).mean()
    d["gap_pct"] = (d["open"] / d["prev_close"] - 1) * 100
    d["prev_day_pct"] = (d["close"] / d["prev_close"] - 1).shift(1) * 100
    out = []
    for ts, r in d.iterrows():
        dd = ts.date()
        if dd not in sessions or np.isnan(r["prev_close"]):
            continue
        if not (u.get("min_price", 1) <= r["prev_close"] <= u.get("max_price", 20)):
            continue
        if min_avg_vol and not r["avg_vol"] >= min_avg_vol:  # NaN (no history) fails too
            continue
        gap, prev = abs(r["gap_pct"]), (r["prev_day_pct"] or 0)
        if gap >= u.get("min_gap_pct", 5) or prev >= 20:
            out.append((dd, max(gap, prev)))
    return out


def run_backtest(provider: DataProvider, cfg: dict, strategies: list[Strategy],
                 days: int = 10, symbols: list[str] | None = None, log=print,
                 save: bool = True) -> pd.DataFrame:
    """Universe modes (config backtest.universe):
      market - every listed stock that gapped that day (needs a source that can
               list all symbols, e.g. Alpaca). No bias toward today's movers.
      seen   - only symbols the tool has seen: scan history, watchlist, movers.
    """
    u = cfg.get("universe", {})
    bt = cfg.get("backtest") or {}
    costs = trade_costs(cfg, provider.market)
    max_per_day = int(bt.get("max_symbols_per_day", 60))
    sessions = completed_sessions(provider.market, days)

    universe = None
    if provider.market.futures:  # a fixed list, traded every session: no gapper search
        symbols = symbols or provider.all_symbols()
    elif symbols is None and bt.get("universe", "market") == "market":
        universe = provider.all_symbols()
    if universe:
        min_avg_vol = float(bt.get("min_avg_volume", 100_000))
        log(f"Scanning daily bars of {len(universe)} listed stocks for gappers...")
        dailies = provider.daily_many(universe, days=days + 25)
    else:
        min_avg_vol = 0.0
        if symbols is None:
            symbols = sorted(set(history_symbols(days=days + 5, market=provider.market))
                             | {s.upper() for s in u.get("watchlist") or []})
            try:
                symbols = sorted(set(symbols) | set(provider.movers(limit=60)))
            except Exception:
                pass
        dailies = provider.daily_many(symbols, days=days + 25)

    # day -> [(symbol, rank)], keep the strongest movers per day
    by_day: dict[date, list[tuple[str, float]]] = {}
    for sym, d in dailies.items():
        days_in_play = [(dd, 0.0) for dd in sessions] if provider.market.futures \
            else _mover_days(d, sessions, u, min_avg_vol)
        for dd, score in days_in_play:
            by_day.setdefault(dd, []).append((sym, score))
    plan = {dd: [s for s, _ in sorted(v, key=lambda x: -x[1])[:max_per_day]] for dd, v in by_day.items()}
    total = sum(len(v) for v in plan.values())
    what = "symbol-days" if provider.market.futures else "gapper-days"
    log(f"Backtesting {len(strategies)} strategies on {total} {what} over {len(sessions)} sessions")

    rows = []
    for n, dd in enumerate(sorted(plan), 1):
        try:
            bars_by_sym = provider.intraday_many(plan[dd], dd)
        except Exception as e:
            log(f"  {dd}: {e}")
            continue
        for sym in plan[dd]:
            bars = bars_by_sym.get(sym)
            if bars is None or not len(bars):
                continue
            d = dailies[sym]
            prior = d[d.index.date < dd]
            if not len(prior):
                continue
            ctx = build_context(sym, dd, bars, float(prior["close"].iloc[-1]),
                                float(prior["volume"].tail(10).mean()), market=provider.market,
                                premarket_volume_known=provider.premarket_volume_known,
                                prev_high=float(prior["high"].iloc[-1]), prev_low=float(prior["low"].iloc[-1]))
            df = add_indicators(bars, provider.market)
            if not df["regular"].any():
                continue
            for st in strategies:
                for p in simulate_day(st, df, ctx, **costs):
                    rows.append({
                        "day": dd, "symbol": sym, "strategy": st.name,
                        "entry_time": p.entry_time, "entry": round(p.entry, 4),
                        "stop": round(p.initial_stop, 4), "target": round(p.target, 4),
                        "exit_time": p.exit_time, "exit": round(p.exit_price, 4),
                        "reason": p.exit_reason, "r": round(p.r_multiple, 3),
                        "r_alert": round(p.alert_r, 3),
                        "shares": p.shares, "pnl": round(p.pnl, 2), "side": p.side,
                        "gap_pct": round(ctx.gap_pct, 1),
                    })
        log(f"  ...{n}/{len(plan)} sessions ({dd}: {len(plan[dd])} gappers)")
    trades = pd.DataFrame(rows)
    if len(trades):
        trades = trades.sort_values(["day", "entry_time"]).reset_index(drop=True)
        if save:  # research runs leave the switch hint's trades alone
            trades.to_csv(trades_csv(provider.market), index=False)
    return trades


def summarize(trades: pd.DataFrame, strategies: list[str] | None = None) -> pd.DataFrame:
    names = strategies or (sorted(trades["strategy"].unique()) if len(trades) else [])
    rows = []
    for name in names:
        t = trades[trades["strategy"] == name] if len(trades) else trades
        if not len(t):
            rows.append({"strategy": name, "trades": 0})
            continue
        r = t["r"]
        wins, losses = r[r > 0].sum(), -r[r < 0].sum()
        eq = r.cumsum()
        rows.append({
            "strategy": name,
            "trades": len(t),
            "win_rate_%": round((r > 0).mean() * 100, 1),
            "avg_R": round(r.mean(), 3),
            "total_R": round(r.sum(), 2),
            "profit_factor": round(wins / losses, 2) if losses else np.inf,
            "max_dd_R": round((eq.cummax() - eq).max(), 2),
            "pnl": round(t["pnl"].sum(), 2),
            "days_traded": t["day"].nunique(),
        })
        if "r_alert" in t:  # not in backtests saved before this was measured
            late = t["r_alert"].dropna()
            rows[-1] |= {"alert_avg_R": round(late.mean(), 3) if len(late) else np.nan,
                         "still_buyable_%": round(len(late) / len(t) * 100)}
    return pd.DataFrame(rows).set_index("strategy") if rows else pd.DataFrame()


def load_last_trades(market: str | Market | None = None) -> pd.DataFrame:
    m = get_market(market)
    path = trades_csv(m)
    if path.exists():
        t = pd.read_csv(path)
        for col in ("entry_time", "exit_time"):
            t[col] = m.parse_times(t[col])
        t["day"] = pd.to_datetime(t["day"]).dt.date
        return t
    return pd.DataFrame()
