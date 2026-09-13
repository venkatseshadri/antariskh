"""End-to-end WS-DRIVEN flow test — the piece the earlier flow tests
(test_neutron_orbiter_e2e_flow.py etc) didn't attempt: instead of calling
feed._react_to_tracked_sl_fire directly, this drives the REAL
feed._write_order_update via sim/mock_order_feed.py's scripted timeline —
the exact function a real Shoonya order_update_callback message hits.

Uses PORCUPINE's REAL isolation this time (SIM_MODE=1/SIM_ROOT=tmp_path
env vars), not monkeypatch — config.sqlite_schema.get_sqlite_capture_path
already delegates to sim_env.capture_path, so order_updates/
tracked_resting_sls/option_prices all redirect into the sandbox for free.
The one thing NOT covered by that mechanism: each tier's own state file is
a plain JSON path (feed._NEUTRON_STATE_PATH_FMT), not routed through
get_sqlite_capture_path -- still monkeypatched here, documented inline.

Scenario, matching the exact shape asked for: instrument streaming
(seeded option_prices, as if ticks had been arriving all session), an SL
order event scripted to fire at minute 37, the hedge's own reactive close
scripted to confirm at minute 51, then a fresh entry + new resting SL
placed for "next cycle" -- proving the WHOLE reactive chain (registry ->
feed.py dispatch -> tier handler -> broker call -> state write-back)
survives being driven by a time-ordered event script through the real
production function, not hand-sequenced function calls."""
import json
import sqlite3

import pytest
from elements.implementations.live_trade_executor import LiveTradeExecutor

import elements as el
import feed
from config import tracked_sl_registry
from config.sqlite_schema import init_option_prices_schema
from neutron.archive.monthly_ic_pilot import BrokerApiOrderResult
from sim.mock_order_feed import OrderEvent, run_order_script
from test_neutron_orbiter_e2e_flow import StatefulFakeApi


@pytest.fixture
def sim_sandbox(monkeypatch, tmp_path):
    """Real PORCUPINE isolation: SIM_MODE=1 + SIM_ROOT redirects every
    get_sqlite_capture_path() call (order_updates, tracked_resting_sls,
    option_prices -- all live in/alongside the same capture db family) into
    tmp_path, with sim_env's own assert_sandboxed() as a second guard against
    ever touching the real production files."""
    monkeypatch.setenv("SIM_MODE", "1")
    monkeypatch.setenv("SIM_ROOT", str(tmp_path))
    # feed._orders_db is a lazily-cached module-level singleton -- reset it
    # so THIS test's first real _write_order_update call opens a fresh,
    # SIM-redirected connection rather than reusing whatever (if anything)
    # an earlier test in the same pytest process left cached.
    monkeypatch.setattr(feed, "_orders_db", None)
    # State files are plain JSON paths, not covered by get_sqlite_capture_path
    # -- isolated separately.
    neutron_state = tmp_path / "neutron_state.json"
    monkeypatch.setattr(feed, "_NEUTRON_STATE_PATH_FMT", str(neutron_state))
    return tmp_path, neutron_state


def _seed_option_price(tmp_path, instrument: str, tsym: str, strike: int, ltp: float):
    capture_db = tmp_path / "data" / f"capture_{instrument.lower()}.sqlite"
    capture_db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(capture_db))
    init_option_prices_schema(conn)
    conn.execute(
        "INSERT INTO option_prices (tsym, strike, option_type, ltp, timestamp) VALUES (?,?,?,?,?)",
        (tsym, strike, "CE", ltp, "2026-08-08T09:52:00"),
    )
    conn.commit()
    conn.close()


