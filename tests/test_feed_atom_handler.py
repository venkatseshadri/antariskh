"""Coverage for feed.py's _atom_sl_fired_handler — the real (not stubbed)
cross-repo reaction that fires when ATOM's tracked resting SL shows
COMPLETE. Uses ATOM's own real AtomState/AtomTrader/OrderUpdatesReader
classes (cross-repo import, same as the handler itself does) against a
FakeApi, never a real broker session or the real production state files
(_ATOM_STATE_PATH and get_sqlite_capture_path are monkeypatched to
tmp_path — a prior version of these tests skipped this and wrote real rows
into production capture_orders.sqlite, see test_tracked_sl_registry.py's
_isolate_db docstring for that incident)."""
import sqlite3
import sys

sys.path.insert(0, "/home/trading_ceo/projects/atom/src")

import config.sqlite_schema as schema  # noqa: E402
import feed  # noqa: E402
from config.sqlite_schema import init_order_updates_schema, init_option_prices_schema  # noqa: E402
from atom.atom_state import AtomState  # noqa: E402
from atom.phase1 import PaperOrder  # noqa: E402


def _order():
    return PaperOrder("bull_put_spread",
                      (("BUY", 24300, "PE", 3.45), ("SELL", 24500, "PE", 39.90)),
                      2369.25, 10631.0, 65, "28-JUL-2026",
                      tsyms=("NIFTY28JUL26P24300", "NIFTY28JUL26P24500"), index="NIFTY")


class _FakeApi:
    def __init__(self):
        self.calls = []

    def place_order(self, **kw):
        self.calls.append(("place_order", kw))
        return {"stat": "Ok", "norenordno": "HEDGE_CLOSE_1"}


def _isolate(monkeypatch, tmp_path, hedge_ltp=5.20):
    orders_db = tmp_path / "orders.sqlite"
    # OrderUpdatesReader connects mode=ro -- schema must exist before that,
    # and close_hedge_leg needs a real order_updates row for the hedge's
    # own norenordno (it reads the hedge's tsym back from ITS captured
    # record, never reconstructs one -- see live_lifecycle.close_hedge_leg's
    # own docstring).
    conn = sqlite3.connect(str(orders_db))
    init_order_updates_schema(conn)
    conn.execute(
        "INSERT INTO order_updates (norenordno, tsym, status, reporttype, raw_json, received_at) "
        "VALUES ('H1', 'NIFTY28JUL26P24300', 'COMPLETE', 'Fill', '{}', '2026-07-07T09:16:05')")
    conn.commit()
    conn.close()

    # Per-instrument capture db (option_prices) -- the WS-fed table the
    # handler reads the hedge's fresh ltp from instead of a REST get_quotes
    # call (no broker token needed, just the tsym).
    capture_db = tmp_path / "capture_nifty.sqlite"
    conn = sqlite3.connect(str(capture_db))
    init_option_prices_schema(conn)
    if hedge_ltp is not None:
        conn.execute(
            "INSERT INTO option_prices (tsym, strike, option_type, ltp, timestamp) "
            "VALUES ('NIFTY28JUL26P24300', 24300, 'PE', ?, '2026-07-07T09:20:00')",
            (hedge_ltp,))
    conn.commit()
    conn.close()

    def _fake_capture_path(instrument):
        return orders_db if instrument == "ORDERS" else capture_db

    monkeypatch.setattr(schema, "get_sqlite_capture_path", _fake_capture_path)
    monkeypatch.setattr(feed, "get_sqlite_capture_path", _fake_capture_path)
    state_path = tmp_path / "atom_state.sqlite"
    monkeypatch.setattr(feed, "_ATOM_STATE_PATH", {"NIFTY": str(state_path), "SENSEX": str(state_path)})
    return orders_db, state_path


def _seeded_state(tmp_path):
    state_path = tmp_path / "atom_state.sqlite"
    state = AtomState(str(state_path))
    state.record_spread_open("SINGLE_SPREAD", "2026-07-07T09:16:00",
                             "pos1", "pos1", _order(), "TREND_UP", 0.75)
    state.record_live_order_ids("pos1", "H1", "S1", "SL1")
    return state


def test_atom_handler_reads_fresh_ltp_and_places_marketable_close(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path, hedge_ltp=5.20)
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    _seeded_state(tmp_path)

    context = {
        "index": "NIFTY", "position_ts": "pos1", "exchange": "NFO",
        "hedge_action": "BUY", "qty": 65, "hedge_tsym": "NIFTY28JUL26P24300",
    }
    feed._atom_sl_fired_handler("SL1", {"norenordno": "SL1", "status": "COMPLETE"}, context)

    place_calls = [c for c in api.calls if c[0] == "place_order"]
    assert len(place_calls) == 1
    # closing a BUY-entered hedge means a SELL close
    assert place_calls[0][1]["buy_or_sell"] == "S"

    # AtomState write-back happens automatically inside
    # live_lifecycle.close_hedge_leg itself (state.record_hedge_close_order),
    # not something this handler needs to do separately -- verify it
    # actually reached AtomState, not just placed an order.
    state_path = tmp_path / "atom_state.sqlite"
    state = AtomState(str(state_path))
    ids = state.live_order_ids_for("pos1")
    assert ids["hedge_close_norenordno"] == "HEDGE_CLOSE_1"


def test_atom_handler_no_op_when_no_authenticated_session(monkeypatch, tmp_path):
    _isolate(monkeypatch, tmp_path)
    monkeypatch.setattr(feed, "_api", None)
    feed._atom_sl_fired_handler("SL1", {"norenordno": "SL1", "status": "COMPLETE"}, {"index": "NIFTY"})  # must not raise


def test_atom_handler_skips_close_when_no_captured_ltp_yet(monkeypatch, tmp_path):
    """Hedge strike outside feed.py's currently-subscribed option window
    (or no tick has arrived yet) -- must not fabricate a price."""
    _isolate(monkeypatch, tmp_path, hedge_ltp=None)
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    _seeded_state(tmp_path)

    context = {"index": "NIFTY", "position_ts": "pos1", "exchange": "NFO",
              "hedge_action": "BUY", "qty": 65, "hedge_tsym": "NIFTY28JUL26P24300"}
    feed._atom_sl_fired_handler("SL1", {"norenordno": "SL1", "status": "COMPLETE"}, context)
    assert not any(c[0] == "place_order" for c in api.calls)
