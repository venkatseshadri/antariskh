"""Coverage for feed.py's reactive SL-fired dispatch (_react_to_tracked_sl_fire
/ register_sl_fired_handler) — added 2026-08-08. Does NOT exercise
_write_order_update's own SQLite persistence (that's the pre-existing,
unchanged path) — only the new dispatch this calls after persisting.
Every scenario here must be a safe no-op or a clean dispatch, never a
raised exception, since this runs inside the live WS callback thread for
every instrument/tier at once."""
import feed
from config import tracked_sl_registry as reg


def _isolate_db(monkeypatch, tmp_path):
    """See test_tracked_sl_registry.py's _isolate_db docstring — must patch
    `reg.get_sqlite_capture_path` (the name tracked_sl_registry.py itself
    imported), not config.sqlite_schema's."""
    db_path = tmp_path / "orders.sqlite"
    monkeypatch.setattr(reg, "get_sqlite_capture_path", lambda instrument: db_path)


def test_dispatches_to_registered_handler_on_complete(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    calls = []
    feed.register_sl_fired_handler("ATOM", lambda ordno, msg, ctx: calls.append((ordno, ctx)))
    reg.register("SL1", "ATOM", {"position_ts": "pos1"})
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})
    assert calls == [("SL1", {"position_ts": "pos1"})]


def test_duplicate_ws_message_does_not_fire_twice(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    calls = []
    feed.register_sl_fired_handler("ATOM", lambda ordno, msg, ctx: calls.append(ordno))
    reg.register("SL1", "ATOM", {})
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})
    assert calls == ["SL1"]


def test_untracked_order_is_a_silent_no_op(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    feed._react_to_tracked_sl_fire({"norenordno": "NEVER_TRACKED", "status": "COMPLETE"})  # must not raise


def test_non_complete_status_is_ignored(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    calls = []
    feed.register_sl_fired_handler("ATOM", lambda ordno, msg, ctx: calls.append(ordno))
    reg.register("SL1", "ATOM", {})
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "OPEN"})
    assert calls == []
    assert reg.pop_if_active("SL1") is not None  # still active, untouched


def test_unregistered_tier_logs_and_does_not_raise(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    reg.register("SL1", "SOME_FUTURE_TIER", {})
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})  # must not raise


def test_handler_exception_is_isolated_from_the_ws_callback(monkeypatch, tmp_path):
    """The single most important guarantee here: a broken handler must
    never propagate out of this function — this runs inside the live WS
    callback thread for every instrument, not just the tier whose handler
    broke."""
    _isolate_db(monkeypatch, tmp_path)

    def broken(ordno, msg, ctx):
        raise RuntimeError("boom")

    feed.register_sl_fired_handler("ATOM", broken)
    reg.register("SL1", "ATOM", {})
    feed._react_to_tracked_sl_fire({"norenordno": "SL1", "status": "COMPLETE"})  # must not raise


def test_missing_norenordno_is_a_no_op(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    feed._react_to_tracked_sl_fire({"status": "COMPLETE"})  # must not raise
