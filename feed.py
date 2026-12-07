#!/usr/bin/env python3
"""
feed.py — Thin WebSocket producer. One process, one Shoonya WebSocket session.
Subscribes to all instruments once at start. Publishes normalized bars to Redis.
No persistence. No aggregation. Pure pass-through.

Architecture:
  Shoonya WebSocket → normalize() → LPUSH feed:{instrument} → LTRIM (7-day cap)

Option feed: subscribes to NIFTY weekly ATM ±5 strikes on first tick.
Rebalances window when NIFTY spot crosses ±50 strike boundary.
Latest option LTPs published to feed:{instrument}:options:ltp Redis hash (one field per strike).

Runs 09:14→23:35 Mon–Fri (superset window for NSE/BSE + MCX).
Window filter in on_tick drops ticks outside each instrument's market hours.
"""

import os
import sys
import json
import re
import time
import yaml
import logging
import zmq
from datetime import datetime, time as dtime, timezone, timedelta
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

LOG_DIR = PROJECT_ROOT / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [feed] %(levelname)s %(message)s",
)
log = logging.getLogger("feed")

# ── Shoonya API path ─────────────────────────────────────────────────────────
SHOONYA_DIR = Path("/home/trading_ceo/projects/python-trader/Shoonya_oAuthAPI-py")
sys.path.insert(0, str(SHOONYA_DIR))
# trading_ceo has an older NorenRestApiPy without injectOAuthHeader.
# Root's site-packages has the correct version.
sys.path.insert(0, "/usr/local/lib/python3.12/dist-packages")
from api_helper import NorenApiPy

sys.path.insert(0, str(PROJECT_ROOT))
from config.sqlite_schema import open_capture_db, init_order_updates_schema, get_sqlite_capture_path
from consumers.instrument_consumer import BarAggregator as _MultiTFBarAggregator

CRED_FILE = SHOONYA_DIR / "cred.yml"
INSTRUMENTS_FILE = PROJECT_ROOT / "config" / "instruments.yaml"

LIVE_DIR = PROJECT_ROOT / "data" / "live"
LIVE_DIR.mkdir(parents=True, exist_ok=True)

_1min_logs: dict = {}  # instrument → file handle
_1min_logs_day: str = ""  # rotate at midnight

# ── ZMQ IPC for FALCON ───────────────────────────────────────────────────────────
# BUG FIX (Oct 30, found while verifying a new equity-watchlist feature):
# a ZMQ PUB socket bound to a Unix IPC path leaves the socket FILE on disk
# after the process exits/restarts - a plain file, not auto-cleaned by the
# OS like a TCP port is. The next process's bind() then fails with
# "Address already in use" even though the OLD process is completely gone,
# silently disabling ALL tick publishing (pub_ticks=None) on every restart
# since this was introduced - confirmed in logs going back to Oct 7.
# Fix: remove any stale socket file for OUR OWN ipc:// paths before
# binding (safe - these are PUB sockets we exclusively own/create; if a
# genuinely different live process held them, bind() would still legitimately
# fail after the stale file is gone, which is the correct behavior anyway).
for _ipc_path in ("/tmp/falcon_ticks.ipc", "/tmp/falcon_orders.ipc"):
    try:
        if os.path.exists(_ipc_path):
            os.remove(_ipc_path)
    except Exception as _e:
        log.warning(f"Could not remove stale ZMQ IPC socket file {_ipc_path}: {_e}")

try:
    _zmq_ctx = zmq.Context()
    pub_ticks = _zmq_ctx.socket(zmq.PUB)
    pub_ticks.bind("ipc:///tmp/falcon_ticks.ipc")
    pub_orders = _zmq_ctx.socket(zmq.PUB)
    pub_orders.bind("ipc:///tmp/falcon_orders.ipc")
    log.info("ZMQ PUB sockets bound to /tmp/falcon_*.ipc")
except Exception as e:
    log.error(f"ZMQ init failed: {e}")
    pub_ticks = None
    pub_orders = None


def load_instruments() -> dict:
    with open(INSTRUMENTS_FILE) as f:
        return yaml.safe_load(f)


EQUITY_UNIVERSE = [
    "HDFCBANK",
    "ICICIBANK",
    "SBIN",
    "AXISBANK",
    "KOTAKBANK",
    "INDUSINDBK",
    "BANKBARODA",
    "PNB",
    "FEDERALBNK",
    "AUBANK",
    "BAJFINANCE",
    "BAJAJFINSV",
    "SHRIRAMFIN",
    "CHOLAFIN",
    "HDFCLIFE",
    "SBILIFE",
    "INFY",
    "TCS",
    "HCLTECH",
    "WIPRO",
    "TECHM",
    "LTIM",
    "RELIANCE",
    "ONGC",
    "BPCL",
    "IOC",
    "COALINDIA",
    "NTPC",
    "POWERGRID",
    "TATAPOWER",
    "TATASTEEL",
    "JSWSTEEL",
    "HINDALCO",
    "VEDL",
    "SAIL",
    "MARUTI",
    "MM",
    "M&M",
    "TATAMOTORS",
    "TMPV",
    "BAJAJ-AUTO",
    "EICHERMOT",
    "HEROMOTOCO",
    "SUNPHARMA",
    "DRREDDY",
    "CIPLA",
    "DIVISLAB",
    "APOLLOHOSP",
    "HINDUNILVR",
    "ITC",
    "NESTLEIND",
    "BRITANNIA",
    "TATACONSUM",
    "LT",
    "ADANIENT",
    "ADANIPORTS",
    "ULTRACEMCO",
    "GRASIM",
    "BHARTIARTL",
    "TITAN",
    "ASIANPAINT",
    "TRENT",
    "BEL",
    "HAL",
]

EQUITY_MASTER_ALIASES = {"TATAMOTORS": "TMPV", "LTIM": "LTM", "MM": "M&M"}


def resolve_equity_watchlist() -> list:
    """Resolve the Kronos spot universe to NSE EQ tokens from the broker master.
    Downloads the NSE master if missing. Never raises; returns [] on failure."""
    try:
        import csv
        from config.token_resolver import _download_master

        path = _download_master("NSE")
        with open(path) as f:
            rows = list(csv.DictReader(f))
        by_symbol = {r["Symbol"].strip(): r for r in rows if r.get("Instrument") == "EQ"}
        out = []
        seen = set()
        for name in EQUITY_UNIVERSE:
            row = by_symbol.get(EQUITY_MASTER_ALIASES.get(name, name))
            if not row:
                continue
            tok = str(row["Token"])
            if tok in seen:
                continue
            seen.add(tok)
            out.append({"name": name, "exchange": "NSE", "token": tok})
        return out
    except Exception as e:
        log.warning(
            f"resolve_equity_watchlist failed ({e}) - no equity watchlist (non-fatal, additive only)"
        )
        return []


def load_creds() -> dict:
    with open(CRED_FILE) as f:
        return yaml.safe_load(f)


IST = timezone(timedelta(hours=5, minutes=30))


def is_within_window(open_time: str, close_time: str) -> bool:
    now = datetime.now(IST).strftime("%H:%M")
    return open_time <= now <= close_time


