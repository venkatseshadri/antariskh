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


class MomentumQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_momentum(index: str = "NIFTY") -> str:
        """Query RSI14 across all timeframes from v4 + v3.1."""
        if _et().MULTITF_SOURCE == "sqlite":
            return MomentumQuery._query_momentum_sqlite(index)
        if _et()._multitf_is_stale(index):
            return _json.dumps(
                {
                    "family": "Momentum",
                    "index": index,
                    "timestamp": _dt.now().isoformat(),
                    "insufficient_history": True,
                    "timeframes": {},
                }
            )
        v4 = DatabaseConnector._open_db(DatabaseConnector._v4_db_path(index))
        v31 = DatabaseConnector._open_db(DatabaseConnector._v31_db_path(index))

        result = {
            "family": "Momentum",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "timeframes": {},
        }

        if v4:
            for minut in _et().TF_WINDOWS:
                try:
                    row = v4.execute(
                        """SELECT rsi, close, macd, macd_signal, macd_histogram, cci
                           FROM market_data_multitf
                           WHERE index_name = ? AND timeframe_min = ?
                           ORDER BY timestamp DESC LIMIT 1""",
                        [index, minut],
                    ).fetchone()
                    if row:
                        rsi, close, macd, macd_sig, macd_hist, cci = row
                        result["timeframes"][f"{minut}m"] = {
                            "rsi": ComputeService._r(rsi, 1),
                            "rsi_zone": (
                                "oversold"
                                if rsi and rsi < 30
                                else "overbought"
                                if rsi and rsi > 70
                                else "neutral"
                                if rsi
                                else "unknown"
                            ),
                            "macd": ComputeService._r(macd, 2) if macd else None,
                            "macd_histogram": ComputeService._r(macd_hist, 2)
                            if macd_hist
                            else None,
                            "cci": ComputeService._r(cci, 1) if cci else None,
                        }
                except Exception:
                    pass
            v4.close()

        if v31:
            try:
                row = v31.execute(
                    "SELECT rsi, bb_pct_b, bb_width FROM market_data WHERE index_name = ? ORDER BY id DESC LIMIT 1",
                    [index],
                ).fetchone()
                if row:
                    rsi, bb_b, bb_w = row
                    result["timeframes"]["1m_v3.1"] = {
                        "rsi": ComputeService._r(rsi, 1),
                        "rsi_zone": (
                            "oversold"
                            if rsi and rsi < 30
                            else "overbought"
                            if rsi and rsi > 70
                            else "neutral"
                            if rsi
                            else "unknown"
                        ),
                        "bb_pct_b": ComputeService._r(bb_b, 2),
                        "bb_width": ComputeService._r(bb_w, 2),
                    }
            except Exception:
                pass
            v31.close()

        return _json.dumps(result, indent=2)

    @staticmethod
    def _query_momentum_sqlite(index: str = "NIFTY") -> str:
        snap = DatabaseConnector._snapshot(index)
        result = {
            "family": "Momentum",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "timeframes": {},
        }
        for tf_label, tf_data in snap.items():
            e20 = tf_data.get("ema20")
            e50 = tf_data.get("ema50")
            o = tf_data.get("open")
            c = tf_data.get("close")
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
                "st_consensus": tf_data.get("st_consensus"),  # None when insufficient
                "adx": tf_data.get("adx"),
                "di_plus": tf_data.get("di_plus"),
                "di_minus": tf_data.get("di_minus"),
            }
        return _json.dumps(result, indent=2)
