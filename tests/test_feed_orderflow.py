"""feed.py order-flow recording (owner 2026-12-07): per-minute buy / sell split of futures
volume by the tick rule. Record only - nothing trades on it."""
import feed


def test_orderflow_tick_rule():
    feed._flow.clear()
    F = feed.flow_tick
    M1, M2 = "2026-12-08T09:15", "2026-12-08T09:16"
    assert F("NIFTY-FUT", M1, 100.0, 1000) is None          # first tick: baseline volume, no side yet
    assert F("NIFTY-FUT", M1, 100.0, 1100) is None          # +100, price not moved yet -> unk
    assert F("NIFTY-FUT", M1, 100.5, 1300) is None          # up-tick -> +200 buy
    assert F("NIFTY-FUT", M1, 100.5, 1350) is None          # unchanged -> same side (buy) +50
    assert F("NIFTY-FUT", M1, 100.0, 1400) is None          # down-tick -> +50 sell
    assert F("NIFTY-FUT", M1, 100.0, None) is None          # no volume field: carried, nothing added
    assert F("NIFTY-FUT", M1, 0, 1450) is None              # no price: side kept (sell) +50
    r = F("NIFTY-FUT", M2, 99.5, 1500)                      # new minute: previous one returned
    assert r == {"minute": M1, "buy": 250.0, "sell": 100.0, "unk": 100.0, "ticks": 7}, r
    r = F("NIFTY-FUT", "2026-12-08T09:17", 99.5, 1500)      # 09:16 had one down-tick: +50 sell
    assert r == {"minute": M2, "buy": 0.0, "sell": 50.0, "unk": 0.0, "ticks": 1}, r
    assert F("SENSEX-FUT", M1, 84000.0, 10) is None and feed._flow["NIFTY-FUT"]["last_cum"] == 1500   # per instrument
    feed._flow.clear()
    print("orderflow checks OK")
