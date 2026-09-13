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

try:
    import duckdb
except ImportError:
    duckdb = None


from tools.entry.database_connector import DatabaseConnector
from tools.entry.compute_service import ComputeService
from tools.entry._facade_ref import _et


class VolumeQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_volume(index: str = "NIFTY") -> str:
        """Query volume indicators from v4 (OBV/CMF) + v3.1 (VWAP/volume)."""
        if _et().MULTITF_SOURCE == "sqlite":
            return VolumeQuery._query_volume_sqlite(index)
        if _et()._multitf_is_stale(index):
            return _json.dumps(
                {
                    "family": "Volume",
                    "index": index,
                    "timestamp": _dt.now().isoformat(),
                    "insufficient_history": True,
                    "indicators": {},
                }
            )
        v4 = DatabaseConnector._open_db(DatabaseConnector._v4_db_path(index))
        v31 = DatabaseConnector._open_db(DatabaseConnector._v31_db_path(index))

        result = {
            "family": "Volume",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "indicators": {},
        }

        if v4:
            for minut in [5, 15, 30]:
                try:
                    row = v4.execute(
                        "SELECT volume, obv, cmf FROM market_data_multitf WHERE index_name = ? AND timeframe_min = ? ORDER BY timestamp DESC LIMIT 1",
                        [index, minut],
                    ).fetchone()
                    if row:
                        vol, obv, cmf = row
                        result["indicators"][f"{minut}m"] = {
                            "volume": ComputeService._r(vol, 0),
                            "obv": ComputeService._r(obv, 0) if obv else None,
                            "cmf": ComputeService._r(cmf, 3) if cmf else None,
                            "cmf_signal": (
                                "accumulation"
                                if cmf and cmf > 0.05
                                else "distribution"
                                if cmf and cmf < -0.05
                                else "neutral"
                                if cmf
                                else "unknown"
                            ),
                        }
                except Exception:
                    pass
                # Only fetch nearest for higher TFs
                try:
                    row = v4.execute(
                        "SELECT volume, obv, cmf FROM market_data_multitf WHERE index_name = ? AND timeframe_min = ? ORDER BY timestamp DESC LIMIT 1",
                        [index, minut],
                    ).fetchone()
                except Exception:
                    pass
            v4.close()

        if v31:
            try:
                row = v31.execute(
                    "SELECT vwap, spot, volume FROM market_data WHERE index_name = ? ORDER BY id DESC LIMIT 1",
                    [index],
                ).fetchone()
                if row:
                    vwap, spot, vol = row
                    vwap_dist = (
                        ComputeService._r((spot - vwap) / vwap * 100, 2) if vwap and spot else None
                    )
                    result["indicators"]["1m_v3.1"] = {
                        "spot": ComputeService._r(spot),
                        "vwap": ComputeService._r(vwap),
                        "vwap_distance_pct": vwap_dist,
                        "vwap_position": "above"
                        if vwap_dist and vwap_dist > 0
                        else "below"
                        if vwap_dist and vwap_dist < 0
                        else "at",
                    }
            except Exception:
                pass
            v31.close()

        return _json.dumps(result, indent=2)

    @staticmethod
    def _query_volume_sqlite(index: str = "NIFTY") -> str:
        snap = DatabaseConnector._snapshot(index)
        result = {
            "family": "Volume",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "indicators": {},
        }
        for tf_label, tf_data in snap.items():
            tf_min = int(tf_label.replace("m", ""))
            if tf_min in (5, 15, 30):
                cm = tf_data.get("cmf")
                result["indicators"][tf_label] = {
                    "volume": tf_data.get("volume"),
                    "obv": tf_data.get("obv"),
                    "cmf": cm,
                    "cmf_signal": (
                        "accumulation"
                        if cm is not None and cm > 0.05
                        else "distribution"
                        if cm is not None and cm < -0.05
                        else "neutral"
                        if cm is not None
                        else None
                    ),
                }
        return _json.dumps(result, indent=2)
