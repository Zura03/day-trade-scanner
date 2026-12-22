"""SELL repeats until the position is closed; WATCH carries an order plan once orders can be placed; a dead
broker feed isn't switched back to until it answers."""
import sys, types
sys.path.insert(0, ".")
import numpy as np, pandas as pd
import dtrader.alerts as al
from dtrader.indicators import DayContext
from dtrader.markets import INDIA, US, US_FUT, Market
from dtrader.portfolio import Advice
from dtrader.strategies import get_strategy

sent = []
al.notify = lambda kind, title, body, cfg=None: sent.append((kind, title, body))
al.load_state = lambda m: {"alerted": [], "positions": []}
al.save_state = lambda st, m: None
clock = [1_000_000.0]
real_time = al._time
al._time = types.SimpleNamespace(time=lambda: clock[0], sleep=lambda n: None)
CFG = {"market": US, "active_strategy": "gap_and_go", "risk": {"risk_per_trade": 5, "account_size": 500, "max_position_pct": 100},
       "exits": {"no_new_entries_after": "11:30"}, "strategies": {}, "universe": {}, "alerts": {"sell_reminder_minutes": 10}}

# --- repeated SELL
row = {"id": "x1", "symbol": "RVNL", "shares": 140}
out = [(row, Advice("SELL NOW", "stop 183.29 hit at 10:56", 183.54, 183.29, -25.2, -0.42, []))]
mon = al.Monitor(types.SimpleNamespace(name="t"), CFG, get_strategy("gap_and_go", CFG))
for minute in range(0, 31):
    clock[0] = 1_000_000 + minute * 60
    mon._check_my_positions(out)
assert [s[0] for s in sent] == ["SELL"] * 4 and not sent[0][1].startswith("Still") and sent[1][1].startswith("Still open: "), sent
hold = [(row, Advice("HOLD", "stop", 184.0, 183.29, 5.0, 0.1, []))]
sent.clear(); clock[0] += 3600; mon._check_my_positions(hold); mon._check_my_positions([]); assert not sent
again = al.Monitor(mon.p, CFG, mon.strategy); again.state = mon.state           # restarted: not at once, then on time
again._check_my_positions(out); assert not sent
clock[0] += 601; again._check_my_positions(out); assert len(sent) == 1
sent.clear(); off = al.Monitor(mon.p, {**CFG, "alerts": {"sell_reminder_minutes": 0}}, mon.strategy); off.state = {"alerted": [], "positions": []}
for _ in range(5): off._check_my_positions(out); clock[0] += 3600
assert len(sent) == 1

# --- order plan
def bars(tz, lows):
    idx = pd.date_range("2026-12-21 09:30", periods=len(lows), freq="1min", tz=tz); lo = np.array(lows, float)
    return pd.DataFrame({"open": lo + .03, "high": lo + .05, "low": lo, "close": lo + .04, "volume": 1e5, "vwap": 1.60,
                         "ema9": 1.6, "regular": True, "hod": 1.7, "lod": lo.min()}, index=idx)
def ctx(sym, **k):
    base = dict(symbol=sym, prev_close=1.30, premarket_high=1.74, premarket_low=1.5, premarket_last=1.7, premarket_volume=5e5,
                open_price=1.7, prev_high=1.4, prev_low=1.2)
    f = DayContext.__dataclass_fields__
    return types.SimpleNamespace(**{**base, "gap_pct": 30.0, **k}) if not set(base) <= set(f) else None or types.SimpleNamespace(**{**base, "gap_pct": 30.0, **k})
c = types.SimpleNamespace(symbol="ATPC", bars=bars(US.tz, [1.60, 1.62, 1.66, 1.65]), ctx=ctx("ATPC"), last=1.71)
plan = mon._order_plan(c, 1.74)
# stop = 1.62 - 1c = 1.61, risk 13c: 38 shares, limit half an R above, target 2R
assert all(x in plan for x in ("buy-stop 1.74", "limit 1.80", "stop-loss ~1.61", "target ~2.00", "38 sh (risk $5)", "above VWAP 1.60", "cancel at 11:30")), plan
assert mon._order_plan(types.SimpleNamespace(**{**c.__dict__, "bars": bars(US.tz, [1.2, 1.2, 1.2, 1.2])}), 1.74) == ""   # stop too wide
vr = al.Monitor(mon.p, CFG, get_strategy("vwap_reclaim", CFG)); assert vr._order_plan(c, 1.74) == ""   # enters on a close, not a break
# the plan's stop is the one the signal would get
g = get_strategy("gap_and_go", CFG); b = bars(US.tz, [1.60, 1.62, 1.66, 1.65]); p = g.watch_plan(b, c.ctx, 1.74)
nxt = pd.concat([b, bars(US.tz, [1.70] * 5).iloc[4:]]); nxt.iloc[-1, nxt.columns.get_loc("high")] = 1.80
s = g.check(nxt, 4, c.ctx); assert s and (s.entry, s.stop, s.target) == (p.entry, p.stop, p.target), (s, p)

# --- WATCH: once before the open, once more with the plan, never again
now = [pd.Timestamp("2026-12-21 08:00", tz=US.tz)]
Market.now = lambda self: now[0].to_pydatetime().astimezone(self.tz)
al.load_config = lambda m: {}
al.session_day = lambda p: now[0].date(); al.gather_candidates = lambda *a, **k: [c]; al.refresh_bars = lambda *a: None
al.analyse = lambda st, x: {"signal": None, "status": "SETTING UP", "watch": (1.74, "break of premarket high")}
w = al.Monitor(mon.p, CFG, g)
for f in ("_sync_broker", "_risk_check", "_manage_positions", "_check_my_positions"): setattr(w, f, lambda *a: None)
w._evaluate_mine = lambda: []
sent.clear()
for t in ("08:00", "09:00", "09:24", "09:25", "09:31", "10:00"):
    now[0] = pd.Timestamp(f"2026-12-21 {t}", tz=US.tz); w.tick()
assert len(sent) == 2 and "Order plan" not in sent[0][2] and "Order plan: buy-stop 1.74" in sent[1][2], sent

# --- the feed
up = [False]; made = []
class Fy:
    name, market = "fyers", INDIA
    def quotes(self, syms):
        if not up[0]: raise OSError(8, "nodename nor servname")
        return pd.DataFrame({"last": [1.0]}, index=syms)
import dtrader.data as dd, dtrader.data.yf_provider as yf
class Ya: name, market = "yfinance_in", INDIA
yf.YFinanceIndiaProvider = Ya
dd._broker_provider = lambda b: Fy()
class M:
    def __init__(s, p, cfg): s.p, s.state, s.cands, s.strategy, s.m = p, {"positions": []}, [], g, INDIA; made.append(s)
    def tick(s):
        clock[0] += 60; s.n = getattr(s, "n", 0) + 1
        if s.n == 60: up[0] = True
        if s.n > 90: raise KeyboardInterrupt
        if not up[0]: raise OSError(8, "nodename nor servname")
al.Monitor, al.in_session = M, lambda now, m: True
sent.clear()
try: al.run_monitor(Fy(), {"market": INDIA, "data_source": "fyers", "alerts": {"poll_seconds": 1}})
except KeyboardInterrupt: pass
t = [s[1] for s in sent]
assert sum("failing - using Yahoo" in x for x in t) == 1 and sum(x == "Switched to Fyers data" for x in t) == 1, t   # an hour down: one of each
assert made[0].p.name == "fyers"
print("reminders, order plan and feed OK")
