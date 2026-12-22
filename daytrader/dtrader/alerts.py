"""Live monitor: BUY alerts when the active strategy triggers, SELL alerts when
a tracked trade hits its stop/target/trailing exit.

Every BUY alert opens a *tracked* (paper) position; exits are replayed with the
same `Position.step` logic as the backtester. Closed trades go to the journal,
which feeds the strategy-switch hint. Nothing here places orders.
"""
from __future__ import annotations

import errno
import gc
import json
import os
import resource
import subprocess
import sys
import time as _time
from datetime import datetime, timedelta

import pandas as pd

import httpx

from .config import load_config, load_state, save_state, set_active_strategy
from .data.base import DataProvider
from .indicators import add_indicators
from .futures import qty_text
from .markets import US, Market, get_market
from .performance import journal_path
from .scanner import analyse, gather_candidates, refresh_bars, session_day
from .strategies import MAX_CHASE_R, Position, Strategy, get_strategy
SLOW_TICK_SECONDS = 30
MAX_SIGNAL_AGE_MIN = 10  # a BUY/SHORT older than this isn't sent (alerts.max_signal_age_minutes)
SELL_REMINDER_MIN = 10   # repeat a SELL for your own position this often (alerts.sell_reminder_minutes)
FAILURES_TO_WARN = 5  # checks failed in a row before your phone hears about it
COLORS = {"BUY": "\033[1;32m", "SELL": "\033[1;31m", "STOP": "\033[1;31m", "WATCH": "\033[1;33m",
          "INFO": "\033[1;36m", "SHORT": "\033[1;35m", "COVER": "\033[1;31m"}
NTFY_STYLE = {  # priority, emoji tag
    "BUY": ("high", "chart_with_upwards_trend"),
    "SELL": ("high", "money_with_wings"),
    "SHORT": ("high", "chart_with_downwards_trend"),   # futures: sell first...
    "COVER": ("high", "money_with_wings"),             # ...and buy back
    "STOP": ("high", "warning"),        # stop-loss order missing / leftover in Fyers
    "WATCH": ("default", "eyes"),
    "INFO": ("low", "information_source"),
}


def alerts_path(market: Market = US):
    return market.path("alerts.jsonl")


def _title(kind: str, title: str, market: Market) -> str:
    return f"{kind}: {title}" if market is US else f"[{market.name}] {kind}: {title}"


def push_ntfy(kind: str, title: str, body: str, cfg: dict) -> bool:
    """Phone push via ntfy (https://ntfy.sh). The topic name is the only
    secret, so it lives in .env as NTFY_TOPIC, not in config.yaml."""
    a = cfg.get("alerts", {})
    topic = os.environ.get("NTFY_TOPIC")
    if not topic or kind not in a.get("ntfy_kinds", ["BUY", "SELL", "SHORT", "COVER", "STOP", "WATCH", "INFO"]):
        return False
    prio, tag = NTFY_STYLE.get(kind, ("default", "bell"))
    try:
        r = httpx.post(f"{a.get('ntfy_server', 'https://ntfy.sh').rstrip('/')}/{topic}",
                       content=body.encode(), timeout=10,
                       headers={"Title": _title(kind, title, cfg.get("market", US)).encode("utf-8"),
                                "Priority": prio, "Tags": tag})
        return r.status_code == 200
    except (httpx.HTTPError, OSError):
        return False