def normalize(msg: dict, instrument: str) -> dict:
    # DATA-LEAK BUG FIX (Oct 28): In Shoonya WebSockets, 'o', 'h', 'l' represent
    # the entire TRADING DAY'S cumulative open, high, and low - NOT the tick's
    # price. If 'h' and 'l' are mapped to tick open/high/low, the newly-initialized
    # 1-min (and rolled 15-min) candle immediately inherits the day's extremes.
    # A single tick's OHLC must strictly be the tick's traded price (lp).
    lp = float(msg.get("lp", 0) or 0)
    return {
        "timestamp": datetime.now(IST).isoformat(),
        "instrument": instrument,
        "open": lp,
        "high": lp,
        "low": lp,
        "close": lp,  # websocket sends LTP as 'lp'
        # VOLUME BUG FIX (2026-11-09): 'v' is NorenApi's running CUMULATIVE DAY volume,
        # same field group as 'o'/'h'/'l' (already proven day-cumulative by the fix above) -
        # not a per-tick delta. Per the official touchline docs, a 'tf' update only includes
        # fields that changed, so a tick with no volume movement can omit 'v' entirely.
        # Pass the raw value through (None if absent) and let bucket_minute() carry it
        # forward + diff it into real per-minute volume, instead of defaulting a missing
        # field to 0 and then summing a cumulative number across ticks (which both
        # understates on gaps and wildly overstates by re-adding the day total repeatedly).
        "cum_volume": msg.get("v"),
        "ltp": lp,
        "day_open": float(msg.get("o", 0) or 0),
        "day_high": float(msg.get("h", 0) or 0),
        "day_low": float(msg.get("l", 0) or 0),
    }


_minute_bars = {}  # instrument → in-progress 1-min OHLCV bar
_last_cum_vol = {}  # instrument → last known cumulative day volume (carried across tick gaps)
_bar_start_cum_vol = {}  # instrument → cumulative day volume at the start of the in-progress bar


def bucket_minute(instrument: str, tick: dict) -> dict | None:
    """Fold a tick into the instrument's current 1-min bar.

    Returns the completed bar when the minute rolls over (i.e. the first tick of
    a new minute arrives), else None. One in-progress bar held per instrument.
    """
    minute = tick["timestamp"][:16]  # YYYY-MM-DDTHH:MM
    ltp = tick.get("close", 0) or 0
    # Drop price-less ticks (lp=0): folding 0 into the bar permanently locks
    # low=min(0,·)=0 (high=max recovers, low never does) — corrupted low on
    # ~87% of bars, poisoning ATR/SuperTrend/pivots. A tick with no last price
    # carries no OHLC observation. (Caught by PORCUPINE 2026-06-05.)
    if ltp <= 0:
        return None
    # Resolve this tick's cumulative day volume, carrying the last known value forward
    # when this specific 'tf' update omitted 'v' (see normalize()).
    cum = tick.get("cum_volume")
    if cum is None:
        cum = _last_cum_vol.get(instrument, 0.0)
    else:
        cum = float(cum)
        _last_cum_vol[instrument] = cum
    cur = _minute_bars.get(instrument)
    if cur is not None and minute == cur["timestamp"][:16]:
        cur["high"] = max(cur["high"], ltp)
        cur["low"] = min(cur["low"], ltp)
        cur["close"] = ltp
        cur["volume"] = max(0.0, cum - _bar_start_cum_vol.get(instrument, cum))
        cur["ltp"] = ltp
        return None
    completed = cur  # None on first tick; previous bar on minute rollover
    _bar_start_cum_vol[instrument] = cum  # the new bar counts volume from here
    _minute_bars[instrument] = {
        "timestamp": minute + ":00",
        "instrument": instrument,
        "open": ltp,
        "high": ltp,
        "low": ltp,
        "close": ltp,
        "volume": 0.0,
        "ltp": ltp,
    }
    return completed


# ── Order-flow RECORDING (owner 2026-12-07) ───────────────────────────────────
# Futures only: split each minute's volume into buyer- / seller-initiated by the tick rule
# (price up = buy, down = sell, unchanged = same side as the last move; no move seen yet = unk).
# Written to data/live/<NAME>_orderflow.log; nothing reads it yet (CVD study later).
# ponytail: broker ticks are bundled snapshots (~1-4/s), so ~15-25% of volume lands on the
# wrong side - only use it summed over 1-3 min. Like the 1-min bars, a minute is written when
# the next minute's first tick arrives (the session's last minute is not written).
_flow = {}  # instrument -> state


def flow_tick(instrument: str, minute: str, lp: float, cum) -> dict | None:
    """Fold one futures tick (minute 'YYYY-MM-DDTHH:MM', lp, cumulative day volume or None).
    Returns the finished minute {minute, buy, sell, unk, ticks} when a new minute starts, else None."""
    st = _flow.get(instrument)
    if st is None:
        st = _flow[instrument] = {"minute": minute, "buy": 0.0, "sell": 0.0, "unk": 0.0, "ticks": 0,
                                  "last_lp": None, "last_cum": None, "side": None}
    done = None
    if minute != st["minute"]:
        done = {k: st[k] for k in ("minute", "buy", "sell", "unk", "ticks")}
        st.update(minute=minute, buy=0.0, sell=0.0, unk=0.0, ticks=0)
    if lp and lp > 0:
        if st["last_lp"] is not None and lp != st["last_lp"]:
            st["side"] = "buy" if lp > st["last_lp"] else "sell"
        st["last_lp"] = lp
    if cum is not None:
        cum = float(cum)
        if st["last_cum"] is not None and cum > st["last_cum"]:
            st[st["side"] or "unk"] += cum - st["last_cum"]
        st["last_cum"] = cum
    st["ticks"] += 1
    return done


_flow_logs = {}


def _write_orderflow(instrument: str, rec: dict):
    """Append 'minute|instrument|buy|sell|unk|ticks' to data/live/<instrument>_orderflow.log."""
    f = _flow_logs.get(instrument)
    if f is None:
        f = _flow_logs[instrument] = open(LIVE_DIR / f"{instrument}_orderflow.log", "a", buffering=1)
    f.write(f"{rec['minute']}:00|{instrument}|{rec['buy']:.0f}|{rec['sell']:.0f}|{rec['unk']:.0f}|{rec['ticks']}\n")


_INSTRUMENT_CONTRACT = {}
_INSTRUMENT_EXPIRIES = {}


def build_token_map(instruments: list) -> dict:
    return {(cfg["exchange"], cfg["token"]): cfg["name"] for cfg in instruments}


def build_subscriptions(config: dict) -> list:
    """Flatten config into list of dicts; resolves product_root → token+tsym."""
    from config.token_resolver import TokenResolver, master_age_days

    for exchange in ("NFO", "BFO"):
        age = master_age_days(exchange)
        if age is None:
            log.warning(f"{exchange} scrip master missing — resolver will download fresh")
        elif age > 1:
            log.warning(
                f"{exchange} scrip master is {age}d stale (refresh_scrip_master.sh cron "
                f"may have failed) — resolving contracts off stale expiry/lot-size data"
            )

    resolver = TokenResolver()
    subs = []
    for sect in ("spot", "futures", "mcx"):
        for item in config.get(sect, []):
            item = dict(item)
            if "product_root" in item:
                contract = resolver.resolve_nearest_future(item["product_root"], item["exchange"])
                item["token"] = contract["token"]
                item["tsym"] = contract["tsym"]
                _INSTRUMENT_CONTRACT[item["name"]] = contract["tsym"]
                _INSTRUMENT_EXPIRIES[item["name"]] = contract["expiry"]
                del item["product_root"]
            subs.append(item)

    # Persist resolved contracts for cross-process readers (T16 data_health sentinel)
    _write_resolved_contracts()

    return subs


