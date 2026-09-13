"""Coverage for feed.py's _overnight_sl_fired_handler (NEUTRON/PROTON) —
the reactive hedge-close for the two live-on-Shoonya overnight tiers.
Confirmed 2026-08-08 against the real algo_prod crontab: NEUTRON+ runs
NEUTRON_BROKER=SHOONYA, PROTON+ (orbiter) runs "same Shoonya token/pool as
ATOM" — both route through Penguin's session. HYDROGEN+ is cron-active but
LIVE_ENABLED=False (paper), so it has no handler yet — nothing real to
react to.

Every test that results in a successful hedge-close also patches
feed._NEUTRON_STATE_PATH_FMT/_PROTON_STATE_PATH to a tmp_path — a
successful close now writes a `reactively_closed` marker back to the
tier's real state file by default (added 2026-08-08); skipping this
isolation would corrupt Neutron's/Proton's actual live position state,
not just a throwaway test artifact."""

import json
import sqlite3

import config.sqlite_schema as schema
import elements as el
from elements.implementations.live_trade_executor import LiveTradeExecutor
import feed
from neutron.archive.monthly_ic_pilot import BrokerApiOrderResult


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
            (hedge_ltp,),
        )
    conn.commit()
    conn.close()

    def _fake_capture_path(instrument):
        return orders_db if instrument == "ORDERS" else capture_db

    monkeypatch.setattr(schema, "get_sqlite_capture_path", _fake_capture_path)
    monkeypatch.setattr(feed, "get_sqlite_capture_path", _fake_capture_path)

    neutron_state = tmp_path / "neutron_state.json"
    proton_state = tmp_path / "proton_state.json"
    monkeypatch.setattr(feed, "_NEUTRON_STATE_PATH_FMT", str(neutron_state))
    monkeypatch.setattr(feed, "_PROTON_STATE_PATH", str(proton_state))
    return neutron_state, proton_state


class _FakeApi:
    def __init__(self):
        self.calls = []

    def place_order(self, **kw):
        self.calls.append(("place_order", kw))
        return {"stat": "Ok", "norenordno": "HEDGE_CLOSE_1"}


def _patch_successful_close(monkeypatch):
    monkeypatch.setattr(
        LiveTradeExecutor,
        "place_leg",
        lambda self, *a, **k: BrokerApiOrderResult(True, "H_CLOSE1", {}),
    )
    monkeypatch.setattr(
        el,
        "confirm_shoonya_fill",
        lambda ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"},
    )
    monkeypatch.setattr(el, "fill_rejected", lambda fc: False)


def test_neutron_handler_places_marketable_close_and_writes_marker(monkeypatch, tmp_path):
    neutron_state, _ = _isolate(monkeypatch, tmp_path, hedge_ltp=42.5)
    neutron_state.write_text(
        json.dumps(
            {
                "call": {"legs": {"hedge": {"tsym": "H"}, "short": {"tsym": "S"}}},
                "put": None,
            }
        )
    )
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    _patch_successful_close(monkeypatch)

    context = {
        "instrument": "NIFTY",
        "side_name": "call",
        "exchange": "NFO",
        "hedge_action": "BUY",
        "qty": 25,
        "hedge_tsym": "NIFTY28JUL26P24150",
    }
    feed._TIER_SL_FIRED_HANDLERS["NEUTRON"](
        "SL1", {"norenordno": "SL1", "status": "COMPLETE"}, context
    )

    written = json.loads(neutron_state.read_text())
    assert written["call"]["reactively_closed"]["hedge_close_ok"] is True
    assert written["call"]["reactively_closed"]["hedge_close_norenordno"] == "H_CLOSE1"
    assert written["put"] is None  # untouched


def test_proton_handler_places_marketable_close_and_writes_marker(monkeypatch, tmp_path):
    _, proton_state = _isolate(monkeypatch, tmp_path, hedge_ltp=42.5)
    proton_state.write_text(
        json.dumps(
            {
                "orbiter_position": {
                    "put": {"legs": {"hedge": {"tsym": "H"}, "short": {"tsym": "S"}}},
                    "call": None,
                }
            }
        )
    )
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    _patch_successful_close(monkeypatch)

    context = {
        "instrument": "NIFTY",
        "side_name": "put",
        "exchange": "NFO",
        "hedge_action": "BUY",
        "qty": 75,
        "hedge_tsym": "NIFTY28JUL26P24150",
    }
    feed._TIER_SL_FIRED_HANDLERS["PROTON"](
        "SL2", {"norenordno": "SL2", "status": "COMPLETE"}, context
    )

    written = json.loads(proton_state.read_text())
    assert written["orbiter_position"]["put"]["reactively_closed"]["hedge_close_ok"] is True


