"""Yesterday's Fyers trades (still listed after midnight) and cancelled Schwab orders (listed as executions at
$0) aren't recorded as trades."""
import sys, tempfile
from datetime import timedelta
from pathlib import Path
sys.path.insert(0, ".")
from dtrader.markets import INDIA, US
tmp = Path(tempfile.mkdtemp())
INDIA.__class__.data_dir = property(lambda self: tmp / self.key)
for k in ("us", "india"): (tmp / k).mkdir()
from dtrader import broker_sync as bs, portfolio as pf, schwab_sync as ss
import dtrader.data.fyers_provider as fp
bs.SYNCED_PATH = tmp / "fyers_synced.json"
fp.fyers_keys, fp.token_valid_today = lambda: ("id", "secret"), lambda: "token"
cfg = {"market": INDIA, "risk": {"reward_risk": 2.0}, "fyers": {"stop_check": True}}


def trade(order, sym, side, px, when):
    return {"orderNumber": order, "symbol": sym, "side": side, "tradedQty": 140, "tradePrice": px,
            "orderDateTime": when.strftime("%d-%b-%Y %H:%M:%S")}


now, yday = INDIA.now(), INDIA.now() - timedelta(days=1)
old = [trade("1", "NSE:RVNL-EQ", 1, 183.72, yday), trade("2", "NSE:RVNL-EQ", -1, 182.04, yday)]
bs.fetch_orderbook = lambda *a, **k: []
bs.fetch_tradebook = lambda *a, **k: old + [trade("4", "NSE:SBIN-EQ", 1, 800.0, yday)]
msgs, issues = bs.sync_and_check(cfg)
assert not msgs and not issues and not pf.load_positions(INDIA) and not len(pf.load_closed(INDIA)), (msgs, issues)
bs.fetch_tradebook = lambda *a, **k: old + [trade("3", "NSE:TCS-EQ", 1, 3000.0, now)]
msgs, _ = bs.sync_and_check(cfg)
assert len(msgs) == 1 and [r["symbol"] for r in pf.load_positions(INDIA)] == ["TCS"]    # today's still counts


# CRIS: bought, the sell order replaced (Schwab: an EXECUTION, executionType CANCELED, price 0), sold later
def order(id, ins, status, kind, px, mins):
    t = (US.now().replace(hour=10, minute=0) + timedelta(minutes=mins)).strftime("%Y-%m-%dT%H:%M:%S%z")
    return {"orderId": id, "status": status, "orderLegCollection": [
        {"instrument": {"assetType": "EQUITY", "symbol": "CRIS"}, "instruction": ins}],
        "orderActivityCollection": [{"activityType": "EXECUTION", "executionType": kind,
                                     "executionLegs": [{"time": t, "quantity": 90.0, "price": px}]}]}


us = {"market": US, "risk": {"reward_risk": 2.0}, "schwab": {}}
book = [order(1, "BUY", "FILLED", "FILL", 1.1761, 0), order(2, "SELL", "REPLACED", "CANCELED", 0.0, 5)]
today = US.now().date()
bs.apply_fills(ss.group_fills(book, today), us, bs.SCHWAB)
assert [r["shares"] for r in pf.load_positions(US)] == [90] and not len(pf.load_closed(US))   # still yours
book.append(order(3, "SELL", "FILLED", "FILL", 1.19, 60))
bs.apply_fills(ss.group_fills(book, today), us, bs.SCHWAB)
assert not pf.load_positions(US) and pf.load_closed(US)["exit"].tolist() == [1.19]
print("no double or zero-price records OK")
