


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

class FlowQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_flow(index: str = "NIFTY") -> str:
        """
        Query institutional flow indicators.
        FII_fut_5d_change: requires external FII/DII data feed (currently unavailable).
        PCR_change: computed from sequential v3.1 rows.
        """
        v31 = DatabaseConnector._open_db(DatabaseConnector._v31_db_path(index))
        result = {
            "family": "Flow",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "indicators": {},
        }

        if not v31:
            return _json.dumps(result, indent=2)

        try:
            # PCR_change: diff between latest and 30-min-ago PCR
            rows = v31.execute(
                """SELECT pcr_total, timestamp FROM market_data
                   WHERE index_name = ? AND pcr_total IS NOT NULL
                   ORDER BY id DESC LIMIT 2""",
                [index],
            ).fetchall()
            if len(rows) >= 2:
                pcr_now = rows[0][0]
                pcr_prev = rows[1][0]
                result["indicators"]["pcr_change"] = (
                    ComputeService._r(pcr_now - pcr_prev, 3) if pcr_now and pcr_prev else None
                )

            # Latest PCR
            result["indicators"]["pcr_total"] = ComputeService._r(rows[0][0], 2) if rows else None
        except Exception:
            pass

        # FII data not captured yet — mark clearly
        result["indicators"]["fii_fut_5d_change"] = None
        result["indicators"]["fii_data_note"] = "FII futures data not yet captured by v3.1 pipeline"

        v31.close()
        return _json.dumps(result, indent=2)

