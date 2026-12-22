from __future__ import annotations

from .base import Strategy, bar_break


class OpeningRangeBreakout(Strategy):
    name = "orb"
    title = "Opening Range Breakout"
    style = "momentum"
    description = (
        "Mark the high/low of the first N minutes (default 5). Buy the first break "
        "above the range high while above VWAP. Stop at the range low (or mid if the "
        "range is too wide). Works best on gappers with strong relative volume."
    )
    needs_vwap = True
    defaults = {"range_minutes": 5, "min_gap_pct": 5}

    def qualifies(self, ctx):
        return ctx.gap_pct >= self.p["min_gap_pct"]

    def _range(self, df):
        return self.opening_range(df, int(self.p["range_minutes"]))

    def check(self, df, i, ctx):
        rng = self._range(df)
        if not rng or i < rng[0]:
            return None
        start, hi, lo = rng
        if i > start and df["high"].iloc[start:i].max() > hi:
            return None  # first break only
        if df["close"].iat[i - 1] < df["vwap"].iat[i - 1]:
            return None
        entry = bar_break(df, i, hi)
        if entry is None:
            return None
        return self.make_signal(ctx, df.index[i], entry, self._stop(entry, hi, lo),
                                f"Broke {self.p['range_minutes']}-min range high {hi:.2f}")

    def _stop(self, entry, hi, lo):
        stop = lo - 0.01
        return (hi + lo) / 2 if (entry - stop) / entry * 100 > self.max_risk_pct else stop

    def watch_stop(self, df, ctx):
        rng = self._range(df)
        return self._stop(rng[1], rng[1], rng[2]) if rng else None

    def watch_level(self, df, ctx):
        rng = self._range(df)
        if not rng or not self.qualifies(ctx) or len(df) <= rng[0]:
            return None
        if df["high"].iloc[rng[0]:].max() > rng[1]:
            return None
        return rng[1], f"{self.p['range_minutes']}-min range high"
