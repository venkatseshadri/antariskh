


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

class OptionsQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_options(index: str = "NIFTY") -> str:
        """Query options market sentiment from v3.1 DuckDB."""
        v31 = DatabaseConnector._open_db(DatabaseConnector._v31_db_path(index))
        result = {
            "family": "Options",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "indicators": {},
        }

        if not v31:
            return _json.dumps(result, indent=2)

        try:
            row = v31.execute(
                """SELECT iv_current, iv_rank, iv_regime, iv_52w_high, iv_52w_low,
                          pcr_total, pcr_atm, sentiment, max_pain_strike,
                          call_oi_concentration, put_oi_concentration, oi_skew,
                          agg_delta, agg_gamma, agg_vega, agg_theta,
                          wings_delta, body_delta
                   FROM market_data WHERE index_name = ? ORDER BY id DESC LIMIT 1""",
                [index],
            ).fetchone()
            if row:
                (
                    iv_cur,
                    iv_rank,
                    iv_reg,
                    iv_h,
                    iv_l,
                    pcr_t,
                    pcr_atm,
                    sent,
                    max_pain,
                    call_oi,
                    put_oi,
                    oi_sk,
                    delta,
                    gamma,
                    vega,
                    theta,
                    w_delta,
                    b_delta,
                ) = row
                result["indicators"] = {
                    "iv_current": ComputeService._r(iv_cur, 2),
                    "iv_percentile": ComputeService._r(iv_rank, 1),
                    "iv_regime": str(iv_reg).strip() if iv_reg else "unknown",
                    "pcr_total": ComputeService._r(pcr_t, 2),
                    "pcr_atm": ComputeService._r(pcr_atm, 2),
                    "pcr_signal": (
                        "bullish"
                        if pcr_t and pcr_t > 1.2
                        else "bearish"
                        if pcr_t and pcr_t < 0.8
                        else "neutral"
                    ),
                    "sentiment": str(sent).strip() if sent else "neutral",
                    "max_pain_strike": max_pain,
                    "call_oi_concentration": ComputeService._r(call_oi, 2),
                    "put_oi_concentration": ComputeService._r(put_oi, 2),
                    "oi_skew": ComputeService._r(oi_sk, 2),
                    "oi_price_signal": (
                        "bullish"
                        if put_oi and call_oi and put_oi > call_oi
                        else "bearish"
                        if call_oi and put_oi and call_oi > put_oi
                        else "neutral"
                    ),
                    "greeks": {
                        "agg_delta": ComputeService._r(delta, 3),
                        "agg_gamma": ComputeService._r(gamma, 3),
                        "agg_vega": ComputeService._r(vega, 2),
                        "agg_theta": ComputeService._r(theta, 2),
                    },
                }
        except Exception:
            pass
        v31.close()
        return _json.dumps(result, indent=2)

