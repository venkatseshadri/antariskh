"""Single source of truth for NSE lot sizes, sourced from the real broker
scrip master (`static_metadata.db:scrip_master`, refreshed daily 08:30 by
tools/bootstrap_scrip_master.py). ATOM's InstrumentMaster (atom/src/atom/
instrument.py) already reads lot_size this way per-strike; this module gives
the antariksh-tier scripts (monthly/hydrogen/proton/weekly_ic_pilot_orbiter.py)
the same real source instead of each hardcoding its own copy.

Root cause this fixes: NSE revised NIFTY/SENSEX lot sizes and the hardcoded
copies drifted stale independently in 4 separate files, causing a live
order rejection (2026-07-29) before being manually hunted down and fixed one
file at a time (2026-07-29/30). A shared DB-backed lookup means a future
revision only needs the scrip_master refresh, not 4 code edits.
"""
import json
import sys
from datetime import date
from pathlib import Path

import duckdb

_DB_PATH = Path("/home/trading_ceo/projects/antariksh/data/static_metadata.db")

# Cross-process last-known-good cache. Deliberately NOT a hardcoded literal
# dict — a frozen fallback constant is exactly the bug this module fixes
# (DS review, 2026-07-30: a static fallback would itself go stale the same
# way the 4 hardcoded copies did, silently, the next time NSE revises a lot
# size and a DB read happens to fail at the same time). Written on every
# successful DB read; read as the fallback source when the DB read fails.
_CACHE_PATH = Path("/home/trading_ceo/projects/antariksh/data/lot_size_last_known_good.json")

# Seed only — used if the DB read fails AND no cache file exists yet (first
# run before any successful read has ever happened). Everything after that
# is self-updating via _CACHE_PATH.
_SEED_LOT_SIZE = {"NIFTY": 65, "SENSEX": 20}

_cache: dict[str, int] = {}


def _read_last_known_good(symbol: str) -> int | None:
    try:
        data = json.loads(_CACHE_PATH.read_text())
        return int(data[symbol])
    except Exception:
        return None


def _write_last_known_good(symbol: str, lot: int) -> None:
    try:
        data = json.loads(_CACHE_PATH.read_text()) if _CACHE_PATH.exists() else {}
    except Exception:
        data = {}
    data[symbol] = lot
    try:
        _CACHE_PATH.write_text(json.dumps(data))
    except Exception:
        pass  # best-effort; a failed cache write doesn't block the lookup itself


def get_lot_size(symbol: str) -> int:
    """Current lot size for `symbol` (NIFTY/SENSEX), from the nearest
    non-expired scrip_master row. Memoized per-process (each tier script is
    a fresh short-lived cron process, so this is effectively once per tick).
    On a DB read failure, falls back to the last value this function itself
    successfully read (persisted cross-process), not a frozen constant —
    still stale-safe, but self-healing the moment the DB is readable again."""
    symbol = symbol.upper()
    if symbol in _cache:
        return _cache[symbol]
    try:
        con = duckdb.connect(str(_DB_PATH), read_only=True)
        try:
            row = con.execute(
                "select lot_size from scrip_master where symbol=? and expiry>=? "
                "order by expiry asc limit 1",
                [symbol, date.today()],
            ).fetchone()
        finally:
            con.close()
        if row is None:
            raise ValueError(f"no non-expired scrip_master rows for {symbol}")
        lot = int(row[0])
        _write_last_known_good(symbol, lot)
    except Exception as e:
        lot = _read_last_known_good(symbol)
        source = "last-known-good cache"
        if lot is None:
            lot = _SEED_LOT_SIZE[symbol]
            source = "hardcoded seed (no cache yet — first-ever failure)"
        print(
            f"⚠ get_lot_size({symbol}): scrip_master read failed ({e}), "
            f"using {source}: {lot}",
            file=sys.stderr,
        )
    _cache[symbol] = lot
    return lot
