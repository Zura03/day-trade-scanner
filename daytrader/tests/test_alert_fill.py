"""The backtest's after-alert result: bought `delay` minutes after the entry bar, by the alert's rules."""
import sys, types
sys.path.insert(0, ".")
import numpy as np, pandas as pd
from dtrader.backtest import simulate_day, summarize
from dtrader.markets import US
from dtrader.strategies import get_strategy, Signal

st = get_strategy("gap_and_go", {"market": US, "exits": {"time_exit": "15:50"}, "risk": {"risk_per_trade": 100}})
idx = pd.date_range("2026-12-21 09:30", periods=8, freq="1min", tz=US.tz)


def day(closes):
    c = np.array(closes, float)
    return pd.DataFrame({"open": c, "high": c + .01, "low": c - .01, "close": c, "volume": 1e5, "ema9": np.nan, "regular": True}, index=idx)


def run(closes, **k):
    st.entries = lambda df, ctx, after=None: [Signal("A", "gap_and_go", idx[1], 10.0, 9.0, 12.0, "")]
    return simulate_day(st, day(closes), types.SimpleNamespace(prev_close=8.0), slippage=0.0, **k)[0]


p = run([9.9, 10.0, 10.2, 10.4, 11, 11.995, 12, 12])       # target 12: +2R from the trigger...
assert abs(p.r_multiple - 2) < 1e-9 and abs(p.alert_r - (12 - 10.4) / 1.4) < 1e-9   # ...but bought at 10.40, stop 9
assert abs(run([9.9, 10.0, 10.2, 10.4, 11, 11.995, 12, 12], delay=1).alert_r - 1.8 / 1.2) < 1e-9
assert np.isnan(run([9.9, 10.0, 10.3, 10.6, 11, 11.995, 12, 12]).alert_r)              # ran past 0.5R: not buyable
assert np.isnan(run([9.9, 10.0, 12.1, 10.2, 10, 10, 10, 10]).alert_r)                # already over
q = run([9.9, 10.0, 9.8, 9.5, 9.4, 8.9, 9, 9]); assert abs(q.alert_r - (8.9 - 9.5) / 1.0) < 1e-9   # sized on the entry
t = pd.DataFrame([{"strategy": "x", "r": 2.0, "r_alert": 1.0, "pnl": 1, "day": 1}, {"strategy": "x", "r": -1.0, "r_alert": np.nan, "pnl": -1, "day": 1}])
s = summarize(t); assert s.loc["x", "alert_avg_R"] == 1.0 and s.loc["x", "still_buyable_%"] == 50
assert "alert_avg_R" not in summarize(t.drop(columns="r_alert"))                      # older saved backtests still load
print("after-alert results OK")