def _write_resolved_contracts():
    import json
    import tempfile

    data = {}
    for name, expiry in _INSTRUMENT_EXPIRIES.items():
        data[name] = {
            "tsym": _INSTRUMENT_CONTRACT.get(name, ""),
            "expiry": expiry.isoformat() if hasattr(expiry, "isoformat") else str(expiry),
        }
    path = LIVE_DIR / "resolved_contracts.json"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile(
            mode="w", suffix=".json", dir=str(path.parent), delete=False
        )
        try:
            json.dump(data, tmp)
            tmp.flush()
            tmp.close()
            Path(tmp.name).rename(path)
        except Exception:
            Path(tmp.name).unlink(missing_ok=True)
            raise
    except Exception as e:
        log.warning(f"Failed to write resolved_contracts: {e}")


def _write_feed_heartbeat(instrument: str, ts: str):
    """Write feed heartbeat to file every 60s (DataHealth reads this)."""
    path = LIVE_DIR / f"feed_{instrument}.heartbeat"
    now = time.time()
    if hasattr(_write_feed_heartbeat, "_last") and instrument in _write_feed_heartbeat._last:
        if now - _write_feed_heartbeat._last[instrument] < 60:
            return
    if not hasattr(_write_feed_heartbeat, "_last"):
        _write_feed_heartbeat._last = {}
    _write_feed_heartbeat._last[instrument] = now
    path.write_text(ts)


_MCX_INSTRUMENTS = {
    "GOLD",
    "SILVERMIC",
    "CRUDEOILM",
    "NATGASMINI",
    "ZINCMINI",
    "LEADMINI",
    "ALUMINI",
}


def _log_instrument(instrument: str) -> str:
    return "MCX" if instrument in _MCX_INSTRUMENTS else instrument


def _write_1min_log(instrument: str, bar: dict):
    """Append completed 1-min bar to live log file. Rotates at midnight."""
    global _1min_logs, _1min_logs_day

    log_instrument = _log_instrument(instrument)
    today_str = datetime.now(IST).strftime("%Y%m%d")
    if today_str != _1min_logs_day:
        for f in _1min_logs.values():
            f.close()
        _1min_logs.clear()
        _1min_logs_day = today_str

    if log_instrument not in _1min_logs:
        path = LIVE_DIR / f"{log_instrument}_1min.log"
        _1min_logs[log_instrument] = open(path, "a", buffering=1)

    line = (
        f"{bar['timestamp']}|{bar['instrument']}|"
        f"{bar['open']}|{bar['high']}|{bar['low']}|{bar['close']}|{bar['volume']}\n"
    )
    _1min_logs[log_instrument].write(line)


_capture_dbs = {}


def _get_capture_db(instrument: str):
    # autocommit=True so the explicit BEGIN IMMEDIATE below owns the txn
    # (busy_timeout honored on write-lock acquisition — PENGUIN_ENRICHER_LOCK_FIX.md)
    if instrument not in _capture_dbs:
        _capture_dbs[instrument] = open_capture_db(instrument, autocommit=True)
    return _capture_dbs[instrument]


_orders_db = None

# The authenticated Shoonya session — set once in main() right after
# NorenApiPy() is constructed there, never reassigned to a new object after
# that (reconnects re-authenticate the SAME object in place, see main()'s
# _authenticate/reconnect loop), so this module-level reference stays valid
# for the process's whole lifetime. Added 2026-08-08 so a reactive
# SL-fired handler (see register_sl_fired_handler below) can place its
# close-hedge REST call using Penguin's one session — the same session
# every tier's monitoring already goes through — without needing its own
# broker login. None until main() runs; a handler firing before that (e.g.
# under test, or a startup-race in production) must check for it.
_api = None


def _get_orders_db():
    """Dedicated 'ORDERS' pseudo-instrument DB (capture_orders.sqlite) — not tied
    to any single instrument's own capture DB, since one order can be NIFTY,
    SENSEX, or MCX."""
    global _orders_db
    if _orders_db is None:
        _orders_db = open_capture_db("ORDERS", autocommit=True)
        init_order_updates_schema(_orders_db)
    return _orders_db


