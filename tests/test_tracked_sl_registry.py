"""Coverage for config/tracked_sl_registry.py — the shared SQLite handoff
between any tier (placing a resting SL) and feed.py's WS callback (reacting
when it fires). Added 2026-08-08: monitoring goes through Penguin's one WS,
no per-tier polling; this table is how a tracked order survives the
process boundary (each tier is its own cron-invoked OS process, separate
from feed.py's daemon — no shared Python memory to register a callback
into directly)."""
import sqlite3

from config import tracked_sl_registry as reg


def _isolate_db(monkeypatch, tmp_path):
    """tracked_sl_registry.py does `from config.sqlite_schema import
    get_sqlite_capture_path` — a separate name binding in ITS OWN module
    namespace, not a reference back to config.sqlite_schema's attribute.
    Patching config.sqlite_schema.get_sqlite_capture_path does nothing to
    that binding; must patch `reg.get_sqlite_capture_path` directly (found
    2026-08-08 the hard way — an earlier version of this test patched the
    wrong target and silently wrote real rows into the live production
    capture_orders.sqlite instead of a tmp_path fixture; cleaned up)."""
    db_path = tmp_path / "orders.sqlite"
    monkeypatch.setattr(reg, "get_sqlite_capture_path", lambda instrument: db_path)
    return db_path


def test_register_then_pop_returns_tier_and_context(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    reg.register("SL1", "ATOM", {"position_ts": "pos1", "exchange": "NFO"})
    claimed = reg.pop_if_active("SL1")
    assert claimed == {"tier": "ATOM", "context": {"position_ts": "pos1", "exchange": "NFO"}}


def test_pop_is_idempotent_second_claim_returns_none(monkeypatch, tmp_path):
    """A retried/duplicate WS message for the same fired order must not
    trigger a second hedge-close."""
    _isolate_db(monkeypatch, tmp_path)
    reg.register("SL1", "ATOM", {})
    assert reg.pop_if_active("SL1") is not None
    assert reg.pop_if_active("SL1") is None


def test_pop_untracked_order_returns_none(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    assert reg.pop_if_active("NEVER_TRACKED") is None


def test_unregister_removes_stale_entry(monkeypatch, tmp_path):
    """A TSL ratchet that cancels+replaces the resting SL leaves the OLD
    norenordno's cancellation event with no tracked reaction — must not
    match anything, not even accidentally."""
    _isolate_db(monkeypatch, tmp_path)
    reg.register("SL1", "ATOM", {})
    reg.unregister("SL1")
    assert reg.pop_if_active("SL1") is None


def test_register_overwrites_same_norenordno(monkeypatch, tmp_path):
    _isolate_db(monkeypatch, tmp_path)
    reg.register("SL1", "ATOM", {"qty": 65})
    reg.register("SL1", "ATOM", {"qty": 130})  # re-registered with updated context
    assert reg.pop_if_active("SL1") == {"tier": "ATOM", "context": {"qty": 130}}


def test_schema_creates_table_once_idempotently(monkeypatch, tmp_path):
    db_path = _isolate_db(monkeypatch, tmp_path)
    reg.register("SL1", "ATOM", {})
    reg.register("SL2", "PROTON", {})
    conn = sqlite3.connect(str(db_path))
    rows = conn.execute("SELECT norenordno, tier, status FROM tracked_resting_sls ORDER BY norenordno").fetchall()
    conn.close()
    assert rows == [("SL1", "ATOM", "ACTIVE"), ("SL2", "PROTON", "ACTIVE")]