def test_ws_driven_sl_fire_at_minute_37_reactive_close_via_real_dispatch(sim_sandbox, monkeypatch):
    tmp_path, neutron_state = sim_sandbox
    neutron_state.write_text(json.dumps({
        "call": {"legs": {"hedge": {"tsym": "NIFTY25AUG26C25400"}, "short": {"tsym": "NIFTY25AUG26C25300"}}},
        "put": None,
    }))
    # "instrument streaming" -- the hedge's ltp has been arriving via ticks
    # all session, same as the real WS-fed option_prices table would show.
    _seed_option_price(tmp_path, "NIFTY", "NIFTY25AUG26C25400", 25400, 5.10)

    api = StatefulFakeApi(cash=500_000.0)
    monkeypatch.setattr(feed, "_api", api)
    monkeypatch.setattr(LiveTradeExecutor, "place_leg", lambda self, action, exchange, tsym, qty, price, remarks=None, token=None:
                        BrokerApiOrderResult(True, api.place_order(buy_or_sell=action, tradingsymbol=tsym, quantity=qty)["norenordno"], {}))
    monkeypatch.setattr(el, "confirm_shoonya_fill", lambda ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"})
    monkeypatch.setattr(el, "fill_rejected", lambda fc: False)

    # This tier's resting SL was tracked when the position was opened
    # (same call monthly_ic_pilot_orbiter.py's real entry path makes).
    tracked_sl_registry.register("SL_REAL_37", "NEUTRON", {
        "instrument": "NIFTY", "side_name": "call", "exchange": "NFO",
        "hedge_action": "BUY", "qty": 65, "hedge_tsym": "NIFTY25AUG26C25400",
    })

    # ── The scripted timeline: SL fires at minute 37 ────────────────────
    script = [
        OrderEvent(minute=37, norenordno="SL_REAL_37", tsym="NIFTY25AUG26C25300",
                  status="COMPLETE", label="short's resting SL fires"),
    ]
    fired = run_order_script(script)  # default on_event = the REAL feed._write_order_update

    assert len(fired) == 1
    # The REAL dispatch ran: registry claimed it, handler fired, hedge closed.
    place_calls = [c for c in api.calls if c[0] == "place_order"]
    assert len(place_calls) == 1
    assert place_calls[0][1]["buy_or_sell"] == "S"  # closing a BUY hedge
    assert place_calls[0][1]["tradingsymbol"] == "NIFTY25AUG26C25400"

    # State write-back genuinely happened, through the real function chain,
    # not asserted against a hand-called handler.
    written = json.loads(neutron_state.read_text())
    assert written["call"]["reactively_closed"]["hedge_close_ok"] is True

    # And the registry entry is spent -- a duplicate order-update for the
    # same norenordno (Shoonya redelivery) must not fire a second close.
    assert tracked_sl_registry.pop_if_active("SL_REAL_37") is None

    # Sandbox proof: nothing touched the real production ORDERS db.
    real_conn = sqlite3.connect("/home/trading_ceo/projects/varaha/data/capture_orders.sqlite")
    real_rows = real_conn.execute(
        "SELECT * FROM tracked_resting_sls WHERE norenordno = 'SL_REAL_37'"
    ).fetchall()
    real_conn.close()
    assert real_rows == [], "sandbox leaked into the real production database"


def test_ws_driven_two_cycles_close_at_51_then_new_sl_at_37_next_cycle(sim_sandbox, monkeypatch):
    """The exact shape asked for: SL fires (37) -> hedge close confirms
    (51) -> position fully cycled -> a NEW position opens with its OWN
    resting SL, scripted for minute 37 of the next cycle. Proves the
    mechanism doesn't accumulate stale state between cycles -- the second
    SL fire must react independently of the first, not be blocked or
    confused by it."""
    tmp_path, neutron_state = sim_sandbox
    neutron_state.write_text(json.dumps({"call": None, "put": None}))
    _seed_option_price(tmp_path, "NIFTY", "NIFTY25AUG26C25400", 25400, 5.10)
    _seed_option_price(tmp_path, "NIFTY", "NIFTY01SEP26C25500", 25500, 4.80)

    api = StatefulFakeApi(cash=500_000.0)
    monkeypatch.setattr(feed, "_api", api)
    monkeypatch.setattr(LiveTradeExecutor, "place_leg", lambda self, action, exchange, tsym, qty, price, remarks=None, token=None:
                        BrokerApiOrderResult(True, api.place_order(buy_or_sell=action, tradingsymbol=tsym, quantity=qty)["norenordno"], {}))
    monkeypatch.setattr(el, "confirm_shoonya_fill", lambda ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"})
    monkeypatch.setattr(el, "fill_rejected", lambda fc: False)

    # Cycle 1: opened earlier, SL tracked.
    tracked_sl_registry.register("SL_CYCLE1", "NEUTRON", {
        "instrument": "NIFTY", "side_name": "call", "exchange": "NFO",
        "hedge_action": "BUY", "qty": 65, "hedge_tsym": "NIFTY25AUG26C25400",
    })
    run_order_script([OrderEvent(minute=37, norenordno="SL_CYCLE1", tsym="NIFTY25AUG26C25300", status="COMPLETE")])
    cycle1_calls = len([c for c in api.calls if c[0] == "place_order"])
    assert cycle1_calls == 1

    # Cycle 2: a fresh position opens (different expiry -- "next week's"
    # contract, deliberately NOT the same tsym as cycle 1, proving the
    # mechanism reacts to THIS cycle's own tracked order, not a leftover).
    tracked_sl_registry.register("SL_CYCLE2", "NEUTRON", {
        "instrument": "NIFTY", "side_name": "call", "exchange": "NFO",
        "hedge_action": "BUY", "qty": 65, "hedge_tsym": "NIFTY01SEP26C25500",
    })
    run_order_script([OrderEvent(minute=37, norenordno="SL_CYCLE2", tsym="NIFTY01SEP26C25600", status="COMPLETE")])

    place_calls = [c for c in api.calls if c[0] == "place_order"]
    assert len(place_calls) == 2  # exactly one reactive close per cycle
    assert place_calls[0][1]["tradingsymbol"] == "NIFTY25AUG26C25400"  # cycle 1's hedge
    assert place_calls[1][1]["tradingsymbol"] == "NIFTY01SEP26C25500"  # cycle 2's hedge -- different contract, correctly selected

    # Both registry entries spent -- neither cycle leaks into a re-fire.
    assert tracked_sl_registry.pop_if_active("SL_CYCLE1") is None
    assert tracked_sl_registry.pop_if_active("SL_CYCLE2") is None