def _write_order_update(msg: dict):
    """order_update_callback — one broker order-status event. Never raises: a
    write failure here must never take down the WebSocket thread (same discipline
    as _write_1min_sqlite/_persist_bar_and_options)."""
    try:
        db = _get_orders_db()
        # BUG FIX (Oct 28, found via a broken postmortem): this used to
        # store msg["prc"] - the REQUESTED order price (often "0.00" for
        # MKT orders, since market orders don't carry a limit price) - not
        # the actual execution price. On a COMPLETE/Fill event, the broker's
        # real fill price is in "avgprc" (the running average fill price for
        # this order) or "flprc" (this specific partial-fill's price).
        # Confirmed live: a real Rs14,470.23 fill was being recorded as
        # prc=0.00, making every postmortem/P&L reconstruction built on this
        # table silently wrong for any MKT order. Prefer avgprc > flprc > prc.
        actual_fill_price = msg.get("avgprc") or msg.get("flprc") or msg.get("prc")
        db.execute(
            "INSERT OR REPLACE INTO order_updates "
            "(norenordno, uid, actid, exch, tsym, trantype, qty, prc, status, "
            "reporttype, raw_json, received_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                msg.get("norenordno"),
                msg.get("uid"),
                msg.get("actid"),
                msg.get("exch"),
                msg.get("tsym"),
                msg.get("trantype"),
                int(msg["qty"]) if msg.get("qty") else None,
                float(actual_fill_price) if actual_fill_price else None,
                msg.get("status"),
                msg.get("reporttype"),
                json.dumps(msg),
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        db.commit()
        if pub_orders:
            pub_orders.send_json(msg, zmq.NOBLOCK)
        log.info(
            f"ORDER_UPDATE norenordno={msg.get('norenordno')} "
            f"tsym={msg.get('tsym')} status={msg.get('status')} "
            f"reporttype={msg.get('reporttype')}"
        )
    except Exception as e:
        log.warning(f"Order-update write failed: {e} | msg={msg}")

    _react_to_tracked_sl_fire(msg)


# ── Reactive hedge-close: WS-driven, no per-tier polling — 2026-08-08 ────────
# Monitoring is always through Penguin's one WS (this callback IS that);
# placing the actual close order is always a separate REST call, never
# through the WS itself. tracked_sl_registry.py is the shared handoff (a
# SQLite table, not an in-memory registry) because each tier runs as its own
# OS process — cron-invoked, separate from this daemon — so there's no
# shared Python memory to register a callback into directly. A tier calls
# tracked_sl_registry.register() right after successfully placing a resting
# SL; this process claims it (pop_if_active, idempotent — a duplicate WS
# message for an already-reacted order is a safe no-op) and dispatches to
# whichever handler that tier registered below.
#
# NOT wired to a real handler yet — `api` (the authenticated broker session
# the close REST call needs) is a local variable inside this file's
# connection loop today, not accessible from a plain module-level function.
# That needs fixing first (module-level `_api` set once on authenticate,
# same pattern _get_orders_db already uses for its own lazy-init global) —
# flagged here rather than guessed at, since a wrong guess on the live
# capture process's own session object is exactly the kind of mistake that
# takes down data flow for every tier at once, not just the one hedge-close
# it was meant to help.
from config import tracked_sl_registry  # noqa: E402

_TIER_SL_FIRED_HANDLERS: dict[str, "callable"] = {}


def register_sl_fired_handler(tier: str, handler) -> None:
    """handler(norenordno: str, msg: dict, context: dict) -> None. Called
    from THIS WS callback thread the moment a tracked resting SL for `tier`
    shows status=='COMPLETE' — must not raise (wrapped below regardless,
    matching _write_order_update's own discipline) and should place its
    close-hedge REST call directly, not queue or defer it."""
    _TIER_SL_FIRED_HANDLERS[tier] = handler


def _react_to_tracked_sl_fire(msg: dict) -> None:
    if msg.get("status") != "COMPLETE":
        return
    norenordno = msg.get("norenordno")
    if not norenordno:
        return
    try:
        claimed = tracked_sl_registry.pop_if_active(norenordno)
        if claimed is None:
            return  # not tracked, or already reacted (duplicate WS message)
        handler = _TIER_SL_FIRED_HANDLERS.get(claimed["tier"])
        if handler is None:
            log.warning(
                f"No SL-fired handler registered for tier={claimed['tier']} (norenordno={norenordno})"
            )
            return
        handler(norenordno, msg, claimed["context"])
    except Exception as e:
        log.warning(f"SL-fired reaction failed for norenordno={norenordno}: {e}")


_ATOM_STATE_PATH = {
    "NIFTY": "/home/trading_ceo/projects/atom/data/atom_state.sqlite",
    "SENSEX": "/home/trading_ceo/projects/atom/data/atom_state_sensex.sqlite",
}


def _atom_sl_fired_handler(norenordno: str, msg: dict, context: dict) -> None:
    """Closes ATOM's hedge leg the moment its short's resting SL fires —
    deliberately marketable, not limit-then-wait-then-escalate: a fully
    automated WS-reactive path has no natural "has it been too long yet"
    signal (that's inherently time-based, not event-based — WS tells you
    what happened, not that nothing has happened for N seconds), so this
    takes the same fallback live_lifecycle.escalate_hedge_close_to_market
    already treats as correct once patience runs out, immediately, trading
    a little theta edge for certainty and zero added polling.

    Cross-repo import of ATOM's own classes happens HERE, not at feed.py
    module load — a broken/missing ATOM checkout can only ever affect this
    one reaction (caught by _react_to_tracked_sl_fire's own try/except),
    never feed.py's own startup or any other instrument's data flow."""
    if _api is None:
        log.warning(
            f"ATOM SL-fired handler: no authenticated session yet, skipping norenordno={norenordno}"
        )
        return
    import sqlite3
    import sys

    sys.path.insert(0, "/home/trading_ceo/projects/atom/src")
    from atom.elements import AtomTrader
    from atom.atom_state import AtomState
    from atom.order_updates_reader import OrderUpdatesReader

    state = AtomState(_ATOM_STATE_PATH[context["index"]])
    reader = OrderUpdatesReader(str(get_sqlite_capture_path("ORDERS")))
    trader = AtomTrader(_api, reader=reader, mode="LIVE")

    # Fresh hedge price from Penguin's OWN already-flowing option capture
    # (option_prices, the same WS-fed table _persist_bar_and_options writes)
    # — no REST quote lookup, no broker token needed, just the tsym already
    # known at entry time. Monitoring stays WS-sourced end to end; only the
    # close itself is a REST call (2026-08-08 direction).
    capture_db = get_sqlite_capture_path(context["index"])
    conn = sqlite3.connect(f"file:{capture_db}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT ltp FROM option_prices WHERE tsym = ? ORDER BY timestamp DESC LIMIT 1",
            (context["hedge_tsym"],),
        ).fetchone()
    finally:
        conn.close()
    ltp = row[0] if row and row[0] else None
    if not ltp:
        log.warning(
            f"ATOM SL-fired handler: no captured ltp for hedge tsym={context.get('hedge_tsym')}, skipping close (norenordno={norenordno})"
        )
        return

    result = trader.close_hedge_leg(
        state,
        context["position_ts"],
        context["exchange"],
        context["hedge_action"],
        context["qty"],
        limit_price=None,
        ltp=ltp,
    )
    log.info(
        f"ATOM reactive hedge-close: norenordno={norenordno} position_ts={context['position_ts']} result={result}"
    )


register_sl_fired_handler("ATOM", _atom_sl_fired_handler)


def _overnight_sl_fired_handler(tier: str, trader_cls_name: str):
    """Shared handler builder for NEUTRON/PROTON — both confirmed live on
    Shoonya 2026-08-08 (same session Penguin holds). Places the reactive
    hedge-close via elements.close_hedge_only (no cross-repo import needed,
    elements.py lives in this repo) but deliberately does NOT write back to
    the tier's own state file (Neutron: plain JSON cycle file; Proton:
    state["orbiter_position"]) — the existing poll-based
    resting_sl_fired_unreconciled check halts on the NEXT tick regardless,
    since it only checks the short leg's qty, not the hedge. This handler's
    real value is speed (closing the hedge within seconds, not up to a
    15-min poll gap — the exposure window the 2026-08-06/07 incident sat in)
    and reduced risk (hedge isn't left naked to price/theta for that gap),
    not eliminating the halt-for-human step. Writing state back safely is
    deliberately deferred — HALT_STRANDED_LEGS finding an already-flat
    position is a fast human confirm-and-clear, not a live-order risk."""

    def handler(norenordno: str, msg: dict, context: dict) -> None:
        if _api is None:
            log.warning(
                f"{tier} SL-fired handler: no authenticated session yet, skipping norenordno={norenordno}"
            )
            return
        import sqlite3
        import elements as el

        trader_cls = getattr(el, trader_cls_name)
        trader = trader_cls(_api, broker="SHOONYA", mode="LIVE")

        capture_db = get_sqlite_capture_path(context["instrument"])
        conn = sqlite3.connect(f"file:{capture_db}?mode=ro", uri=True)
        try:
            row = conn.execute(
                "SELECT ltp FROM option_prices WHERE tsym = ? ORDER BY timestamp DESC LIMIT 1",
                (context["hedge_tsym"],),
            ).fetchone()
        finally:
            conn.close()
        ltp = row[0] if row and row[0] else None
        if not ltp:
            log.warning(
                f"{tier} SL-fired handler: no captured ltp for hedge tsym={context.get('hedge_tsym')}, skipping close (norenordno={norenordno})"
            )
            return

        side = {
            "legs": {
                "hedge": {
                    "exchange": context["exchange"],
                    "tsym": context["hedge_tsym"],
                    "token": None,
                },
                "short": {"exchange": context["exchange"], "tsym": None, "token": None},
            }
        }
        result = el.close_hedge_only(trader, side, context["qty"], ltp, f"{tier}_REACTIVE")
        log.info(
            f"{tier} reactive hedge-close: norenordno={norenordno} instrument={context.get('instrument')} side={context.get('side_name')} result={result}"
        )

        hedge_order = result.get("orders", {}).get("hedge")
        is_acc = False
        noren = None
        if hedge_order:
            if isinstance(hedge_order, dict):
                is_acc = hedge_order.get("is_api_accepted", False)
                noren = hedge_order.get("norenordno")
            else:
                is_acc = getattr(hedge_order, "is_api_accepted", False)
                noren = getattr(hedge_order, "broker_order_id", None)

        if is_acc:
            _write_reactively_closed_marker(
                tier,
                context,
                {
                    "hedge_close_norenordno": noren,
                    "hedge_close_ok": True,
                    "closed_at": datetime.now(timezone.utc).isoformat(),
                },
            )
        else:
            log.warning(
                f"{tier} reactive hedge-close: hedge order did not confirm ok, NOT marking state (norenordno={norenordno}, result={result}) — next poll tick will halt for a human, same as before this mechanism existed"
            )

    return handler


_NEUTRON_STATE_PATH_FMT = "/home/trading_ceo/projects/neutron/data/neutron/monthly_neutron_{instrument}_live_state.json"  # renamed/relocated 2026-09-02, see docs/neutron_oop_refactor.md
_PROTON_STATE_PATH = "/home/trading_ceo/projects/antariksh/data/proton/proton_live_state.json"
_HYDROGEN_STATE_PATH_FMT = "/home/trading_ceo/projects/antariksh/data/hydrogen/hydrogen_ic_pilot_orbiter_{instrument}_live_state.json"


def _write_reactively_closed_marker(tier: str, context: dict, marker: dict) -> None:
    """Marks the closed side in the tier's own state file with
    `reactively_closed` — monthly_ic_pilot_orbiter.py's/proton_live.py's
    poll-based reconciliation (2026-08-08) checks this before halting, and
    finalizes cleanly instead when present. Two different state-file shapes
    (Neutron: the file itself IS the cycle dict; Proton: the file has an
    `orbiter_position` key wrapping the cycle) — both share the same
    put/call side-dict shape underneath. Best-effort: a write failure here
    just means the next poll tick halts for a human instead of finalizing
    automatically, same as before this mechanism existed — never allowed
    to affect the close order that already happened."""
    try:
        if tier == "NEUTRON":
            path = Path(_NEUTRON_STATE_PATH_FMT.format(instrument=context["instrument"].lower()))
            if not path.exists():
                log.warning(
                    f"NEUTRON reactive marker: state file not found ({path}), skipping write-back"
                )
                return
            cycle = json.loads(path.read_text())
            side = cycle.get(context["side_name"])
            if side is None:
                log.warning(
                    f"NEUTRON reactive marker: side={context['side_name']} not found in state, skipping write-back"
                )
                return
            side["reactively_closed"] = marker
            path.write_text(json.dumps(cycle, indent=2, default=str))
        elif tier == "PROTON":
            path = Path(_PROTON_STATE_PATH)
            if not path.exists():
                log.warning(
                    f"PROTON reactive marker: state file not found ({path}), skipping write-back"
                )
                return
            state = json.loads(path.read_text())
            pos = state.get("orbiter_position")
            side = pos.get(context["side_name"]) if pos else None
            if side is None:
                log.warning(
                    f"PROTON reactive marker: side={context['side_name']} not found in state, skipping write-back"
                )
                return
            side["reactively_closed"] = marker
            path.write_text(json.dumps(state, indent=2, default=str))
        elif tier == "HYDROGEN":
            path = Path(_HYDROGEN_STATE_PATH_FMT.format(instrument=context["instrument"].lower()))
            if not path.exists():
                log.warning(
                    f"HYDROGEN reactive marker: state file not found ({path}), skipping write-back"
                )
                return
            cycle = json.loads(path.read_text())
            side = cycle.get(context["side_name"])
            if side is None:
                log.warning(
                    f"HYDROGEN reactive marker: side={context['side_name']} not found in state, skipping write-back"
                )
                return
            side["reactively_closed"] = marker
            path.write_text(json.dumps(cycle, indent=2, default=str))
        else:
            log.warning(f"reactive marker: no state-file writer for tier={tier}")
    except Exception as e:
        log.warning(f"reactive marker write-back failed for tier={tier}: {e}")


register_sl_fired_handler("NEUTRON", _overnight_sl_fired_handler("NEUTRON", "NeutronTrader"))
register_sl_fired_handler("PROTON", _overnight_sl_fired_handler("PROTON", "ProtonTrader"))
register_sl_fired_handler("HYDROGEN", _overnight_sl_fired_handler("HYDROGEN", "HydrogenTrader"))


# ── Strategy Morphing / Event-Driven Re-Anchoring (TACHYON) ─────────────────
# NOT REACHABLE IN PRODUCTION YET. This handler is real and tested, but
# nothing ever calls tracked_sl_registry.register(..., "TACHYON", ...) --
# confirmed by reading photon/tachyon's own route_option()
# (execution/managers/options/option_manager.py): it only prints and returns
# True, it never calls a broker API and never produces a norenordno. Tachyon
# has no real broker resting-SL placement anywhere yet (grep-confirmed
# repo-wide: no NorenApiPy/place_order/norenordno reference exists in that
# codebase at all), so there is no real SL fire event this can ever react to
# in production -- this is the actual blocking gap for the feature, not
# something faked here. Landed anyway (mirroring how the WS-reactive
# mechanism itself once sat "NOT wired to a real handler yet" above, before
# _api became module-level) so the reaction is ready the moment Tachyon
# gains real broker SL placement and calls tracked_sl_registry.register().
def _tachyon_sl_fired_handler(norenordno: str, msg: dict, context: dict) -> None:
    """Mirrors _atom_sl_fired_handler's structure exactly: lazy cross-repo
    import happens HERE, not at feed.py module load, so a broken/missing
    Falcon checkout can only ever break this one reaction (caught by
    _react_to_tracked_sl_fire's own try/except).

    Falcon runs as its own long-running ZMQ-based process
    (falcon/src/falcon/engine.py), separate from this daemon -- exactly like
    ATOM's tier processes -- so there is no shared Python memory to call
    into directly. Instead of waiting on that second process, this
    instantiates a throwaway falcon.trade_manager.TradeManager right here,
    hydrated straight from the same tachyon_active_trades table Falcon's own
    DatabaseReader reads, and calls handle_leg_destroyed() directly using
    THIS process's own already-authenticated broker session (_api) -- the
    same "use feed.py's own live session, don't wait for a second process"
    choice _atom_sl_fired_handler makes for ATOM.

    `context` (opaque per tracked_sl_registry.py) is expected to carry:
    ticker, profile_name (Tachyon's payload.strategy, the tachyon_active_
    trades grouping key), and destroyed_symbol (the SL-fired leg's own
    broker symbol) -- see falcon/src/falcon/trade_manager.py's
    handle_leg_destroyed docstring for exactly how these are used."""
    if _api is None:
        log.warning(
            f"TACHYON SL-fired handler: no authenticated session yet, skipping norenordno={norenordno}"
        )
        return
    import sys

    sys.path.insert(0, "/home/trading_ceo/projects/falcon/src")
    from falcon.trade_manager import TradeManager
    from falcon.data_reader import DatabaseReader

    trader = TradeManager(broker_api=_api, state_reader=DatabaseReader())
    trader.hydrate_state()
    result = trader.handle_leg_destroyed(norenordno, msg, context)
    log.info(
        f"TACHYON reactive strike-morph: norenordno={norenordno} context={context} result={result}"
    )


register_sl_fired_handler("TACHYON", _tachyon_sl_fired_handler)


def _persist_bar_and_options(completed: dict):
    """Write 1-min bar + option prices in one BEGIN IMMEDIATE txn (T14)."""
    instrument = completed["instrument"]
    try:
        db = _get_capture_db(instrument)
        if not db:
            return
        db.execute("BEGIN IMMEDIATE")
        contract_tsym = _INSTRUMENT_CONTRACT.get(instrument)
        db.execute(
            "INSERT OR REPLACE INTO market_data "
            "(timestamp, instrument, open, high, low, close, volume, ltp, source, contract) "
            "VALUES (?,?,?,?,?,?,?,?,'feed',?)",
            (
                completed["timestamp"],
                instrument,
                completed["open"],
                completed["high"],
                completed["low"],
                completed["close"],
                completed.get("volume", 0),
                completed.get("ltp", completed["close"]),
                contract_tsym,
            ),
        )
        state = _option_state.get(instrument)
        if state:
            failed = 0
            bar_ts = completed["timestamp"]
            for opt in state["token_map"].values():
                ltp = opt.get("ltp")
                if not ltp or ltp <= 0:
                    continue
                try:
                    db.execute(
                        """INSERT OR IGNORE INTO option_prices
                           (tsym, strike, option_type, ltp, oi, volume, timestamp,
                            expiry)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                        (
                            opt["tsym"],
                            opt["strike"],
                            opt.get("opt_type", ""),
                            ltp,
                            opt.get("oi"),
                            opt.get("volume"),
                            bar_ts,
                            opt.get("expiry_date"),
                        ),
                    )
                except Exception:
                    failed += 1
            if failed:
                log.warning(f"Option persist [{instrument}]: {failed} row(s) failed")
            n_total = len(state["token_map"])
            n_priced = sum(1 for o in state["token_map"].values() if (o.get("ltp") or 0) > 0)
            log.info(
                f"OPTDIAG[{instrument}] total={n_total} priced={n_priced} "
                f"ticks={_opt_diag['ticks']} lp_folds={_opt_diag['lp_folds']} "
                f"no_lp={_opt_diag['no_lp']}"
            )
        db.commit()
    except Exception as e:
        log.warning(f"Bar+options write failed for {instrument}: {e}")
        # cached conn: an open BEGIN IMMEDIATE would hold the write lock forever
        # and poison every later bar ("transaction within a transaction")
        try:
            db.rollback()
        except Exception:
            pass


# Fix (Oct 2026): market_data_multitf for MCX had been silently frozen since
# 2026-06-11 — the old Redis-queue consumer (instrument_consumer.py) was the
# only writer of that table, but feed.py's direct _write_1min_sqlite path
# became the real/active bar writer for MCX and never fed multitf. Reusing
# the SAME BarAggregator class the NIFTY/SENSEX consumer uses keeps the
# aggregation math identical (bucket boundaries, OHLCV rollup) so downstream
# consumers (level_engine, indicators) see consistent multitf rows across
# instruments. One aggregator instance per process, keyed by (instrument, tf,
# bucket) internally, so all MCX contracts share it safely.
_MCX_MULTITF_TIMEFRAMES = [5, 15, 30, 60, 240, 1440]
_mcx_multitf_aggregator = _MultiTFBarAggregator()


def _write_1min_sqlite(bar: dict):
    """Write 1-min bar to capture SQLite (non-option MCX instruments)."""
    try:
        db = _get_capture_db(bar["instrument"])
        if not db:
            return
        contract_tsym = _INSTRUMENT_CONTRACT.get(bar["instrument"])
        db.execute(
            "INSERT OR REPLACE INTO market_data "
            "(timestamp, instrument, open, high, low, close, volume, ltp, source, contract) "
            "VALUES (?,?,?,?,?,?,?,?,'feed',?)",
            (
                bar["timestamp"],
                bar["instrument"],
                bar["open"],
                bar["high"],
                bar["low"],
                bar["close"],
                bar.get("volume", 0),
                bar.get("ltp", bar["close"]),
                contract_tsym,
            ),
        )

        # Multi-TF bucket aggregation (parity fix - see comment above).
        for tf in _MCX_MULTITF_TIMEFRAMES:
            bucket = _mcx_multitf_aggregator.process(bar, tf)
            if bucket is None:
                continue
            db.execute(
                """INSERT OR REPLACE INTO market_data_multitf
                   (timestamp, instrument, timeframe_min, open, high, low, close, volume)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    bucket["timestamp"],
                    bucket.get("instrument", bar["instrument"]),
                    tf,
                    bucket["open"],
                    bucket["high"],
                    bucket["low"],
                    bucket["close"],
                    bucket.get("volume", 0),
                ),
            )

        db.commit()
    except Exception as e:
        log.warning(f"SQLite write failed for {bar['instrument']}: {e}")


