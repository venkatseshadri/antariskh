import json as _json
import os
from datetime import datetime as _dt, timezone as _tz, timedelta as _td
from pathlib import Path as _Path
from typing import Optional
import time as _time
import sys as _sys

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

try:
    import duckdb
except ImportError:
    duckdb = None


from tools.entry.database_connector import DatabaseConnector
from tools.entry.compute_service import ComputeService


class TrendQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_trend(index: str = "NIFTY") -> str:
        if _et().MULTITF_SOURCE == "sqlite":
            return TrendQuery._query_trend_sqlite(index)

        # Staleness guard: DuckDB market_data_multitf is EOD-backfill-only
        if _et()._multitf_is_stale(index):
            return _json.dumps(
                {
                    "family": "Trend",
                    "index": index,
                    "timestamp": _dt.now().isoformat(),
                    "insufficient_history": True,
                    "timeframes": {},
                }
            )

        """
        Query multi-TF trend indicators from v4 + v3.1 DuckDB.

        Returns JSON:
          { family, timestamp, timeframes: { 5m: {sma20,sma50,position,st,...}, ... } }
        """
        v4 = DatabaseConnector._open_db(DatabaseConnector._v4_db_path(index))
        v31 = DatabaseConnector._open_db(DatabaseConnector._v31_db_path(index))

        result = {
            "family": "Trend",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "timeframes": {},
        }

        # ── v4: SMA20/50 + ST consensus per TF ──
        if v4:
            for minut in _et().TF_WINDOWS:
                try:
                    row = v4.execute(
                        """SELECT sma20, sma50, sma200, open, high, low, close,
                                  st_consensus, adx, di_plus, di_minus
                           FROM market_data_multitf
                           WHERE index_name = ? AND timeframe_min = ?
                           ORDER BY timestamp DESC LIMIT 1""",
                        [index, minut],
                    ).fetchone()
                    if row:
                        (
                            sma20,
                            sma50,
                            sma200,
                            open_p,
                            high,
                            low,
                            close,
                            st,
                            adx,
                            di_p,
                            di_m,
                        ) = row
                        pos = (
                            "bullish"
                            if (sma20 and sma50 and sma20 > sma50)
                            else ("bearish" if (sma20 and sma50) else "neutral")
                        )
                        candle = (
                            "GREEN"
                            if (open_p and close and close > open_p)
                            else "RED"
                            if (open_p and close)
                            else "neutral"
                        )
                        result["timeframes"][f"{minut}m"] = {
                            "sma20": ComputeService._r(sma20),
                            "sma50": ComputeService._r(sma50),
                            "sma_position": pos,
                            "candle": candle,
                            "st_consensus": (st or "NEUTRAL").strip(),
                            "adx": ComputeService._r(adx, 1),
                            "di_plus": ComputeService._r(di_p, 1),
                            "di_minus": ComputeService._r(di_m, 1),
                        }
                    else:
                        result["timeframes"][f"{minut}m"] = {
                            "sma_position": "no_data",
                            "candle": "no_data",
                        }
                except Exception:
                    result["timeframes"][f"{minut}m"] = {
                        "sma_position": "error",
                        "candle": "error",
                    }
            v4.close()

        # ── v3.1: 1-min EMA + ST granular detail ──
        if v31:
            try:
                row = v31.execute(
                    """SELECT ema_5, ema_20, ema_50, spot, supertrend_value, supertrend_direction,
                              st_5min_direction, st_15min_direction, st_consensus, adx
                       FROM market_data WHERE index_name = ? ORDER BY id DESC LIMIT 1""",
                    [index],
                ).fetchone()
                if row:
                    ema5, ema20, ema50, spot, st_val, st_dir, st5, st15, st_cons, adx = row
                    pos = (
                        "bullish"
                        if (ema20 and ema50 and ema20 > ema50)
                        else ("bearish" if (ema20 and ema50) else "neutral")
                    )
                    result["timeframes"]["1m_v3.1"] = {
                        "spot": ComputeService._r(spot),
                        "ema5": ComputeService._r(ema5),
                        "ema20": ComputeService._r(ema20),
                        "ema50": ComputeService._r(ema50),
                        "ema_position": pos,
                        "st_direction": (st_dir or "neutral").strip(),
                        "st_5m_direction": (st5 or "neutral").strip(),
                        "st_15m_direction": (st15 or "neutral").strip(),
                        "st_consensus": (st_cons or "NEUTRAL").strip(),
                        "adx": ComputeService._r(adx, 1),
                    }
            except Exception:
                pass
            v31.close()

        return _json.dumps(result, indent=2)

    @staticmethod
    def _query_trend_sqlite(index: str = "NIFTY") -> str:
        snap = DatabaseConnector._snapshot(index)
        result = {
            "family": "Trend",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "timeframes": {},
        }
        for tf_label, tf_data in sorted(snap.items()):
            o = tf_data.get("open")
            c = tf_data.get("close")
            e20 = tf_data.get("ema20")
            e50 = tf_data.get("ema50")
            pos = (
                "bullish"
                if (e20 and e50 and e20 > e50)
                else ("bearish" if (e20 and e50) else "neutral")
            )
            candle = "GREEN" if (o and c and c > o) else "RED" if (o and c) else "neutral"
            result["timeframes"][tf_label] = {
                "ema5": tf_data.get("ema5"),
                "ema20": e20,
                "ema50": e50,
                "ema_position": pos,
                "candle": candle,
                "st_consensus": tf_data.get("st_consensus"),  # None when insufficient history
                "adx": tf_data.get("adx"),
                "di_plus": tf_data.get("di_plus"),
                "di_minus": tf_data.get("di_minus"),
            }
        return _json.dumps(result, indent=2)
