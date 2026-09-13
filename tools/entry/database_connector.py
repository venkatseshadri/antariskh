import json as _json
import os
from datetime import datetime as _dt, timezone as _tz, timedelta as _td
from pathlib import Path as _Path
from typing import Optional
import time as _time
import sys as _sys
import sqlite3

_ANTARIKSH_ROOT = str(_Path(__file__).resolve().parent.parent.parent)
if _ANTARIKSH_ROOT not in _sys.path:
    _sys.path.insert(0, _ANTARIKSH_ROOT)

from config.db_paths import (
    get_v31_db_path as _v31_path,
    get_multitf_db_path as _v4_path,
)

_DATA_ROOT = _Path("/home/trading_ceo/projects/varaha/data")
_V31_NIFTY = _v31_path("NIFTY")
_V31_SENSEX = _v31_path("SENSEX")
_SANDBOX = os.environ.get("BRAHMAND_SANDBOX", "")
MULTITF_SOURCE = os.environ.get("MULTITF_SOURCE", "sqlite")
_snapshot_cache = {}
_snapshot_cache_ts = {}
_SNAPSHOT_TTL = 5.0


from tools.entry._facade_ref import _et


class DatabaseConnector:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def _multitf_is_stale(index: str = "NIFTY") -> bool:
        """Return True if market_data_multitf has no rows from today (EOD-backfill not yet run)."""
        today = _dt.now(_tz(_td(hours=5, minutes=30))).strftime("%Y-%m-%d")
        db = _et()._open_sqlite(_et()._capture_sqlite_path(index))
        if not db:
            return True
        try:
            row = db.execute(
                "SELECT MAX(timestamp) FROM market_data_multitf WHERE instrument=?",
                (index,),
            ).fetchone()
            if row and row[0]:
                return not str(row[0]).startswith(today)
        except Exception:
            pass
        finally:
            try:
                db.close()
            except Exception:
                pass
        return True

    @staticmethod
    def _capture_sqlite_path(index: str = "NIFTY") -> str:
        if _SANDBOX:
            return os.environ.get(
                "CAPTURE_SQLITE",
                str(_Path(_SANDBOX) / f"capture_{index.lower()}.sqlite"),
            )
        return os.environ.get(
            "CAPTURE_SQLITE",
            str(_DATA_ROOT / f"capture_{index.lower()}.sqlite"),
        )

    @staticmethod
    def _open_sqlite(path: str) -> Optional["sqlite3.Connection"]:
        if not _Path(path).exists():
            return None
        import sqlite3

        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _snapshot(index: str) -> dict:
        global _snapshot_cache, _snapshot_cache_ts
        now = _time.time()
        if (
            _snapshot_cache_ts.get(index, 0)
            and now - _snapshot_cache_ts.get(index, 0) < _SNAPSHOT_TTL
        ):
            return _snapshot_cache.get(index, {})

        import sqlite3
        from datetime import datetime, timedelta

        db = DatabaseConnector._open_sqlite(_et()._capture_sqlite_path(index))
        if not db:
            _snapshot_cache[index] = {}
            return {}

        try:
            today = datetime.now().strftime("%Y-%m-%d")
            lookback = (datetime.now() - timedelta(days=2)).strftime("%Y-%m-%d")
            bars_1m = [
                dict(r)
                for r in db.execute(
                    "SELECT timestamp, open, high, low, close, volume FROM market_data "
                    "WHERE instrument=? AND timestamp >= ? ORDER BY timestamp",
                    (index, lookback),
                ).fetchall()
            ]
        finally:
            db.close()

        if not bars_1m:
            _snapshot_cache[index] = {}
            return {}

        from enrichers.multitf_recompute import aggregate_1min_to_tf
        from enrichers.multitf_enricher import compute_row_indicators

        result = {}
        for tf in [5, 15, 30, 60, 240, 1440]:
            candles = aggregate_1min_to_tf(bars_1m, tf)
            if not candles:
                result[f"{tf}m"] = {}
                continue
            indicators = [compute_row_indicators(candles, i, tf) for i in range(len(candles))]
            latest_candle = candles[-1]
            latest_ind = {
                "open": latest_candle.get("open"),
                "high": latest_candle.get("high"),
                "low": latest_candle.get("low"),
                "close": latest_candle.get("close"),
                "volume": latest_candle.get("volume"),
                **indicators[-1],
            }
            result[f"{tf}m"] = latest_ind

        _snapshot_cache[index] = result
        _snapshot_cache_ts[index] = now
        return result

    @staticmethod
    def _v4_db_path(index: str = "NIFTY"):
        if _SANDBOX:
            return os.environ.get(
                "ENTRY_V4_DB",
                str(_Path(_SANDBOX) / f"market_data_multitf_{index.lower()}.duckdb"),
            )
        path = _DATA_ROOT / f"market_data_multitf_{index.lower()}.duckdb"
        return os.environ.get("ENTRY_V4_DB", str(path))

    @staticmethod
    def _v31_db_path(index: str = "NIFTY"):
        if _SANDBOX:
            suffix = "_sensex" if index.upper() == "SENSEX" else ""
            return os.environ.get(
                "ENTRY_V31_DB", str(_Path(_SANDBOX) / f"varaha_data{suffix}.duckdb")
            )
        if index.upper() == "SENSEX":
            return os.environ.get("ENTRY_V31_DB", str(_V31_SENSEX))
        return os.environ.get("ENTRY_V31_DB", str(_V31_NIFTY))

    @staticmethod
    def _open_db(path: str):
        """Lazy duckdb connect with retry on lock. Returns None if DB missing."""
        try:
            import duckdb
        except ImportError:
            return None
        if not _Path(path).exists():
            return None
        # Retry up to 3 times with short backoff for write-lock contention
        for attempt in range(3):
            try:
                return duckdb.connect(path, read_only=True)
            except duckdb.IOException:
                if attempt < 2:
                    _time.sleep(0.5)
                else:
                    return None
        return None