# ═══════════════════════════════════════════════════════════════════════════════
# ATM Tracking + Option Feed (NIFTY + SENSEX)
# ═══════════════════════════════════════════════════════════════════════════════

OPTION_ATM_RANGE = 10  # ±10 strikes from ATM (21 strikes × CE/PE = 42 tokens)

INSTRUMENT_GAP = {"NIFTY": 50, "SENSEX": 100}

_option_state = {}  # instrument → {token_map, tsym_map, subscribed, atm, expiry}
_opt_diag = {"ticks": 0, "lp_folds": 0, "no_lp": 0}  # DIAG: option tick delivery


def _init_option_feed(api, instrument: str, spot: float):
    """Resolve ATM ±5 strikes, subscribe all option tokens for one instrument."""
    from config.token_resolver import TokenResolver

    gap = INSTRUMENT_GAP[instrument]
    resolver = TokenResolver(
        nifty_spot=spot if instrument == "NIFTY" else None,
        sensex_spot=spot if instrument == "SENSEX" else None,
    )

    if instrument == "NIFTY":
        tokens = resolver.resolve_weekly_nifty(OPTION_ATM_RANGE)
    else:
        tokens = resolver.resolve_weekly_sensex(OPTION_ATM_RANGE)
        tokens += resolver.resolve_monthly_sensex(OPTION_ATM_RANGE)

    if not tokens:
        log.warning(f"No {instrument} option tokens resolved — skipping")
        return

    token_map = {}
    tsym_map = {}
    subscribed = set()

    for opt in tokens:
        tsym = opt["tsym"]
        tok = opt["token"]
        token_map[tok] = opt
        tsym_map[tsym] = opt
        subscribed.add(tsym)
        api.subscribe(f"{opt['exchange']}|{tok}", feed_type="d")

    atm = resolver.atm_strike(spot, gap)
    _option_state[instrument] = {
        "token_map": token_map,
        "tsym_map": tsym_map,
        "subscribed": subscribed,
        "atm": atm,
        "expiry": tokens[0].get("expiry_date", ""),
        "gap": gap,
    }
    dual_count = 0

    # Dual-chain capture: on 0-1DTE days, also subscribe next week's
    # option chain so research sees the theta tail + new-week premiums.
    from config.token_resolver import resolve_weekly_expiry

    today = datetime.now().date()
    weekly_expiry = resolve_weekly_expiry(instrument)
    if (weekly_expiry - today).days <= 1:
        _next_week = weekly_expiry + timedelta(days=7)
        if instrument == "NIFTY":
            next_tokens = resolver.resolve_weekly_nifty_for_expiry(_next_week, OPTION_ATM_RANGE)
        else:
            next_tokens = resolver.resolve_weekly_sensex_for_expiry(_next_week, OPTION_ATM_RANGE)
        for opt in next_tokens:
            tok_id = opt["token"]
            if tok_id not in token_map:
                token_map[tok_id] = opt
                tsym_map[opt["tsym"]] = opt
                subscribed.add(opt["tsym"])
                api.subscribe(f"{opt['exchange']}|{tok_id}", feed_type="d")
                dual_count += 1

    if dual_count:
        log.info(
            f"  Dual-chain [{instrument}]: +{dual_count} next-week tokens "
            f"(0-1DTE, next expiry={_next_week})"
        )

    log.info(
        f"Option feed [{instrument}]: ATM={atm}, "
        f"subscribed={len(subscribed)} tokens, "
        f"expiry={_option_state[instrument]['expiry']}"
    )


