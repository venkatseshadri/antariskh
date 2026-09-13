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


class MacroQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_macro(index: str = "NIFTY") -> str:
        """Query macro indicators: VIX, gap, session state, pivots."""
        if _et().MULTITF_SOURCE == "sqlite":
            return MacroQuery._query_macro_sqlite(index)
        v31 = DatabaseConnector._open_db(DatabaseConnector._v31_db_path(index))
        result = {
            "family": "Macro",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "indicators": {},
        }

        if not v31:
            return _json.dumps(result, indent=2)

        try:
            row = v31.execute(
                """SELECT india_vix, spot, open_price, prev_close, gap_pct,
                          session_phase, open_to_current_pct,
                          prev_day_high, prev_day_low, prev_day_range,
                          pivot_pp, pivot_r1, pivot_r2, pivot_s1, pivot_s2,
                          distance_to_pivot_pct, distance_to_r1_pct, distance_to_s1_pct
                   FROM market_data WHERE index_name = ? ORDER BY id DESC LIMIT 1""",
                [index],
            ).fetchone()
            if row:
                (
                    vix,
                    spot,
                    open_p,
                    prev_c,
                    gap,
                    phase,
                    open_pct,
                    pd_h,
                    pd_l,
                    pd_range,
                    pp,
                    r1,
                    r2,
                    s1,
                    s2,
                    dst_pp,
                    dst_r1,
                    dst_s1,
                ) = row

                # VIX level classification
                vix_level = (
                    "low"
                    if vix and vix < 14
                    else "normal"
                    if vix and vix < 20
                    else "elevated"
                    if vix and vix < 25
                    else "extreme"
                    if vix
                    else "unknown"
                )

                result["indicators"] = {
                    "vix": ComputeService._r(vix, 2),
                    "vix_level": vix_level,
                    "spot": ComputeService._r(spot),
                    "gap_pct": ComputeService._r(gap, 2),
                    "open_price": ComputeService._r(open_p),
                    "prev_close": ComputeService._r(prev_c),
                    "session_phase": str(phase).strip() if phase else "unknown",
                    "open_to_current_pct": ComputeService._r(open_pct, 2),
                    "prev_day_high": ComputeService._r(pd_h),
                    "prev_day_low": ComputeService._r(pd_l),
                    "prev_day_range": ComputeService._r(pd_range),
                    "pivot_pp": ComputeService._r(pp),
                    "pivot_r1": ComputeService._r(r1),
                    "pivot_s1": ComputeService._r(s1),
                    "distance_to_pivot_pct": ComputeService._r(dst_pp, 2),
                }

                # VIX_change needs sequential query
                rows = v31.execute(
                    "SELECT india_vix FROM market_data WHERE index_name = ? AND india_vix IS NOT NULL ORDER BY id DESC LIMIT 2",
                    [index],
                ).fetchall()
                if len(rows) >= 2:
                    result["indicators"]["vix_change"] = (
                        ComputeService._r(rows[0][0] - rows[1][0], 2)
                        if rows[0][0] and rows[1][0]
                        else None
                    )
        except Exception:
            pass

        # Data not yet captured
        result["indicators"]["gift_premium"] = None
        result["indicators"]["gift_premium_note"] = "GIFT NIFTY data not yet captured"
        result["indicators"]["banknifty_nifty_ratio"] = None
        result["indicators"]["banknifty_nifty_ratio_note"] = "BANKNIFTY dual capture not yet active"

        v31.close()
        return _json.dumps(result, indent=2)

    @staticmethod
    def _query_macro_sqlite(index: str = "NIFTY") -> str:
        # Macro reads from market_data_enriched (VIX, spot, gap, session, pivots)
        # These are 1-min enriched columns — read the LATEST row from SQLite
        db = DatabaseConnector._open_sqlite(_et()._capture_sqlite_path(index))
        result = {
            "family": "Macro",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "indicators": {},
        }
        if not db:
            return _json.dumps(result, indent=2)
        try:
            row = db.execute(
                "SELECT india_vix, spot, open_price, prev_close, gap_pct, "
                "session_phase, open_to_current_pct, prev_day_high, prev_day_low, "
                "prev_day_range, pivot_pp, pivot_r1, pivot_r2, pivot_s1, pivot_s2, "
                "distance_to_pivot_pct, distance_to_r1_pct, distance_to_s1_pct "
                "FROM market_data_enriched WHERE instrument=? "
                "ORDER BY timestamp DESC LIMIT 1",
                (index,),
            ).fetchone()
            if row:
                (
                    vix,
                    spot,
                    opn,
                    prev_c,
                    gap,
                    phase,
                    open_pct,
                    pd_h,
                    pd_l,
                    pd_range,
                    pp,
                    r1,
                    r2,
                    s1,
                    s2,
                    dst_pp,
                    dst_r1,
                    dst_s1,
                ) = row
                vix_level = (
                    "low"
                    if vix and vix < 14
                    else "normal"
                    if vix and vix < 20
                    else "elevated"
                    if vix and vix < 25
                    else "extreme"
                    if vix
                    else "unknown"
                )
                result["indicators"] = {
                    "vix": ComputeService._r(vix, 2),
                    "vix_level": vix_level,
                    "spot": ComputeService._r(spot),
                    "gap_pct": ComputeService._r(gap, 2),
                    "open_price": ComputeService._r(opn),
                    "prev_close": ComputeService._r(prev_c),
                    "session_phase": str(phase).strip() if phase else "unknown",
                    "open_to_current_pct": ComputeService._r(open_pct, 2),
                    "prev_day_high": ComputeService._r(pd_h),
                    "prev_day_low": ComputeService._r(pd_l),
                    "prev_day_range": ComputeService._r(pd_range),
                    "pivot_pp": ComputeService._r(pp),
                    "pivot_r1": ComputeService._r(r1),
                    "pivot_s1": ComputeService._r(s1),
                    "distance_to_pivot_pct": ComputeService._r(dst_pp, 2),
                }
        finally:
            db.close()
        result["indicators"]["fii_fut_5d_change"] = None
        result["indicators"]["fii_data_note"] = "FII futures not captured"
        result["indicators"]["vix_change"] = None
        return _json.dumps(result, indent=2)
        try:
            # Read from market_data_enriched (has india_vix, spot, gap_pct, session_phase, pivots)
            row = db.execute(
                "SELECT india_vix, spot, open_price, prev_close, gap_pct, "
                "session_phase, open_to_current_pct, prev_day_high, prev_day_low, "
                "prev_day_range, pivot_pp, pivot_r1, pivot_r2, pivot_s1, pivot_s2, "
                "distance_to_pivot_pct, distance_to_r1_pct, distance_to_s1_pct "
                "FROM market_data_enriched WHERE instrument=? "
                "ORDER BY timestamp DESC LIMIT 1",
                (index,),
            ).fetchone()
            if row:
                (
                    vix,
                    spot,
                    opn,
                    prev_c,
                    gap,
                    phase,
                    open_pct,
                    pd_h,
                    pd_l,
                    pd_range,
                    pp,
                    r1,
                    r2,
                    s1,
                    s2,
                    dst_pp,
                    dst_r1,
                    dst_s1,
                ) = row
                vix_level = (
                    "low"
                    if vix and vix < 14
                    else "normal"
                    if vix and vix < 20
                    else "elevated"
                    if vix and vix < 25
                    else "extreme"
                    if vix
                    else "unknown"
                )
                result["indicators"] = {
                    "vix": ComputeService._r(vix, 2),
                    "vix_level": vix_level,
                    "spot": ComputeService._r(spot),
                    "gap_pct": ComputeService._r(gap, 2),
                    "open_price": ComputeService._r(opn),
                    "prev_close": ComputeService._r(prev_c),
                    "session_phase": str(phase).strip() if phase else "unknown",
                    "open_to_current_pct": ComputeService._r(open_pct, 2),
                    "prev_day_high": ComputeService._r(pd_h),
                    "prev_day_low": ComputeService._r(pd_l),
                    "prev_day_range": ComputeService._r(pd_range),
                    "pivot_pp": ComputeService._r(pp),
                    "pivot_r1": ComputeService._r(r1),
                    "pivot_s1": ComputeService._r(s1),
                    "distance_to_pivot_pct": ComputeService._r(dst_pp, 2),
                }
            result["indicators"]["fii_fut_5d_change"] = None
            result["indicators"]["fii_data_note"] = "FII futures data not yet captured by Penguin"
            result["indicators"]["vix_change"] = None
            result["indicators"]["vix_change_note"] = (
                "sequential query not yet implemented for SQLite"
            )
        finally:
            db.close()
        return _json.dumps(result, indent=2)
