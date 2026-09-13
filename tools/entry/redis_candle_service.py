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
_IST = _tz(_td(hours=5, minutes=30))
_MARKET_OPEN_H, _MARKET_OPEN_M = 9, 15
_SESSION_SECONDS = 375 * 60  # 09:15-15:30 = 6.25 hours
_snapshot_cache = {}
_snapshot_cache_ts = {}
_SNAPSHOT_TTL = 5.0

try:
    import redis as _redis
except ImportError:
    _redis = None


class RedisCandleService:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def _redis_connect():
        """Connect to local Redis. Returns client or None."""
        try:
            redis_db = int(os.environ.get("BRAHMAND_REPLAY_REDIS_DB", "0"))
            r = _redis.Redis(host="localhost", port=6379, db=redis_db, decode_responses=True)
            r.ping()
            return r
        except Exception:
            return None

    @staticmethod
    def _redis_queue_key(index: str = "NIFTY") -> str:
        """Return the Redis queue key, overridden by REPLAY env for debugging."""
        if os.environ.get("REPLAY", "").lower() == "true":
            return f"v3_ohlcv_queue_{index}_replay"
        return f"v3_ohlcv_queue_{index}"

    @staticmethod
    def get_live_candles(index: str = "NIFTY", lookback_bars: int = 360) -> dict:
        """
        Read live 1-min OHLCV bars from Redis `v3_ohlcv_queue`.
        Returns dict of per-TF candle colors + recent 1-min bar.
        Intraday TFs (5m–60m) use only today's bars.
        Longer TFs (240m, 1440m) include yesterday's close for context,
        but 1440m is built from today's open → current close, not yesterday's.
        No DuckDB dependency — pure Redis.

        Args:
            index: NIFTY or SENSEX
            lookback_bars: how many 1-min bars to fetch for SMA/aggregation (default 360)
        Returns:
            {latest_1m: {open,high,low,close,volume}, candles_by_tf: {5m:GREEN/RED,...}, n_bars}
        """

        r = RedisCandleService._redis_connect()
        if not r:
            return {
                "latest_1m": None,
                "candles_by_tf": {},
                "n_bars": 0,
                "error": "redis_unavailable",
            }

        try:
            bars_raw = r.lrange(RedisCandleService._redis_queue_key(index), 0, lookback_bars - 1)
            if not bars_raw:
                bars_raw = r.lrange(
                    RedisCandleService._redis_queue_key(index), 0, lookback_bars - 1
                )
            if not bars_raw:
                return {
                    "latest_1m": None,
                    "candles_by_tf": {},
                    "n_bars": 0,
                    "error": "empty_queue",
                }

            bars = []
            for b in bars_raw:
                try:
                    d = _json.loads(b)
                    if d.get("index") == index:
                        bars.append(
                            {
                                "timestamp": d.get("timestamp"),
                                "open": float(d["open"]),
                                "high": float(d["high"]),
                                "low": float(d["low"]),
                                "close": float(d["close"]),
                            }
                        )
                except (_json.JSONDecodeError, KeyError, ValueError):
                    continue

            if not bars:
                return {
                    "latest_1m": None,
                    "candles_by_tf": {},
                    "n_bars": 0,
                    "error": "no_bars_for_index",
                }

            latest = bars[0]

            # Split bars by trading day (YYYY-MM-DD from timestamp prefix)
            # SHERPA_AS_OF: replay clock for the canonical-strategy backtest
            # (format "YYYY-MM-DD HH:MM:SS"); unset = live behavior
            _as_of = os.environ.get("SHERPA_AS_OF")
            today_str = (_as_of or _dt.now().strftime("%Y-%m-%d"))[:10]
            today_bars = [b for b in bars if b.get("timestamp", "")[:10] == today_str]
            yesterday_bars = [b for b in bars if b.get("timestamp", "")[:10] != today_str]

            candles_by_tf = {}
            completion_by_tf = {}

            # 1m candle: single latest bar, always 100% complete when data exists
            if today_bars:
                b = today_bars[0]
                candles_by_tf["1m"] = "GREEN" if b["close"] > b["open"] else "RED"
                completion_by_tf["1m"] = 1.0
            else:
                candles_by_tf["1m"] = "no_data"
                completion_by_tf["1m"] = 0.0

            tf_minutes = {"5m": 5, "15m": 15, "30m": 30, "60m": 60}

            for tf_label, tf_mins in tf_minutes.items():
                n_bars = min(len(today_bars), tf_mins)
                completion_by_tf[tf_label] = n_bars / tf_mins if tf_mins > 0 else 0.0
                agg = RedisCandleService._aggregate_redis_bars(today_bars, n_bars)

                if agg:
                    candles_by_tf[tf_label] = "GREEN" if agg["close"] > agg["open"] else "RED"
                else:
                    candles_by_tf[tf_label] = "no_data"

            # 240m: today's bars + yesterday's last 240m bar for context
            if len(today_bars) >= 240:
                agg = RedisCandleService._aggregate_redis_bars(today_bars, 240)
            elif today_bars and yesterday_bars:
                needed = min(240 - len(today_bars), len(yesterday_bars))
                combined = today_bars + yesterday_bars[:needed]
                total_bars = len(today_bars) + needed
                agg = RedisCandleService._aggregate_redis_bars(combined, total_bars)
                completion_by_tf["240m"] = total_bars / 240 if total_bars > 0 else 0.0
            elif today_bars:
                agg = RedisCandleService._aggregate_redis_bars(today_bars, len(today_bars))
                completion_by_tf["240m"] = len(today_bars) / 240
            else:
                agg = None
                completion_by_tf["240m"] = 0.0

            if agg:
                candles_by_tf["240m"] = "GREEN" if agg["close"] > agg["open"] else "RED"
            else:
                candles_by_tf["240m"] = "no_data"

            # Daily (1440m): compare today's current close against yesterday's close
            # so the gap is baked into the candle color. A gap-down open produces RED
            # until price recovers above prev_close.
            prev_close = None
            if yesterday_bars:
                prev_close = yesterday_bars[0]["close"]
            if today_bars and prev_close:
                today_close = today_bars[0]["close"]
                candles_by_tf["1440m"] = "GREEN" if today_close > prev_close else "RED"
                days_ago_open = today_bars[-1]["open"]
                if today_close > days_ago_open:
                    pass
                completion_by_tf["1440m"] = min(len(today_bars), 375) / 375
            elif today_bars:
                today_open = today_bars[-1]["open"]
                today_close = today_bars[0]["close"]
                candles_by_tf["1440m"] = "GREEN" if today_close > today_open else "RED"
                completion_by_tf["1440m"] = min(len(today_bars), 375) / 375
            else:
                candles_by_tf["1440m"] = "no_data"
                completion_by_tf["1440m"] = 0.0

            return {
                "latest_1m": latest,
                "candles_by_tf": candles_by_tf,
                "completion_by_tf": completion_by_tf,
                "n_bars": len(bars),
                "n_today_bars": len(today_bars),
                "latest_timestamp": latest["timestamp"],
            }
        except Exception as e:
            return {"latest_1m": None, "candles_by_tf": {}, "n_bars": 0, "error": str(e)}

    @staticmethod
    def _aggregate_redis_bars(bars: list, tf_minutes: int) -> dict:
        """Aggregate 1-min bars to multi-TF candle from Redis data."""
        if not bars:
            return None
        # Take the last N minutes of bars
        count = min(tf_minutes, len(bars))
        bucket = bars[:count]
        if not bucket:
            return None
        return {
            "open": bucket[-1]["open"],
            "high": max(b["high"] for b in bucket),
            "low": min(b["low"] for b in bucket),
            "close": bucket[0]["close"],
        }

    @staticmethod
    def _aggregate_to_tf(bars: list, tf_minutes: int) -> dict:
        """Aggregate 1-min bars to a multi-TF candle."""
        if len(bars) < tf_minutes:
            return None
        bucket = bars[:tf_minutes]
        return {
            "open": float(bucket[-1]["open"]),
            "high": max(float(b["high"]) for b in bucket),
            "low": min(float(b["low"]) for b in bucket),
            "close": float(bucket[0]["close"]),
        }

    @staticmethod
    def _get_gap_from_redis(index: str, latest_1m: dict) -> dict:
        """
        Calculate gap direction and size from Redis data.

        Gap = today's market open vs yesterday's close
        GREEN if open > prev_close (gap up)
        RED if open < prev_close (gap down)
        """
        try:
            r = RedisCandleService._redis_connect()
            if not r:
                return {"direction": "unknown", "reason": "redis_unavailable"}

            # Get today's market open price from latest 1m bar
            # (first bar of the day at 9:15 market open)
            today_open = latest_1m.get("open")
            if not today_open:
                return {"direction": "unknown", "reason": "no_latest_1m"}

            # Try to get previous day's close from Redis
            # Look for a special key or read from historical data
            prev_close_key = f"prev_close_{index}"
            prev_close_str = r.get(prev_close_key)

            if prev_close_str:
                try:
                    prev_close = float(prev_close_str)
                except ValueError:
                    return {"direction": "unknown", "reason": "invalid_prev_close"}
            else:
                # Fallback: assume no prev close available
                # In production, this should be set by v3.1 at 9:15
                return {"direction": "unknown", "reason": "prev_close_not_in_redis"}

            gap_size = float(today_open) - float(prev_close)
            gap_pct = (gap_size / float(prev_close) * 100) if prev_close != 0 else 0

            direction = "GREEN" if gap_size > 0 else ("RED" if gap_size < 0 else "FLAT")

            return {
                "direction": direction,
                "today_open": round(float(today_open), 2),
                "prev_close": round(float(prev_close), 2),
                "gap_size_points": round(gap_size, 2),
                "gap_size_pct": round(gap_pct, 3),
                "status": "complete",
            }

        except Exception as e:
            return {"direction": "unknown", "reason": f"error: {str(e)}"}

    @staticmethod
    def _compute_completion_by_tf() -> dict:
        _as_of = os.environ.get("SHERPA_AS_OF")  # replay clock (SHERPA backtest)
        if _as_of:
            now = _dt.fromisoformat(_as_of).replace(tzinfo=_IST)
        else:
            now = _dt.now(_IST)

        session_start = now.replace(
            hour=_MARKET_OPEN_H, minute=_MARKET_OPEN_M, second=0, microsecond=0
        )
        seconds_into_session = (now - session_start).total_seconds()

        completion = {}
        for tf_str, tf_mins in [
            ("1m", 1),
            ("5m", 5),
            ("15m", 15),
            ("30m", 30),
            ("60m", 60),
            ("240m", 240),
        ]:
            bar_seconds = tf_mins * 60
            completion[tf_str] = min(
                1.0,
                max(0.0, (seconds_into_session % bar_seconds) / bar_seconds),
            )

        completion["1440m"] = max(0.0, min(1.0, seconds_into_session / _SESSION_SECONDS))
        return completion
