"""Shared registry: which resting SL orders are being watched for an
auto-close-hedge reaction, keyed by norenordno. Added 2026-08-08 per
direction: monitoring/observation goes through Penguin's one WS
(order_update_callback) — no per-tier polling — and when a tracked SL
fires, the reaction (closing the hedge) is a plain REST call, never
something routed through the WS itself.

Lives in the same ORDERS db (capture_orders.sqlite) `order_updates` already
uses — one file, one source, no new DB location to reason about. A raw
sqlite3 write, deliberately not importing anything from this repo's own
Trader hierarchy — the writer (any tier, in antariksh OR ATOM's separate
repo/process) only needs this file's path, not a Python dependency on
whichever process reads and reacts to it (feed.py).

`context` is opaque here — whatever the reacting tier's own handler needs
(position_ts, exchange, hedge_action, qty, limit_price, etc.), passed
through as JSON, not interpreted by this module or by feed.py's dispatch
loop.
"""
import json
import sqlite3
from datetime import datetime, timezone

from config.sqlite_schema import get_sqlite_capture_path


def init_tracked_sl_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tracked_resting_sls (
            norenordno   TEXT PRIMARY KEY,
            tier         TEXT NOT NULL,
            context_json TEXT NOT NULL,
            status       TEXT NOT NULL DEFAULT 'ACTIVE',
            created_at   TEXT NOT NULL
        )
    """)
    conn.commit()


def _connect() -> sqlite3.Connection:
    path = get_sqlite_capture_path("ORDERS")
    conn = sqlite3.connect(str(path))
    init_tracked_sl_schema(conn)
    return conn


def register(norenordno: str, tier: str, context: dict) -> None:
    """Call right after a resting SL places successfully. `tier` must match
    a handler registered with feed.py's `register_sl_fired_handler` for the
    reaction to actually fire — an unregistered tier just gets logged and
    skipped (see feed.py's `_react_to_tracked_sl_fire`), never raises here
    or there."""
    conn = _connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO tracked_resting_sls "
            "(norenordno, tier, context_json, status, created_at) VALUES (?,?,?,?,?)",
            (norenordno, tier, json.dumps(context), "ACTIVE",
             datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def unregister(norenordno: str) -> None:
    """Call if the tracked SL is cancelled/replaced before firing (e.g. a
    TSL ratchet moves it to a new norenordno) — stops a stale entry from
    ever matching a later, unrelated order event that happens to reuse... a
    norenordno can't actually be reused by the broker, but a cancelled
    order's own terminal status update should not trigger a phantom
    hedge-close either."""
    conn = _connect()
    try:
        conn.execute("DELETE FROM tracked_resting_sls WHERE norenordno = ?", (norenordno,))
        conn.commit()
    finally:
        conn.close()


def pop_if_active(norenordno: str) -> dict | None:
    """Atomically claim a tracked order for reaction: marks it REACTED and
    returns {"tier":..., "context":...} if it was ACTIVE, else None
    (never tracked, already reacted, or a duplicate WS message for the same
    fire — Shoonya's order-update channel can and does re-deliver). This is
    what makes the reaction idempotent — a retried/duplicate message for an
    already-reacted order is a safe no-op, not a second hedge-close order."""
    conn = _connect()
    try:
        cur = conn.execute(
            "SELECT tier, context_json FROM tracked_resting_sls "
            "WHERE norenordno = ? AND status = 'ACTIVE'", (norenordno,))
        row = cur.fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE tracked_resting_sls SET status = 'REACTED' WHERE norenordno = ?",
            (norenordno,))
        conn.commit()
        return {"tier": row[0], "context": json.loads(row[1])}
    finally:
        conn.close()