def _option_unsubscribe(api, token: str):
    """Unsubscribe a token from the depth feed via the public NorenApi method."""
    api.unsubscribe(token, feed_type="d")


def _rebalance_option_window(api, instrument: str, new_atm: int):
    """When ATM shifts at bar close, drop furthest OTM strikes, add new ones.
    Called once per 1-min bar — no per-tick thrash, no hysteresis needed."""
    from config.token_resolver import TokenResolver

    state = _option_state.get(instrument)
    if not state:
        return

    gap = state["gap"]
    old_atm = state["atm"]
    if new_atm == old_atm:
        return

    log.info(f"ATM shifted [{instrument}]: {old_atm} → {new_atm} — rebalancing")

    resolver = TokenResolver(
        nifty_spot=new_atm if instrument == "NIFTY" else None,
        sensex_spot=new_atm if instrument == "SENSEX" else None,
    )

    if instrument == "NIFTY":
        tokens = resolver.resolve_weekly_nifty(OPTION_ATM_RANGE)
    else:
        tokens = resolver.resolve_weekly_sensex(OPTION_ATM_RANGE)
        tokens += resolver.resolve_monthly_sensex(OPTION_ATM_RANGE)

    new_tokens_map = {t["tsym"]: t for t in tokens}
    new_window = set(new_tokens_map.keys())

    # Dual-chain: on 0-1DTE days, keep next-week tokens in window too
    from config.token_resolver import resolve_weekly_expiry

    today = datetime.now().date()
    weekly_expiry = resolve_weekly_expiry(instrument)
    if (weekly_expiry - today).days <= 1:
        _next_week = weekly_expiry + timedelta(days=7)
        if instrument == "NIFTY":
            next_tokens = resolver.resolve_weekly_nifty_for_expiry(_next_week, OPTION_ATM_RANGE)
        else:
            next_tokens = resolver.resolve_weekly_sensex_for_expiry(_next_week, OPTION_ATM_RANGE)
        next_map = {t["tsym"]: t for t in next_tokens}
        new_tokens_map.update(next_map)
        new_window.update(next_map.keys())

    to_drop = state["subscribed"] - new_window
    to_add = new_window - state["subscribed"]

    for tsym in to_drop:
        opt = state["tsym_map"].get(tsym)
        if opt:
            _option_unsubscribe(api, f"{opt['exchange']}|{opt['token']}")
            state["token_map"].pop(opt["token"], None)
            state["tsym_map"].pop(tsym, None)

    for tsym in to_add:
        opt = new_tokens_map[tsym]
        state["token_map"][opt["token"]] = opt
        state["tsym_map"][tsym] = opt
        api.subscribe(f"{opt['exchange']}|{opt['token']}", feed_type="d")

    state["subscribed"] = new_window
    state["atm"] = new_atm

    log.info(
        f"  [{instrument}] dropped={len(to_drop)}, added={len(to_add)}, "
        f"window={min(new_window)}–{max(new_window)}"
    )


