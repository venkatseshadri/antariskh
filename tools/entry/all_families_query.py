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

from tools.entry._facade_ref import _et


class AllFamiliesQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_all_families(index: str = "NIFTY") -> str:
        """
        Run all 7 family queries and merge into a single composite dict.
        Used by the Entry Aggregator and the RL weight learner.
        """
        families = {}
        for name, fn in [
            ("trend", _et().query_trend),
            ("momentum", _et().query_momentum),
            ("volatility", _et().query_volatility),
            ("volume", _et().query_volume),
            ("options", _et().query_options),
            ("flow", _et().query_flow),
            ("macro", _et().query_macro),
            ("traffic_light", _et().query_traffic_light),
        ]:
            try:
                raw = fn(index)
                families[name] = _json.loads(raw)
            except Exception as e:
                families[name] = {"error": str(e)}

        return _json.dumps(
            {
                "index": index,
                "timestamp": _dt.now().isoformat(),
                "families": families,
            },
            indent=2,
        )
