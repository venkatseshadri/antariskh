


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

class TrafficLightQuery:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def query_traffic_light(index: str = "NIFTY") -> str:
        """
        Multi-TF traffic light: candle color (GREEN/RED) per timeframe with pattern analysis.
        Detects: continuation, pullback, resumption, exhaustion, reversal.

        Green = close > open (bullish candle). Red = close < open (bearish).

        Patterns detected:
          - Green daily + Green 4H + Green 1H = STRONG BULL CONTINUATION
          - Green daily + Red 4H + Green 1H/30m = BULLISH PULLBACK (resuming)
          - Green daily + Red 4H + Red 1H = DEEP PULLBACK (caution)
          - Red daily + Green lower TFs = DEAD CAT BOUNCE (sceptical)
          - All Green across all TFs = MOMENTUM PEAK (possible exhaustion)
          - All Red = STRONG BEAR CONTINUATION
            - Shifting from all-Green → mixed = EXHAUSTION / TOPPING
          - Shifting from all-Red → mixed = BOTTOMING / REVERSAL SIGNAL
        """
        v4 = DatabaseConnector._open_db(DatabaseConnector._v4_db_path(index))

        result = {
            "family": "TrafficLight",
            "index": index,
            "timestamp": _dt.now().isoformat(),
            "candles": {},
            "pattern": "unknown",
            "confidence": 0,
        }

        if not v4:
            return _json.dumps(result, indent=2)

        tf_order = [
            (5, "5m"),
            (15, "15m"),
            (30, "30m"),
            (60, "60m"),
            (240, "240m"),
            (1440, "1440m"),
        ]

        for minut, label in tf_order:
            try:
                row = v4.execute(
                    "SELECT open, close, high, low FROM market_data_multitf WHERE index_name = ? AND timeframe_min = ? ORDER BY timestamp DESC LIMIT 1",
                    [index, minut],
                ).fetchone()
                if row:
                    o, c, h, l = row
                    candle = "GREEN" if (o and c and c > o) else ("RED" if (o and c) else "neutral")
                    body = abs(c - o) if (c and o) else 0
                    range_pct = ((h - l) / l * 100) if (h and l and l > 0) else 0
                    result["candles"][label] = {
                        "color": candle,
                        "body_pct": round(body / o * 100, 2) if o and o > 0 else None,
                        "range_pct": round(range_pct, 2),
                        "upper_wick_pct": round((h - max(c, o)) / body * 100, 1)
                        if body > 0 and h
                        else None,
                        "lower_wick_pct": round((min(c, o) - l) / body * 100, 1)
                        if body > 0 and l
                        else None,
                    }
                else:
                    result["candles"][label] = {"color": "no_data"}
            except Exception:
                result["candles"][label] = {"color": "error"}

        v4.close()

        # ── Pattern detection ──
        colors = {
            k: result["candles"].get(k, {}).get("color", "neutral")
            for k in ["5m", "15m", "30m", "60m", "240m", "1440m"]
        }
        green_c = sum(1 for c in colors.values() if c == "GREEN")
        red_c = sum(1 for c in colors.values() if c == "RED")
        daily_c = colors.get("1440m")
        h4_c = colors.get("240m")
        h1_c = colors.get("60m")
        m30_c = colors.get("30m")
        m15_c = colors.get("15m")
        m5_c = colors.get("5m")

        pattern = "mixed"
        confidence = 30

        if green_c == 6:
            pattern = "MOMENTUM_PEAK"
            confidence = 70
        elif red_c == 6:
            pattern = "STRONG_BEAR_CONTINUATION"
            confidence = 90
        elif daily_c == "GREEN" and h4_c == "RED" and h1_c == "GREEN":
            pattern = "BULLISH_PULLBACK_RESUMING"
            confidence = 70
        elif (
            daily_c == "GREEN"
            and h4_c == "RED"
            and h1_c == "RED"
            and (m30_c == "GREEN" or m15_c == "GREEN")
        ):
            pattern = "BULLISH_DEEP_PULLBACK_BOUNCING"
            confidence = 55
        elif daily_c == "GREEN" and h4_c == "GREEN" and h1_c == "RED":
            pattern = "BULLISH_MILD_PULLBACK"
            confidence = 65
        elif daily_c == "RED" and h1_c == "GREEN" and m15_c == "GREEN":
            pattern = "DEAD_CAT_BOUNCE"
            confidence = 60
        elif daily_c == "GREEN" and green_c >= 4:
            pattern = "BULLISH_STRUCTURE"
            confidence = 65
        elif daily_c == "RED" and red_c >= 4:
            pattern = "BEARISH_STRUCTURE"
            confidence = 65
        elif green_c == 3 and red_c == 3:
            pattern = "CHOPPY_INDECISION"
            confidence = 20

        # Exhaustion: 5-6 green but 5m/15m turning red (momentum fading)
        exhaustion = green_c >= 4 and (m5_c == "RED" or m15_c == "RED")
        # Reversal: daily red but 1-2 lower TFs turning green consistently
        reversal_signal = daily_c == "RED" and h1_c == "GREEN" and m30_c == "GREEN"

        story_parts = []
        if exhaustion:
            story_parts.append("⚠️ EXHAUSTION: momentum fading on lower TFs")
        if reversal_signal:
            story_parts.append("🔄 POTENTIAL REVERSAL: lower TFs turning green against daily red")

        result["pattern"] = pattern
        result["confidence"] = confidence
        result["summary"] = {
            "daily": daily_c,
            "four_hour": h4_c,
            "one_hour": h1_c,
            "thirty_min": m30_c,
            "fifteen_min": m15_c,
            "five_min": m5_c,
            "green_count": green_c,
            "red_count": red_c,
            "story": f"D={daily_c} | 4H={h4_c} | 1H={h1_c} | 30m={m30_c} | 15m={m15_c} | 5m={m5_c} | G={green_c}/6 R={red_c}/6 {' | '.join(story_parts)}",
        }
        result["exhaustion"] = exhaustion
        result["reversal_signal"] = reversal_signal

        return _json.dumps(result, indent=2)

