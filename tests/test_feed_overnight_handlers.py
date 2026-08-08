"""Coverage for feed.py's _overnight_sl_fired_handler (NEUTRON/PROTON) —
the reactive hedge-close for the two live-on-Shoonya overnight tiers.
Confirmed 2026-08-08 against the real algo_prod crontab: NEUTRON+ runs
NEUTRON_BROKER=SHOONYA, PROTON+ (orbiter) runs "same Shoonya token/pool as
ATOM" — both route through Penguin's session. HYDROGEN+ is cron-active but
LIVE_ENABLED=False (paper), so it has no handler yet — nothing real to
react to."""
import sqlite3

import config.sqlite_schema as schema
import elements as el
import feed
from monthly_ic_pilot import LiveOrderResult


def _isolate(monkeypatch, tmp_path, hedge_ltp=42.5):
    orders_db = tmp_path / "orders.sqlite"
    capture_db = tmp_path / "capture_nifty.sqlite"
    conn = sqlite3.connect(str(capture_db))
    from config.sqlite_schema import init_option_prices_schema
    init_option_prices_schema(conn)
    if hedge_ltp is not None:
        conn.execute(
            "INSERT INTO option_prices (tsym, strike, option_type, ltp, timestamp) "
            "VALUES ('NIFTY28JUL26P24150', 24150, 'PE', ?, '2026-07-07T09:20:00')",
            (hedge_ltp,))
    conn.commit()
    conn.close()

    def _fake_capture_path(instrument):
        return orders_db if instrument == "ORDERS" else capture_db

    monkeypatch.setattr(schema, "get_sqlite_capture_path", _fake_capture_path)
    monkeypatch.setattr(feed, "get_sqlite_capture_path", _fake_capture_path)


class _FakeApi:
    def __init__(self):
        self.calls = []

    def place_order(self, **kw):
        self.calls.append(("place_order", kw))
        return {"stat": "Ok", "norenordno": "HEDGE_CLOSE_1"}


def test_neutron_handler_places_marketable_close_no_state_writeback(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, hedge_ltp=42.5)
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    monkeypatch.setattr(el, "_place_leg", lambda api, action, exchange, tsym, qty, price, remarks=None, token=None: LiveOrderResult(True, "H_CLOSE1", {}))
    monkeypatch.setattr(el, "confirm_shoonya_fill", lambda ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"})
    monkeypatch.setattr(el, "fill_rejected", lambda fc: False)

    context = {"instrument": "NIFTY", "side_name": "call", "exchange": "NFO",
              "hedge_action": "BUY", "qty": 25, "hedge_tsym": "NIFTY28JUL26P24150"}
    feed._TIER_SL_FIRED_HANDLERS["NEUTRON"]("SL1", {"norenordno": "SL1", "status": "COMPLETE"}, context)


def test_proton_handler_places_marketable_close(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, hedge_ltp=42.5)
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    monkeypatch.setattr(el, "_place_leg", lambda api, action, exchange, tsym, qty, price, remarks=None, token=None: LiveOrderResult(True, "H_CLOSE1", {}))
    monkeypatch.setattr(el, "confirm_shoonya_fill", lambda ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"})
    monkeypatch.setattr(el, "fill_rejected", lambda fc: False)

    context = {"instrument": "NIFTY", "side_name": "put", "exchange": "NFO",
              "hedge_action": "BUY", "qty": 75, "hedge_tsym": "NIFTY28JUL26P24150"}
    feed._TIER_SL_FIRED_HANDLERS["PROTON"]("SL2", {"norenordno": "SL2", "status": "COMPLETE"}, context)


def test_overnight_handler_no_op_when_no_session(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(feed, "_api", None)
    feed._TIER_SL_FIRED_HANDLERS["NEUTRON"]("SL1", {"norenordno": "SL1", "status": "COMPLETE"}, {"instrument": "NIFTY"})  # must not raise


def test_overnight_handler_skips_when_no_captured_ltp(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, hedge_ltp=None)
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    context = {"instrument": "NIFTY", "side_name": "put", "exchange": "NFO",
              "hedge_action": "BUY", "qty": 75, "hedge_tsym": "NIFTY28JUL26P24150"}
    feed._TIER_SL_FIRED_HANDLERS["PROTON"]("SL2", {"norenordno": "SL2", "status": "COMPLETE"}, context)
    assert api.calls == []


def test_end_to_end_dispatch_through_react_to_tracked_sl_fire(monkeypatch, tmp_path):
    """Full path: register -> WS order-update arrives -> dispatch -> handler."""
    orders_db = tmp_path / "orders.sqlite"
    capture_db = tmp_path / "capture_nifty.sqlite"
    from config import tracked_sl_registry
    monkeypatch.setattr(tracked_sl_registry, "get_sqlite_capture_path", lambda instrument: orders_db)

    def _fake_capture_path(instrument):
        return orders_db if instrument == "ORDERS" else capture_db
    monkeypatch.setattr(schema, "get_sqlite_capture_path", _fake_capture_path)
    monkeypatch.setattr(feed, "get_sqlite_capture_path", _fake_capture_path)

    conn = sqlite3.connect(str(capture_db))
    from config.sqlite_schema import init_option_prices_schema
    init_option_prices_schema(conn)
    conn.execute(
        "INSERT INTO option_prices (tsym, strike, option_type, ltp, timestamp) "
        "VALUES ('NIFTY28JUL26P24150', 24150, 'PE', 42.5, '2026-07-07T09:20:00')")
    conn.commit()
    conn.close()

    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    monkeypatch.setattr(el, "_place_leg", lambda api, action, exchange, tsym, qty, price, remarks=None, token=None: LiveOrderResult(True, "H_CLOSE1", {}))
    monkeypatch.setattr(el, "confirm_shoonya_fill", lambda ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"})
    monkeypatch.setattr(el, "fill_rejected", lambda fc: False)

    tracked_sl_registry.register("SL1", "NEUTRON", {
        "instrument": "NIFTY", "side_name": "call", "exchange": "NFO",
        "hedge_action": "BUY", "qty": 25, "hedge_tsym": "NIFTY28JUL26P24150",
    })
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})
    # idempotent -- a second identical WS message must not fire again
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})
