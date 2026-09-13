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

try:
    import numpy as np
except ImportError:
    np = None

_DATA_ROOT = _Path("/home/trading_ceo/projects/varaha/data")
_V31_NIFTY = _v31_path("NIFTY")
_V31_SENSEX = _v31_path("SENSEX")
_SANDBOX = os.environ.get("BRAHMAND_SANDBOX", "")
MULTITF_SOURCE = os.environ.get("MULTITF_SOURCE", "sqlite")
_snapshot_cache = {}
_snapshot_cache_ts = {}
_SNAPSHOT_TTL = 5.0


class ComputeService:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def _r(val, precision=2):
        """Round val if not None, else return None."""
        return round(val, precision) if val is not None else None

    @staticmethod
    def _compute_sma_from_bars(bars: list, tf_minutes: int, periods: list = None) -> tuple:
        """Compute SMA from 1-min bar closes aggregated to a timeframe."""
        if periods is None:
            periods = [20, 50]
        if len(bars) < tf_minutes * max(periods):
            return None, None

        # Group bars by TF buckets, take last close of each bucket
        bucket_closes = []
        for i in range(0, len(bars) - tf_minutes + 1, tf_minutes):
            bucket = bars[i : i + tf_minutes]
            bucket_closes.append(float(bucket[0]["close"]))

        if len(bucket_closes) < max(periods):
            return None, None

        closes = np.array(bucket_closes[: min(len(bucket_closes), max(periods))], dtype=float)
        results = []
        for p in periods:
            if len(closes) >= p:
                results.append(round(float(np.mean(closes[-p:])), 2))
            else:
                results.append(None)
        return tuple(results) if len(results) == 2 else (None, None)

    @staticmethod
    def _get_latest_indicator(bars: list, key: str):
        """Get the latest available indicator value from Redis bars."""
        for b in bars[:1]:
            v = b.get(key)
            if v is not None:
                return float(v)
        return None