def _publish_option_tick(opt: dict, instrument: str):
    """Track option LTP locally (state lives in _apply_option_tick).
    No Redis — collector downstream reads SQLite option_prices or the feed log."""
    pass


def _apply_option_tick(opt: dict, msg: dict) -> dict:
    """Fold a WS tick into an option's running state (in place).

    Only overwrite ltp with a real (>0) price. Shoonya depth / stale / re-subscribe
    packets can arrive without an 'lp' field; an unconditional assignment would
    clobber the last good price to 0.0 — the bug behind option_prices ltp=0.0
    (seen as all-zero NIFTY *or* SENSEX snapshots depending on tick timing).
    oi/volume are likewise guarded: update only when the field is present.
    """
    lp = float(msg.get("lp", 0) or 0)
    if lp > 0:
        opt["ltp"] = lp
    if "oi" in msg:
        opt["oi"] = float(msg.get("oi") or 0)
    if "v" in msg:
        opt["volume"] = float(msg.get("v") or 0)
    return opt


# ═══════════════════════════════════════════════════════════════════════════════
# Main
# ═══════════════════════════════════════════════════════════════════════════════


def main():
    config = load_instruments()
    creds = load_creds()
    subscriptions = build_subscriptions(config)
    equity_subs = []
    try:
        equity_subs = resolve_equity_watchlist()
        for eq in equity_subs:
            subscriptions.append(
                {
                    "name": eq["name"],
                    "exchange": eq["exchange"],
                    "token": str(eq["token"]),
                    "feed_type": "t",
                    "market_open": "09:15",
                    "market_close": "15:30",
                }
            )
    except Exception as e:
        log.warning(f"Equity watchlist wiring failed (non-fatal, main feed unaffected): {e}")
    token_map = build_token_map(subscriptions)
    active_instruments = [s["name"] for s in subscriptions]

    log.info(f"Instruments: {', '.join(active_instruments)}")
    if equity_subs:
        log.info(
            f"Equity watchlist active ({len(equity_subs)} symbols, touchline, additive): "
            f"{[e['name'] for e in equity_subs]}"
        )
    log.info(f"Live log: {LIVE_DIR}")

    # ── Shoonya session ───────────────────────────────────────────────────
    api = NorenApiPy()
    global _api
    _api = api

    def _authenticate(fresh_creds: dict) -> None:
        api.injectOAuthHeader(
            fresh_creds["Access_token"], fresh_creds["UID"], fresh_creds["Account_ID"]
        )
        api.set_credentials(
            fresh_creds["Access_token"], fresh_creds["UID"], fresh_creds["Account_ID"]
        )

    _authenticate(creds)
    log.info("Shoonya authenticated")

    socket_opened = False
    subscribed = set()

    def on_open():
        nonlocal socket_opened
        socket_opened = True
        log.info("WebSocket connected — subscribing to all instruments")
        for cfg in subscriptions:
            sub_str = f"{cfg['exchange']}|{cfg['token']}"
            api.subscribe(sub_str, feed_type=cfg["feed_type"])
            log.info(f"  subscribed: {cfg['name']} {sub_str}")
            subscribed.add(cfg["name"])

        # Re-subscribe all active option tokens across reconnects
        for inst, state in _option_state.items():
            for opt in state.get("token_map", {}).values():
                api.subscribe(f"{opt['exchange']}|{opt['token']}", feed_type="d")
        if _option_state:
            log.info(f"Re-subscribed options for: {list(_option_state.keys())}")
        else:
            log.info("Option feed: waiting for first index ticks to resolve ATM...")

    def on_tick(msg):
        # ── FALCON Tick IPC Stream ──────────────────────────────────────────
        if pub_ticks:
            pub_ticks.send_json(msg, zmq.NOBLOCK)

        exchange = msg.get("e", "")
        token = msg.get("tk", "")

        # ── Option token branch (NIFTY + SENSEX) ────────────────────────────
        for inst, state in _option_state.items():
            if token in state["token_map"]:
                opt = state["token_map"][token]
                _apply_option_tick(opt, msg)  # guards ltp against lp-less ticks
                _publish_option_tick(opt, inst)
                _opt_diag["ticks"] += 1
                if float(msg.get("lp", 0) or 0) > 0:
                    _opt_diag["lp_folds"] += 1
                else:
                    _opt_diag["no_lp"] += 1
                return  # Option tick — skip bucketing.

        # ── Index tick branch (existing) ───────────────────────────────────
        key = (exchange, str(token))
        instrument = token_map.get(key)
        if instrument is None:
            return
        cfg = next((s for s in subscriptions if s["name"] == instrument), None)
        if cfg is None:
            return
        if not is_within_window(cfg["market_open"], cfg["market_close"]):
            return

        bar = normalize(msg, instrument)

        if instrument.endswith("-FUT"):  # order-flow recording; must never break the feed
            try:
                rec = flow_tick(instrument, bar["timestamp"][:16], bar["close"], bar["cum_volume"])
                if rec:
                    _write_orderflow(instrument, rec)
            except Exception as exc:
                log.warning(f"orderflow record failed for {instrument}: {exc}")

        # Aggregate ticks into 1-min OHLCV bars here; push only completed bars
        # (≈1/min) instead of every tick. Consumer persists them as-is.
        completed = bucket_minute(instrument, bar)
        if completed is not None:
            # ── Write 1-min bar to log file (append-only, crash-safe) ───
            _write_1min_log(instrument, completed)

            # ── Persist bar + option prices to SQLite in one txn (T14) ──
            if instrument in INSTRUMENT_GAP:
                _persist_bar_and_options(completed)
            else:
                _write_1min_sqlite(completed)

            # ── ATM shift check — ONCE PER MINUTE, bar close ─────────────
            if instrument in INSTRUMENT_GAP and completed["close"] > 0:
                gap = INSTRUMENT_GAP[instrument]
                new_atm = round(completed["close"] / gap) * gap
                if instrument not in _option_state:
                    _init_option_feed(api, instrument, completed["close"])
                else:
                    old_atm = _option_state[instrument]["atm"]
                    if new_atm != old_atm:
                        _rebalance_option_window(api, instrument, new_atm)

        # per-instrument heartbeat — write to file every 60s (DataHealth reads files)
        _write_feed_heartbeat(instrument, bar["timestamp"])

    def on_close():
        nonlocal socket_opened
        socket_opened = False
        log.warning("WebSocket closed — will reconnect")

    # ── Start with reconnect loop ──────────────────────────────────────────
    # 2026-07-24 incident: broker was closing the session with WS close code
    # 1008 (policy violation — stale/rejected session), and this loop kept
    # retrying the SAME in-memory token forever. Each start_websocket() call
    # also spawns a new background thread without tearing down the previous
    # one, and websocket-client's own reconnect=1 dispatcher retries via
    # recursive calls (not a loop) — rapid repeated 1008 rejections eventually
    # blew the stack (RecursionError, logged as "maximum recursion depth
    # exceeded"). Fix: reload credentials fresh every attempt (picks up a
    # token refreshed elsewhere instead of retrying a dead one forever),
    # explicitly close the previous connection first, detect the SDK's own
    # ws_auth_failed flag (set on exactly this 1008 case) instead of just
    # blindly retrying, and back off exponentially so failures can never
    # arrive fast enough to trigger the library's recursion bug.
    consecutive_failures = 0
    while True:
        socket_opened = False
        api.ws_auth_failed = False

        try:
            fresh_creds = load_creds()
            _authenticate(fresh_creds)
        except Exception as e:
            log.error(f"Credential reload failed (using previous credentials): {e}")

        try:
            api.close_websocket()
        except Exception:
            pass

        try:
            log.info("Starting WebSocket...")
            api.start_websocket(
                order_update_callback=_write_order_update,
                subscribe_callback=on_tick,
                socket_open_callback=on_open,
            )

            for _ in range(30):
                if socket_opened or getattr(api, "ws_auth_failed", False):
                    break
                time.sleep(1)

            if getattr(api, "ws_auth_failed", False):
                log.error(
                    "Broker rejected session (WS close 1008 — policy violation); "
                    "reloading credentials and retrying"
                )
                consecutive_failures += 1
            elif not socket_opened:
                log.error("Socket open timeout (30s) — reconnecting")
                consecutive_failures += 1
            else:
                consecutive_failures = 0
                log.info("WebSocket active — waiting for events")
                while socket_opened and not getattr(api, "ws_auth_failed", False):
                    time.sleep(1)
                if getattr(api, "ws_auth_failed", False):
                    log.error("Broker rejected session mid-stream (WS close 1008) — reconnecting")
                    consecutive_failures += 1

        except Exception as e:
            log.error(f"WebSocket error: {e}")
            consecutive_failures += 1

        # Single shared backoff point — every path above (timeout, auth
        # rejection, mid-stream rejection, exception) falls through to here
        # rather than `continue`-ing past it. The original bug was exactly
        # this: a `continue` from inside the retry branches skipped the
        # backoff entirely, so failures could repeat as fast as the broker
        # would respond — which is what let the recursion depth climb.
        backoff = min(5 * (2**consecutive_failures), 60)
        log.info(f"Reconnecting in {backoff}s...")
        time.sleep(backoff)


if __name__ == "__main__":
    main()