def notify(kind: str, title: str, body: str, cfg: dict) -> None:
    a = cfg.get("alerts", {})
    m: Market = cfg.get("market", US)
    stamp = m.now().strftime("%H:%M:%S")
    tag = "" if m is US else f"[{m.name}] "
    print(f"{COLORS.get(kind, '')}[{stamp} {m.tz_label}] {tag}{kind:5} {title}\033[0m  {body}", flush=True)
    try:  # the log and desktop failing mustn't stop the phone push
        with open(alerts_path(m), "a") as f:
            f.write(json.dumps({"time": m.now().isoformat(), "kind": kind, "title": title, "body": body}) + "\n")
        if sys.platform == "darwin":
            if a.get("desktop_notifications", True):
                esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
                subprocess.run(["osascript", "-e",
                                f'display notification "{esc(body)}" with title "{esc(_title(kind, title, m))}"'],
                               capture_output=True)
            if a.get("sound", True) and kind in ("BUY", "SELL", "STOP"):
                snd = "Glass" if kind == "BUY" else "Basso"
                subprocess.Popen(["afplay", f"/System/Library/Sounds/{snd}.aiff"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        else:
            print("\a", end="", flush=True)
    except OSError as e:
        print(f"alert not saved: {e}", file=sys.stderr, flush=True)
    push_ntfy(kind, title, body, cfg)


def load_alerts(limit: int = 300, market: str | Market | None = None) -> pd.DataFrame:
    path = alerts_path(get_market(market))
    if not path.exists():
        return pd.DataFrame(columns=["time", "kind", "title", "body"])
    lines = path.read_text().splitlines()[-limit:]
    return pd.DataFrame([json.loads(l) for l in lines if l.strip()])


class Monitor:
    def __init__(self, provider: DataProvider, cfg: dict, strategy: Strategy | None = None):
        self.p = provider
        self.cfg = cfg
        self.m: Market = cfg.get("market", US)
        self.strategy = strategy or get_strategy(cfg["active_strategy"], cfg)
        self.state = load_state(self.m)
        self.state.setdefault("alerted", [])
        self.state.setdefault("positions", [])
        self.cands = []
        self.last_universe = 0.0
        self.sell_sent: dict[str, tuple[float, int]] = {}  # position id -> (last SELL sent, how many)

    # -- persistence ----------------------------------------------------
    def _save(self):
        st = load_state(self.m)  # keep fields others may have changed (active strategy)
        st["alerted"] = self.state["alerted"][-500:]
        st["positions"] = self.state["positions"]
        save_state(st, self.m)

    def _seen(self, key: str) -> bool:
        if key in self.state["alerted"]:
            return True
        self.state["alerted"].append(key)
        return False

    # -- one polling cycle ---------------------------------------------
    def tick(self) -> None:
        started = _time.time()
        # pick up a strategy switch made from the dashboard / CLI
        active = load_config(self.m).get("active_strategy")
        if active and active != self.strategy.name:
            self.strategy = get_strategy(active, self.cfg)
            notify("INFO", "Strategy switched", f"Now scanning with {self.strategy.title}", self.cfg)

        day = session_day(self.p)
        self._sync_broker()
        mine = self._evaluate_mine()
        self._risk_check(day, mine)
        if _time.time() - self.last_universe > 300 or not self.cands:
            self.cands = gather_candidates(self.p, self.cfg, day, log=lambda *_: None)
            self.last_universe = _time.time()
        else:  # refresh bars only
            for c in self.cands:
                refresh_bars(self.p, c, day)

        for c in self.cands:
            a = analyse(self.strategy, c)
            s = a["signal"]
            blocked = getattr(self, "risk", None) is not None and self.risk.blocked
            if a["status"] == "BUY NOW" and s and not blocked and not self._seen(f"buy|{s.symbol}|{s.strategy}|{s.time}"):
                self._open(s, c.last, day, c)
            elif a["status"] == "SETTING UP" and a["watch"]:
                # once before the open, and once more when an order can be placed (with its levels)
                live = self._orders_open()
                if not self._seen(f"watch|{c.symbol}|{day}|{self.strategy.name}" + ("|open" if live else "")):
                    plan = self._order_plan(c, a["watch"][0]) if live and not blocked else ""
                    notify("WATCH", f"{c.symbol} near trigger {a['watch'][0]:.2f}",
                           f"last {c.last:.2f}, {a['watch'][1]} ({self.strategy.title}){plan}", self.cfg)

        self._manage_positions(day)
        self._check_my_positions(mine)
        self._save()
        if _time.time() - started > SLOW_TICK_SECONDS:
            print(f"slow check: {_time.time() - started:.0f}s", file=sys.stderr, flush=True)

    def _orders_open(self) -> bool:
        """From 5 minutes before the open: by then the premarket high has all but settled."""
        now = self.m.now()
        return now >= datetime.combine(now.date(), self.m.open, self.m.tz) - timedelta(minutes=5)

    def _order_plan(self, c, level: float) -> str:
        """The order to place before the trigger. Buying after the alert costs more than
        the setup earns, so the levels have to reach you first."""
        try:
            s = self.strategy.watch_plan(c.bars, c.ctx, level)
            if s is None or (s.side < 0 and not self.m.futures):
                return ""
            units = self.strategy.position_size(s)
            if units <= 0:
                return ""
            px = lambda x: f"{x:.4f}" if x < 1 else f"{x:.2f}"
            size = self.strategy.size_text(s) if self.m.futures else f"{units} sh"
            kind = "buy" if s.side > 0 else "sell"
            vwap = float(c.bars["vwap"].iloc[-1]) if self.strategy.needs_vwap else float("nan")
            only = f", only while price is {'above' if s.side > 0 else 'below'} VWAP {px(vwap)}" if vwap == vwap else ""
            return (f" | Order plan: {kind}-stop {px(s.entry)}, limit {px(s.entry + s.side * MAX_CHASE_R * s.risk)}, "
                    f"stop-loss ~{px(s.stop)}, target ~{px(s.target)}, {size} (risk {self.m.currency}{s.risk * units:,.0f})"
                    f"{only}. Stop and target are estimates until it triggers; cancel at {self.strategy.last_entry:%H:%M}")
        except Exception as e:
            print(f"order plan {c.symbol}: {e}", file=sys.stderr, flush=True)
            return ""

    def _sync_broker(self) -> None:
        """Record buys/sells made at your broker and check their stop-loss
        orders (Fyers or Schwab, once logged in). Each stop problem is pushed once."""
        from . import broker_sync

        b = broker_sync.broker_for(self.cfg)
        if b is None:
            return
        try:
            msgs, issues = broker_sync.sync_and_check(self.cfg)
        except Exception as e:
            print(f"{b.label} trade sync failed: {e}", file=sys.stderr, flush=True)
            if not self._seen(f"syncfail|{self.m.now().date()}"):  # your stops are no longer being checked
                notify("INFO", f"{b.label} trade sync failed", f"Trades and stop-losses aren't being checked: {e}", self.cfg)
            return
        for msg in msgs:
            notify("INFO", f"{b.label} trade recorded", msg, self.cfg)
        for i in issues:
            if not self._seen(i.key):
                notify("STOP", i.title, i.body, self.cfg)

    def _evaluate_mine(self) -> list:
        """[(row, Advice)] for your recorded positions (read-only on the file)."""
        from .portfolio import evaluate, load_positions

        out = []
        for row in load_positions(self.m):
            try:
                out.append((row, evaluate(row, self.p, self.cfg)))
            except Exception as e:
                print(f"position check {row['symbol']}: {e}", file=sys.stderr, flush=True)
        return out

    def _risk_check(self, day, mine: list) -> None:
        """Daily risk limits: while one is hit, no BUY alerts (one push per reason per day)."""
        from .portfolio import risk_status

        try:
            self.risk = risk_status(self.m, self.p, self.cfg, advice=mine)
        except Exception as e:
            print(f"risk check: {e}", file=sys.stderr, flush=True)
            self.risk = None
            return
        for b in self.risk.breaches:
            kind = "loss" if "loss" in b else "trades" if "trades" in b else "open"
            if not self._seen(f"risk|{day}|{kind}"):
                notify("INFO", "Risk limit reached - BUY alerts paused",
                       f"{b}. Sell alerts for your positions keep working.", self.cfg)

    def _check_my_positions(self, mine: list) -> None:
        """Your real positions: push SELL when an exit triggers, INFO when the stop moves."""
        for row, adv in mine:
            for note in adv.notes:
                if not self._seen(f"mine|{row['id']}|{note}"):
                    notify("INFO", f"Your {row['symbol']}: {note}", f"stop now {adv.stop:.2f}", self.cfg)
            if adv.action == "SELL NOW" and (nth := self._sell_due(row["id"])):
                pnl = self.m.fmt_money(adv.pnl) if adv.pnl is not None else "?"
                short = int(row.get("side", 1)) < 0
                notify("COVER" if short else "SELL",
                       ("Still open: " if nth > 1 else "")
                       + f"{'Cover your short' if short else 'Sell your'} {qty_text(self.m, row['symbol'], row['shares'])} {row['symbol']}",
                       f"{adv.reason}. Last {adv.last:.2f}, {adv.r_now:+.2f}R, {pnl}. "
                       "Record the sale in the dashboard (My positions).", self.cfg)

    def _sell_due(self, pid: str) -> int:
        """Which SELL alert this is for a position (1, 2, ...), or 0 if none is due. The
        first goes out at once, then one every `sell_reminder_minutes` while it's still open."""
        now = _time.time()
        if not self._seen(f"mine-sell|{pid}"):
            self.sell_sent[pid] = (now, 1)
            return 1
        every = float(self.cfg.get("alerts", {}).get("sell_reminder_minutes", SELL_REMINDER_MIN))
        last, n = self.sell_sent.setdefault(pid, (now, 1))  # restarted since the first one: count from now
        if every <= 0 or now - last < every * 60:
            return 0
        self.sell_sent[pid] = (now, n + 1)
        return n + 1

    def _too_old(self, s) -> bool:
        """True (and logged) when the signal's bar closed too long ago to act on:
        the Mac slept mid-check, or the monitor started late. The chart the signal
        came from may be just as old. 0 turns the limit off."""
        limit = float(self.cfg.get("alerts", {}).get("max_signal_age_minutes", MAX_SIGNAL_AGE_MIN))
        if limit <= 0:
            return False
        if self.p.name == "alpaca":
            limit += 15  # its free data is always 15 minutes behind
        age = (pd.Timestamp(self.m.now()) - s.time).total_seconds() / 60 - 1
        if age <= limit:
            return False
        print(f"{s.symbol} {s.action} not sent: its {s.time:%H:%M} signal is {age:.0f} min old (limit {limit:g})",
              file=sys.stderr, flush=True)
        return True

    def _open(self, s, last: float, day, cand=None) -> None:
        if getattr(self, "risk", None) is not None and self.risk.blocked:
            return  # daily risk limit hit: no new BUY alerts (see _risk_check)
        """BUY alert + tracked position, with the backtest's rules: one open
        position per symbol, max trades per symbol per day, and a fill at the
        current price (skip if it has already run more than MAX_CHASE_R past the trigger)."""
        open_syms = {d["symbol"] for d in self.state["positions"]}
        taken = self.state.setdefault("trades_today", {})
        taken = {k: v for k, v in taken.items() if k.startswith(f"{day}|")}
        self.state["trades_today"] = taken
        tkey = f"{day}|{s.symbol}"
        if s.symbol in open_syms or taken.get(tkey, 0) >= self.strategy.max_trades_per_day:
            return
        fill = max(s.entry, last) if s.side > 0 else min(s.entry, last)
        if s.side * (fill - s.entry) > MAX_CHASE_R * s.risk:  # analyse() normally filters this already
            return
        s.entry = round(fill, 4)
        sh = self.strategy.position_size(s)
        if sh <= 0 and not self.m.futures:  # a future too big for your capital still alerts, saying why
            return
        if self._too_old(s):
            return
        started = _time.time()
        odds = ""
        if cand is not None:
            try:
                from .odds import setup_odds

                o = setup_odds(self.p, self.cfg, self.strategy, s, cand.bars, last)
                if o:
                    odds = (f" | {o.verdict}: reach T {o.p_target:.0%} / S {o.p_stop:.0%}"
                            f" / neither {o.p_open:.0%}; record {o.history_text()}")
            except Exception as e:
                print(f"odds {s.symbol}: {e}", file=sys.stderr, flush=True)
        extra = ""
        try:
            from .news import check as news_check

            ni = news_check(s.symbol, self.m)
            if ni.earnings_when in ("today", "next session"):
                extra += f" | WARNING: earnings {ni.earnings_when}"
            extra += f" | news: {ni.fresh[0].title[:80]}" if ni.fresh else " | no news today"
        except Exception as e:
            print(f"news {s.symbol}: {e}", file=sys.stderr, flush=True)
        odds += extra
        if self.cfg.get("stock_futures") and not self.m.futures:
            odds += self._as_future(s, last)
        # the odds and news above can take a while, and the price doesn't wait
        now_px = self._live_price(s.symbol)
        print(f"{s.symbol} signal {s.time:%H:%M}: odds and news took {_time.time() - started:.1f}s, "
              f"price {last} then {now_px}", file=sys.stderr, flush=True)
        if now_px is not None and (s.side * (now_px - s.stop) <= 0 or s.side * (now_px - s.entry) > MAX_CHASE_R * s.risk):
            print(f"{s.symbol} {s.action} not sent: price {now_px} left the setup (entry {s.entry}, stop {s.stop})",
                  file=sys.stderr, flush=True)
            return
        if self._too_old(s):  # last check before sending: the Mac may have slept through the work above
            return
        px = f" | last {now_px:.2f}" if now_px is not None else ""
        if self.m.futures:
            size = self.strategy.size_text(s)
        elif s.side < 0:  # a stock can't be held short: the trade is its future (line below)
            size = "futures only"
        else:
            size = f"{sh} sh"
        notify(s.action, f"{s.symbol} @ {s.entry:.2f}",
               f"stop {s.stop:.2f} / max target {s.target:.2f} / {size}"
               + ("" if size == "futures only" else f" (risk {self.m.currency}{s.risk * sh:,.0f})")
               + f" - {s.reason}{px}{odds}", self.cfg)
        self.state["positions"].append(Position.from_signal(s, sh).to_dict())
        taken[tkey] = taken.get(tkey, 0) + 1
        self._save()  # a check failing later must not lose a trade you've been told about

    def _as_future(self, s, last: float) -> str:
        """' | future: RELIANCE 23 Nov 26 FUT 1356.20, entry 1357.10 stop ..., 1 lot (500)'."""
        try:
            import pandas as pd

            from .config import load_config
            from .futures import stock_futures

            row = pd.DataFrame([{"symbol": s.symbol, "strategy": s.strategy, "side": s.side, "last": last,
                                 "entry": s.entry, "stop": s.stop, "target": s.target}])
            f = stock_futures(row, self.p, load_config("india_fut"))
            if f.empty:
                return ""
            r = f.iloc[0]
            px = f" {r['fut_last']:.2f}" if r["fut_last"] == r["fut_last"] and r["fut_last"] else ""
            return f" | future: {r['contract']}{px}, entry {r['entry']:.2f} stop {r['stop']:.2f}, {r['size']}"
        except Exception as e:
            print(f"future {s.symbol}: {e}", file=sys.stderr, flush=True)
            return ""

    def _live_price(self, symbol: str) -> float | None:
        """The price right now, or None if unknown. Alpaca's free quotes are 15
        minutes old, so they can't say the setup has gone."""
        if self.p.name == "alpaca":
            return None
        try:
            px = float(self.p.quotes([symbol]).loc[symbol, "last"])
            return px if px > 0 else None
        except Exception as e:
            print(f"live price {symbol}: {e}", file=sys.stderr, flush=True)
            return None

    def _manage_positions(self, day) -> None:
        still_open = []
        positions = list(self.state["positions"])
        for idx, d in enumerate(positions):
            p = Position.from_dict(d)
            if p.entry_time.date() != day:  # left over from a prior session: drop it
                continue
            strat = get_strategy(p.strategy, self.cfg)
            bars = next((c.bars for c in self.cands if c.symbol == p.symbol), None)
            if bars is None:
                raw = self.p.intraday(p.symbol, day)
                bars = add_indicators(raw, self.m) if len(raw) else None
            if bars is None:
                still_open.append(d)
                continue
            # replay from a fresh copy of the original trade each time
            replay = p.fresh().replay(bars, strat.exits)
            for note in replay.notes[len(p.notes):]:
                if not self._seen(f"note|{p.symbol}|{p.entry_time}|{note}"):
                    notify("INFO", f"{p.symbol}: {note.split(' ', 1)[1]}",
                           f"new stop {replay.stop:.2f}", self.cfg)
            if replay.is_open:
                still_open.append(replay.to_dict())
                continue
            pnl = replay.pnl
            if not self._seen(f"sell|{p.symbol}|{p.entry_time}"):
                notify("SELL" if replay.side > 0 else "COVER", f"{p.symbol} @ {replay.exit_price:.2f} ({replay.exit_reason})",
                       f"{replay.r_multiple:+.2f}R, {self.m.fmt_money(pnl)} on {qty_text(self.m, p.symbol, replay.shares)} "
                       f"(entry {replay.entry:.2f})", self.cfg)
            with open(journal_path(self.m), "a") as f:
                f.write(json.dumps(replay.to_dict()) + "\n")
            # persist right away so a crash can't replay this close (load_journal also dedups)
            self.state["positions"] = still_open + positions[idx + 1:]
            self._save()
        self.state["positions"] = still_open


def strategy_check(provider: DataProvider, cfg: dict, log=print) -> dict:
    """Pre-session routine: re-run the backtest over the hint's lookback,
    switch the active strategy if the hint says so (switch_hint.auto_switch),
    and push the result. Never blocks the monitor: on failure it reports and
    keeps the current strategy. Returns the (possibly updated) config."""
    from .backtest import run_backtest
    from .performance import strategy_hint
    from .strategies import LONG, REGISTRY, all_strategies, strategy_names

    m: Market = cfg.get("market", US)
    sh = cfg.get("switch_hint", {})
    try:
        t = run_backtest(provider, cfg, all_strategies(cfg), days=int(sh.get("lookback_days", 10)), log=log)
        # a stock market only switches itself among the longs: its shorts are futures trades
        h = strategy_hint(t, cfg, names=strategy_names(cfg) if m.futures else list(LONG))
    except Exception as e:
        notify("INFO", "Strategy check failed", f"Keeping {cfg['active_strategy']}: {str(e)[:150]}", cfg)
        return cfg
    tbl = h.table.dropna(subset=["expectancy_R"])
    tbl = tbl[tbl["trades"] >= int(sh.get("min_trades", 5))].sort_values("expectancy_R", ascending=False)
    top = ", ".join(f"{REGISTRY[n].title} {r['expectancy_R']:+.2f}R ({int(r['trades'])})"
                    for n, r in tbl.head(3).iterrows())
    if h.switch and h.recommended and sh.get("auto_switch"):
        old = cfg["active_strategy"]
        set_active_strategy(h.recommended, m)
        cfg = load_config(m)
        notify("INFO", f"Switched to {REGISTRY[h.recommended].title}",
               f"was {REGISTRY[old].title}. {h.message} Top: {top}", cfg)
    else:
        notify("INFO", f"Strategy check: {REGISTRY[cfg['active_strategy']].title}",
               f"{h.message} Top: {top}", cfg)
    return cfg


def session_pending(provider: DataProvider, cfg: dict) -> bool:
    """True if today is a trading day for this market and it hasn't closed yet."""
    m: Market = cfg.get("market", US)
    hours = provider.session_hours(m.now().date())
    return hours is not None and m.now() < hours[1]


def in_session(now: datetime, market: Market = US) -> bool:
    end = (datetime.combine(now.date(), market.close) + timedelta(minutes=5)).time()
    return now.weekday() < 5 and market.day_start <= now.time() <= end


def _broker_if_ready(broker: str, cfg: dict | None = None) -> DataProvider | None:
    """The broker's provider once its login/approval exists."""
    from .data import _broker_provider, get_provider

    try:
        if broker == "schwab":
            p = get_provider(cfg, "schwab")
            return p if p.name == "schwab" else None
        return _broker_provider(broker)  # Groww retries its token at most every 5 min
    except Exception:
        return None


def _broker_answers(p: DataProvider) -> bool:
    """Is the broker's feed really back? A login that's still valid says nothing about the network."""
    try:
        return len(p.quotes(["RELIANCE"])) > 0
    except Exception:
        return False


def _raise_open_file_limit(want: int = 4096) -> None:
    """launchd starts jobs with a limit of 256 open files, which a long session can reach."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < want:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want if hard == resource.RLIM_INFINITY else min(want, hard), hard))


def run_monitor(provider: DataProvider, cfg: dict, once: bool = False, session: bool = False) -> None:
    """session=True (used by the daily background job): exit right away on
    market holidays/weekends, and exit 5 minutes after today's close."""
    m: Market = cfg.get("market", US)
    poll = int(cfg.get("alerts", {}).get("poll_seconds", 60))
    close_at = None
    if session:
        hours = provider.session_hours(m.now().date())
        if hours is None:
            print(f"[{m.now():%Y-%m-%d %H:%M} {m.tz_label}] {m.name} market closed today - nothing to do.", flush=True)
            return
        close_at = hours[1] + timedelta(minutes=5)
        if m.now() >= close_at:  # e.g. Mac woke up after the close
            print(f"[{m.now():%Y-%m-%d %H:%M} {m.tz_label}] Today's {m.name} session is already over.", flush=True)
            return
    _raise_open_file_limit()
    mon = Monitor(provider, cfg)
    notify("INFO", "Monitor started",
           f"strategy={mon.strategy.title}, data={provider.name}, every {poll}s"
           + (f", until {close_at:%H:%M} {m.tz_label}" if close_at else ""), cfg)
    broker = None
    if m.key == "india" and cfg.get("data_source", "auto") == "auto":
        from .data import india_broker, india_login_hint

        broker = india_broker()
        if broker and provider.name == broker:
            broker = None  # already on the broker feed
        elif broker:
            notify("INFO", f"{broker.title()} login needed",
                   f"Using free Yahoo data until then. {india_login_hint(broker)}", cfg)
    elif m.key == "us" and cfg.get("data_source") == "schwab":
        from .data.schwab_provider import login_seconds_left

        left = login_seconds_left((cfg.get("schwab") or {}).get("token_path", "data/schwab_token.json"))
        if provider.name != "schwab":
            broker = "schwab"
            notify("INFO", "Schwab login needed", f"Using {provider.name} data until then. Run ./run.sh auth", cfg)
        elif left < 86400:
            notify("INFO", "Schwab login expires soon", f"In {left / 3600:.0f} hours. Run ./run.sh auth", cfg)
    last_broker_check = _time.time()
    recheck = 120
    broke = 0  # times the India broker's feed has failed today
    failures = 0
    failed_in_a_row = 0
    while True:
        now = m.now()
        if close_at and now >= close_at:
            notify("INFO", "Monitor finished for today",
                   f"{len(mon.state['positions'])} tracked trade(s) still open", cfg)
            return
        if broker and _time.time() - last_broker_check > recheck:
            last_broker_check = _time.time()
            bp = _broker_if_ready(broker, cfg)
            if bp is not None and (not broke or _broker_answers(bp)):
                mon.p, mon.cands = bp, []
                notify("INFO", f"Switched to {broker.title()} data", "Logged in", cfg)
                broker = None
        if once or in_session(now, m):
            try:
                mon.tick()
                if failed_in_a_row >= FAILURES_TO_WARN:
                    notify("INFO", "Monitor checks working again", f"After {failed_in_a_row} failed checks", cfg)
                failures = failed_in_a_row = 0
            except Exception as e:
                failures += 1
                failed_in_a_row += 1
                print(f"tick error: {e}", file=sys.stderr, flush=True)
                if isinstance(e, OSError) and e.errno == errno.EMFILE:
                    gc.collect()
                if failed_in_a_row == FAILURES_TO_WARN:
                    notify("INFO", "Monitor checks failing", f"{str(e)[:120]}. No trade alerts until this clears. "
                           "Watch any open positions yourself.", cfg)
                if m.key == "india" and mon.p.name in ("fyers", "groww", "kite") and failures >= 2:
                    from .data.yf_provider import YFinanceIndiaProvider

                    broker, failures, broke = mon.p.name, 0, broke + 1
                    recheck = min(120 * 2 ** (broke - 1), 900)  # a feed that keeps failing is retried less often
                    mon.p, mon.cands = YFinanceIndiaProvider(), []
                    last_broker_check = _time.time()
                    notify("INFO", f"{broker.title()} data failing - using Yahoo",
                           f"{str(e)[:120]}. Will switch back when {broker.title()} works again.", cfg)
                elif m.key == "us" and mon.p.name == "schwab" and failures >= 2:
                    # a good token can still fail (revoked, outage), so don't retry it every 2 minutes
                    from .data import get_provider

                    broker, failures, recheck = "schwab", 0, 900
                    mon.p, mon.cands = mon.p.history or get_provider(cfg, "yfinance"), []
                    last_broker_check = _time.time()
                    notify("INFO", f"Schwab data failing - using {mon.p.name}",
                           f"{str(e)[:120]}. Trying Schwab again every 15 minutes.", cfg)
        if once:
            return
        _time.sleep(poll if in_session(now, m) else (60 if close_at else 300))
