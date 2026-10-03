"""Coverage for feed.py's _tachyon_sl_fired_handler -- the reactive
strike-morphing dispatch (Strategy Morphing / Event-Driven Re-Anchoring) for
Tachyon-opened condor legs. This handler is real and tested, but is NOT
reachable in production yet: nothing calls
tracked_sl_registry.register(..., "TACHYON", ...) because photon/tachyon has
no real broker resting-SL placement anywhere (route_option() there only
prints and returns True -- see feed.py's own comment above
register_sl_fired_handler("TACHYON", ...) for the full explanation). These
tests only cover feed.py's dispatch responsibility (hydrate + call
handle_leg_destroyed with the right args) -- the strike-shift/broker logic
itself is covered by falcon/tests/test_strike_morph.py.

Falcon has no .git of its own but is a real sibling package on disk at
projects/falcon/src; these tests patch falcon.trade_manager.TradeManager
directly rather than mocking a broker session end to end.
"""
import sys

sys.path.insert(0, "/home/trading_ceo/projects/falcon/src")
import falcon.trade_manager as falcon_trade_manager  # noqa: E402

import feed  # noqa: E402
from config import tracked_sl_registry  # noqa: E402


class _FakeApi:
    pass


def test_tachyon_handler_hydrates_and_dispatches_to_falcon(monkeypatch):
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    calls = {}

    class _FakeTradeManager:
        def __init__(self, broker_api=None, state_reader=None):
            calls["broker_api"] = broker_api
            calls["state_reader"] = state_reader

        def hydrate_state(self):
            calls["hydrated"] = True

        def handle_leg_destroyed(self, norenordno, msg, context):
            calls["args"] = (norenordno, msg, context)
            return {"old_symbol": "OLD", "new_symbol": "NEW", "qty": 50}

    monkeypatch.setattr(falcon_trade_manager, "TradeManager", _FakeTradeManager)

    context = {
        "ticker": "NIFTY",
        "profile_name": "Iron Condor",
        "destroyed_symbol": "NIFTY-2026-07-28-24800-PE",
    }
    feed._TIER_SL_FIRED_HANDLERS["TACHYON"](
        "SL1", {"norenordno": "SL1", "status": "COMPLETE"}, context
    )

    assert calls["broker_api"] is api
    assert calls["hydrated"] is True
    assert calls["args"] == (
        "SL1",
        {"norenordno": "SL1", "status": "COMPLETE"},
        context,
    )


def test_tachyon_handler_no_op_when_no_session(monkeypatch):
    monkeypatch.setattr(feed, "_api", None)
    # Must not raise -- and must not even attempt the cross-repo import, or
    # this would blow up regardless of what's patched below.
    feed._TIER_SL_FIRED_HANDLERS["TACHYON"](
        "SL1", {"norenordno": "SL1", "status": "COMPLETE"}, {}
    )


def test_end_to_end_dispatch_through_react_to_tracked_sl_fire(monkeypatch, tmp_path):
    orders_db = tmp_path / "orders.sqlite"
    monkeypatch.setattr(
        tracked_sl_registry, "get_sqlite_capture_path", lambda instrument: orders_db
    )
    api = _FakeApi()
    monkeypatch.setattr(feed, "_api", api)
    calls = {"fired": 0}

    class _FakeTradeManager:
        def __init__(self, broker_api=None, state_reader=None):
            pass

        def hydrate_state(self):
            pass

        def handle_leg_destroyed(self, norenordno, msg, context):
            calls["fired"] += 1
            return {"ok": True}

    monkeypatch.setattr(falcon_trade_manager, "TradeManager", _FakeTradeManager)

    context = {
        "ticker": "NIFTY",
        "profile_name": "Iron Condor",
        "destroyed_symbol": "NIFTY-2026-07-28-24800-PE",
    }
    tracked_sl_registry.register("SL9", "TACHYON", context)
    feed._react_to_tracked_sl_fire({"norenordno": "SL9", "status": "COMPLETE"})
    # idempotent -- a duplicate WS message for the same order must not re-fire
    feed._react_to_tracked_sl_fire({"norenordno": "SL9", "status": "COMPLETE"})

    assert calls["fired"] == 1
