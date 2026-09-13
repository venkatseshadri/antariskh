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


class VolatilityQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_volatility(index: str = "NIFTY") -> str:
        """Query ATR14, BB width, and volatility context across TFs."""
        if _et().MULTITF_SOURCE == "sqlite":
            return VolatilityQuery._query_volatility_sqlite(index)
        if _et()._multitf_is_stale(index):
            return _json.dumps(
                {
                    "family": "Volatility",
                    "index": index,
                    "timestamp": _dt.now().isoformat(),
                    "insufficient_history": True,
                    "timeframes": {},
                }
            )
        v4 = DatabaseConnector._open_db(DatabaseConnector._v4_db_path(index))
        v31 = DatabaseConnector._open_db(DatabaseConnector._v31_db_path(index))

        result = {
            "family": "Volatility",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "timeframes": {},
        }

        if v4:
            for minut in _et().TF_WINDOWS:
                try:
                    row = v4.execute(
                        """SELECT atr, close, bb_upper, bb_lower, bb_middle
                           FROM market_data_multitf
                           WHERE index_name = ? AND timeframe_min = ?
                           ORDER BY timestamp DESC LIMIT 1""",
                        [index, minut],
                    ).fetchone()
                    if row:
                        atr, close, bb_u, bb_l, bb_m = row
                        result["timeframes"][f"{minut}m"] = {
                            "atr": ComputeService._r(atr, 2),
                            "atr_pct": ComputeService._r(atr / close * 100, 2)
                            if atr and close
                            else None,
                            "bb_upper": ComputeService._r(bb_u, 2),
                            "bb_lower": ComputeService._r(bb_l, 2),
                        }
                except Exception:
                    pass
            v4.close()

        if v31:
            try:
                row = v31.execute(
                    """SELECT atr, spot, bb_width, hv_20, hv_60, iv_current, iv_rank
                       FROM market_data WHERE index_name = ? ORDER BY id DESC LIMIT 1""",
                    [index],
                ).fetchone()
                if row:
                    atr, spot, bb_w, hv20, hv60, iv_cur, iv_rank = row
                    result["timeframes"]["1m_v3.1"] = {
                        "atr": ComputeService._r(atr, 2),
                        "atr_pct": ComputeService._r(atr / spot * 100, 2) if atr and spot else None,
                        "hv_20": ComputeService._r(hv20, 2),
                        "hv_60": ComputeService._r(hv60, 2),
                        "iv_current": ComputeService._r(iv_cur, 2),
                        "iv_rank": ComputeService._r(iv_rank, 1),
                    }
            except Exception:
                pass
            v31.close()

        return _json.dumps(result, indent=2)

    @staticmethod
    def _query_volatility_sqlite(index: str = "NIFTY") -> str:
        snap = DatabaseConnector._snapshot(index)
        result = {
            "family": "Volatility",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "timeframes": {},
        }
        for tf_label, tf_data in snap.items():
            result["timeframes"][tf_label] = {
                "atr": tf_data.get("atr"),
                "bb_upper": tf_data.get("bb_upper"),
                "bb_middle": tf_data.get("bb_middle"),
                "bb_lower": tf_data.get("bb_lower"),
            }
        return _json.dumps(result, indent=2)