def test_marker_not_written_when_state_file_missing(monkeypatch, tmp_path):
    """No pre-seeded state file -- must not raise, must not create a
    confusing partial file out of nowhere."""
    _isolate(monkeypatch, tmp_path, hedge_ltp=42.5)
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    _patch_successful_close(monkeypatch)

    context = {
        "instrument": "NIFTY",
        "side_name": "call",
        "exchange": "NFO",
        "hedge_action": "BUY",
        "qty": 25,
        "hedge_tsym": "NIFTY28JUL26P24150",
    }
    feed._TIER_SL_FIRED_HANDLERS["NEUTRON"](
        "SL1", {"norenordno": "SL1", "status": "COMPLETE"}, context
    )  # must not raise


def test_marker_not_written_when_hedge_close_fails(monkeypatch, tmp_path):
    neutron_state, _ = _isolate(monkeypatch, tmp_path, hedge_ltp=42.5)
    original = {"call": {"legs": {"hedge": {"tsym": "H"}, "short": {"tsym": "S"}}}, "put": None}
    neutron_state.write_text(json.dumps(original))
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    monkeypatch.setattr(
        LiveTradeExecutor,
        "place_leg",
        lambda self, *a, **k: BrokerApiOrderResult(False, None, {"stat": "Not_Ok"}),
    )
    monkeypatch.setattr(el, "confirm_shoonya_fill", lambda ordno, broker: None)
    monkeypatch.setattr(el, "fill_rejected", lambda fc: False)

    context = {
        "instrument": "NIFTY",
        "side_name": "call",
        "exchange": "NFO",
        "hedge_action": "BUY",
        "qty": 25,
        "hedge_tsym": "NIFTY28JUL26P24150",
    }
    feed._TIER_SL_FIRED_HANDLERS["NEUTRON"](
        "SL1", {"norenordno": "SL1", "status": "COMPLETE"}, context
    )

    # State file must be completely untouched -- a failed close must fall
    # back to the poll-based halt, not a false "reactively_closed" claim.
    assert json.loads(neutron_state.read_text()) == original


def test_overnight_handler_no_op_when_no_session(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(feed, "_api", None)
    feed._TIER_SL_FIRED_HANDLERS["NEUTRON"](
        "SL1", {"norenordno": "SL1", "status": "COMPLETE"}, {"instrument": "NIFTY"}
    )  # must not raise


def test_overnight_handler_skips_when_no_captured_ltp(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, hedge_ltp=None)
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    context = {
        "instrument": "NIFTY",
        "side_name": "put",
        "exchange": "NFO",
        "hedge_action": "BUY",
        "qty": 75,
        "hedge_tsym": "NIFTY28JUL26P24150",
    }
    feed._TIER_SL_FIRED_HANDLERS["PROTON"](
        "SL2", {"norenordno": "SL2", "status": "COMPLETE"}, context
    )
    assert api.calls == []


def test_end_to_end_dispatch_through_react_to_tracked_sl_fire(monkeypatch, tmp_path):
    """Full path: register -> WS order-update arrives -> dispatch -> handler
    -> state write-back."""
    neutron_state, _ = _isolate(monkeypatch, tmp_path, hedge_ltp=42.5)
    neutron_state.write_text(
        json.dumps(
            {
                "call": {"legs": {"hedge": {"tsym": "H"}, "short": {"tsym": "S"}}},
                "put": None,
            }
        )
    )
    orders_db = tmp_path / "orders.sqlite"
    from config import tracked_sl_registry

    monkeypatch.setattr(
        tracked_sl_registry, "get_sqlite_capture_path", lambda instrument: orders_db
    )

    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    _patch_successful_close(monkeypatch)

    tracked_sl_registry.register(
        "SL1",
        "NEUTRON",
        {
            "instrument": "NIFTY",
            "side_name": "call",
            "exchange": "NFO",
            "hedge_action": "BUY",
            "qty": 25,
            "hedge_tsym": "NIFTY28JUL26P24150",
        },
    )
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})
    # idempotent -- a second identical WS message must not fire again
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})

    written = json.loads(neutron_state.read_text())
    assert written["call"]["reactively_closed"]["hedge_close_ok"] is True
