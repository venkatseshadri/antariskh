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


from tools.entry.redis_candle_service import RedisCandleService
from tools.entry.trend_query import TrendQuery
from tools.entry.traffic_light_query import TrafficLightQuery
from tools.entry._facade_ref import _et


def get_DecisionEngine():
    from tools.entry.decision_engine import DecisionEngine

    return DecisionEngine


class ScoringEngine:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def score_trend_redis(index: str = "NIFTY", lookback: int = 500) -> dict:
        """
        Score trend using persistent EMA buffers (0 DuckDB calls).
        Reads EMA values from /home/trading_ceo/projects/brahmand/data/ema_state/{timeframe}/ files.
        Once EMA threshold crossed, always has data (rolling calculation).
        Before threshold: returns None (not_enough_data).

        Args:
            index: NIFTY or SENSEX
            lookback: (unused, kept for API compatibility)
        Returns:
            {family, signal, score, confidence, reasoning, key_indicators}
        """

        cfg = get_DecisionEngine()._load_weights().get("trend", {})
        tf_weights = cfg.get(
            "tf_weights",
            {"5m": 0.1, "15m": 0.15, "30m": 0.15, "60m": 0.2, "240m": 0.2, "1440m": 0.2},
        )
        st_boost = cfg.get("st_boost", 2.0)
        thresholds = cfg.get("signal_thresholds", {"bullish": 3.0, "bearish": -3.0})

        # Load EMA values from brahmand data directory (organized by timeframe)
        # Primary: 60min TF for trend scoring (balanced resolution)
        # Fallback: 1min TF if 60min data is stale (>30 min old)
        ema_base_dir = _Path(
            os.environ.get("BRAHMAND_EMA_DIR", "/home/trading_ceo/projects/brahmand/data/ema_state")
        )
        ema_dir = ema_base_dir / "60min"
        ema_values = {}
        ema_status = {}
        ema_states = {}
        ema_source = "60min"

        for period in [5, 20, 50, 100, 200]:
            ema_file = ema_dir / f"ema_{period}.json"
            if ema_file.exists():
                try:
                    state = _json.loads(ema_file.read_text())
                    if state.get("available"):
                        ema_values[period] = state.get("ema_value")
                        ema_status[period] = "ready"
                        ema_states[period] = state
                    else:
                        ema_status[period] = (
                            f"not_enough_data ({state.get('buffer_count', 0)}/{period})"
                        )
                except Exception as e:
                    ema_status[period] = f"error_reading: {e}"
            else:
                ema_status[period] = "file_not_found"

        # Staleness check: if 60min EMA timestamp >24h old → pipeline likely dead → fallback
        # Overnight/weekend gaps do not trigger fallback (charting systems carry EMA across days)
        ema_timestamp = None
        ema20_file = ema_dir / "ema_20.json"
        if ema20_file.exists():
            try:
                state = _json.loads(ema20_file.read_text())
                ts_str = state.get("timestamp")
                if ts_str:
                    ema_timestamp = _dt.fromisoformat(ts_str)
            except Exception:
                pass

        use_1min_fallback = False
        if ema_timestamp:
            age_seconds = (_dt.now() - ema_timestamp).total_seconds()
            if age_seconds > 86400:  # 24 hours (pipeline dead, not market close)
                use_1min_fallback = True

        if use_1min_fallback:
            ema_dir = ema_base_dir / "1min"
            ema_values = {}
            ema_status = {}
            ema_states = {}
            ema_source = "1min (fallback — 60min stale)"
            for period in [5, 20, 50, 100, 200]:
                ema_file = ema_dir / f"ema_{period}.json"
                if ema_file.exists():
                    try:
                        state = _json.loads(ema_file.read_text())
                        if state.get("available"):
                            ema_values[period] = state.get("ema_value")
                            ema_status[period] = "ready"
                        else:
                            ema_status[period] = (
                                f"not_enough_data ({state.get('buffer_count', 0)}/{period})"
                            )
                    except Exception as e:
                        ema_status[period] = f"error_reading: {e}"
                else:
                    ema_status[period] = "file_not_found"

        # Get latest price from Redis
        r = RedisCandleService._redis_connect()
        if not r:
            return {
                "family": "Trend",
                "signal": "NEUTRAL",
                "score": 0,
                "confidence": 5,
                "reasoning": "redis_unavailable",
                "ema_status": ema_status,
                "ema_source": ema_source,
                "timestamp": _dt.now().isoformat(),
                "_method": "ema_file_based",
            }

        try:
            bars_raw = r.lrange(RedisCandleService._redis_queue_key(index), 0, 0)
            if not bars_raw:
                bars_raw = r.lrange(RedisCandleService._redis_queue_key(index), 0, 0)
            if not bars_raw:
                return {
                    "family": "Trend",
                    "signal": "NEUTRAL",
                    "score": 0,
                    "confidence": 5,
                    "reasoning": "empty_queue",
                    "ema_status": ema_status,
                    "ema_source": ema_source,
                    "timestamp": _dt.now().isoformat(),
                    "_method": "ema_file_based",
                }

            latest_bar = _json.loads(bars_raw[0])
            current_price = float(latest_bar.get("close", 0))

            if current_price == 0:
                return {
                    "family": "Trend",
                    "signal": "NEUTRAL",
                    "score": 0,
                    "confidence": 5,
                    "reasoning": "invalid_price",
                    "ema_status": ema_status,
                    "ema_source": ema_source,
                    "timestamp": _dt.now().isoformat(),
                    "_method": "ema_file_based",
                }
        except Exception as e:
            return {
                "family": "Trend",
                "signal": "NEUTRAL",
                "score": 0,
                "confidence": 5,
                "reasoning": f"redis_error:{e}",
                "ema_status": ema_status,
                "ema_source": ema_source,
                "timestamp": _dt.now().isoformat(),
                "_method": "ema_file_based",
            }

        # Score based on EMA alignment + distance weighting.
        # Longer EMAs carry more structural weight (100/200 = 0 until research proves).
        # Distance factor: a 0.01% gap is noise, a 1% gap is full conviction.
        score = 0.0
        ema_aligned = 0
        available_count = 0
        reasoning_parts = []

        ema_weights = cfg.get(
            "ema_weights",
            {"5": 0.25, "20": 1.00, "50": 0.75, "100": 0.00, "200": 0.00},
        )
        dist_threshold = 0.005  # 0.5% gap = full conviction for weight

        for period in [5, 20, 50, 100, 200]:
            w = ema_weights.get(str(period), 0)
            if period in ema_values and ema_values[period]:
                available_count += 1
                state = ema_states.get(period, {})
                ema_curr = ema_values[period]

                # Slope = per-bar rate of change of the EMA itself.
                # EMA_new = close × α + EMA_prev × (1 − α)
                # → EMA_prev = (EMA_new − close × α) / (1 − α)
                # → slope = (EMA_new − EMA_prev) / EMA_new
                alpha = state.get("multiplier", 2 / (period + 1))
                latest_close = (state.get("last_bars") or [ema_curr])[0]
                ema_prev = (ema_curr - latest_close * alpha) / (1 - alpha)
                slope = (ema_curr - ema_prev) / ema_curr if ema_curr != 0 else 0

                # Slope thresholds: ~±0.01% per 60min bar = sustained trend.
                slope_factor = min(abs(slope) / 0.0001, 1.0)
                contrib = w * slope_factor * (1 if slope > 0 else -1)
                score += contrib
                if slope > 0:
                    ema_aligned += 1
                direction = "BULLISH" if slope > 0 else "BEARISH"
                reasoning_parts.append(
                    f"EMA{period}:{direction}({contrib:+.3f} w={w} slope={slope:+.4%})"
                )
            else:
                reasoning_parts.append(
                    f"EMA{period}:not_ready" if w > 0 else f"EMA{period}:zero_weight"
                )

        # Determine signal from score + thresholds
        if available_count == 0:
            signal = "NEUTRAL"
            confidence = 5
            reason_str = "no_ema_data_yet"
        else:
            bullish_thresh = thresholds.get("bullish", 0.50)
            bearish_thresh = thresholds.get("bearish", -0.50)

            if score >= bullish_thresh:
                signal = "BULLISH"
            elif score <= bearish_thresh:
                signal = "BEARISH"
            else:
                signal = "NEUTRAL"

            weighted_count = sum(1 for p in [5, 20, 50] if ema_weights.get(str(p), 0) > 0)
            ema_ready = sum(1 for p in [5, 20, 50] if p in ema_values)
            confidence = (
                min(90, int(ema_ready / weighted_count * 100)) if weighted_count > 0 else 40
            )
            reason_str = f"EMA alignment {int(ema_aligned)}/{available_count} score={score:.2f}"

        return {
            "family": "Trend",
            "signal": signal,
            "score": round(score, 2),
            "confidence": int(confidence),
            "reasoning": reason_str,
            "key_indicators": {
                "ema_aligned": f"{ema_aligned}/{available_count}",
                "raw_score": round(score, 2),
                "current_price": round(current_price, 2),
                "ema_values": {k: round(v, 2) for k, v in ema_values.items()},
            },
            "ema_status": ema_status,
            "ema_source": ema_source,
            "timestamp": _dt.now().isoformat(),
            "_method": "ema_file_based",
        }

    @staticmethod
    def score_traffic_light_redis(index: str = "NIFTY") -> dict:
        """
        Score traffic light from REDIS (0 DuckDB calls).
        Uses RedisCandleService.get_live_candles() for per-TF candle colors, pattern matches.
        Includes 7th parameter: gap direction (GREEN if gap up, RED if gap down).
        """

        cfg = get_DecisionEngine()._load_weights().get("traffic_light", {})
        pattern_cfg = cfg.get("patterns", {})
        thresholds = cfg.get("signal_thresholds", {"bullish": 3.0, "bearish": -3.0})

        live = _et().get_live_candles(index)
        candles = live.get("candles_by_tf", {})

        if not candles or live.get("error"):
            return {
                "family": "TrafficLight",
                "signal": "NEUTRAL",
                "score": 0,
                "confidence": 0,
                "reasoning": f"Redis error: {live.get('error', 'no data')}",
                "key_indicators": {"story": "no_data", "gap": "unknown"},
                "timestamp": _dt.now().isoformat(),
                "_method": "redis",
            }

        # ── 7th Parameter: Gap Direction ──
        gap_info = _et()._get_gap_from_redis(index, live.get("latest_1m", {}))

        colors = {}
        for tf in ["1m", "5m", "15m", "30m", "60m", "240m", "1440m"]:
            c = candles.get(tf, "no_data")
            if isinstance(c, dict):
                colors[tf] = c.get("color", "neutral")
            elif isinstance(c, str) and c in ("GREEN", "RED"):
                # get_live_candles emits plain "GREEN"/"RED" strings; the old
                # dict-only check scored every TF "neutral" → traffic-light
                # family was permanently NEUTRAL 0% (half the entry signal dead)
                colors[tf] = c
            else:
                colors[tf] = "neutral"

        completion_by_tf = _et()._compute_completion_by_tf()

        # Weighted: higher TFs carry proportionally more structural significance.
        tf_weights = {
            "1m": 0.25,
            "5m": 0.50,
            "15m": 0.75,
            "30m": 1.00,
            "60m": 1.25,
            "240m": 2.00,
            "1440m": 3.00,
        }
        total_weight = sum(tf_weights.values())
        green_weight = sum(
            tf_weights[tf] * completion_by_tf.get(tf, 0) for tf, c in colors.items() if c == "GREEN"
        )
        red_weight = sum(
            tf_weights[tf] * completion_by_tf.get(tf, 0) for tf, c in colors.items() if c == "RED"
        )

        daily_c = colors.get("1440m", "neutral")
        h4_c = colors.get("240m", "neutral")
        h1_c = colors.get("60m", "neutral")
        m30_c = colors.get("30m", "neutral")

        pattern = "mixed"
        if green_weight >= 7.0:
            pattern = "MOMENTUM_PEAK"
        elif red_weight >= 7.0:
            pattern = "STRONG_BEAR_CONTINUATION"
        elif daily_c == "GREEN" and h4_c == "RED" and h1_c == "GREEN":
            pattern = "BULLISH_PULLBACK_RESUMING"
        elif daily_c == "GREEN" and h4_c == "GREEN" and h1_c == "RED":
            pattern = "BULLISH_MILD_PULLBACK"
        elif (
            daily_c == "GREEN"
            and h4_c == "RED"
            and h1_c == "RED"
            and (m30_c == "GREEN" or colors.get("15m") == "GREEN")
        ):
            pattern = "BULLISH_DEEP_PULLBACK_BOUNCING"
        elif daily_c == "RED" and h1_c == "GREEN" and colors.get("15m") == "GREEN":
            pattern = "DEAD_CAT_BOUNCE"
        elif daily_c == "GREEN" and green_weight >= 5.5:
            pattern = "BULLISH_CONTINUATION"
        elif daily_c == "RED" and red_weight >= 5.5:
            pattern = "BEARISH_CONTINUATION"
        elif green_weight >= 5.5:
            pattern = "BULLISH_STRUCTURE"
        elif red_weight >= 5.5:
            pattern = "BEARISH_STRUCTURE"
        elif 2.5 <= green_weight <= 5.0 and 2.5 <= red_weight <= 5.0:
            pattern = "CHOPPY_INDECISION"

        pat_data = pattern_cfg.get(pattern, pattern_cfg.get("mixed", {"score": 0, "confidence": 0}))
        score = pat_data["score"]
        # All patterns start at same neutral baseline (40%).
        # Pattern-specific reliability to be learned from research/trade outcomes.
        confidence = 40

        # ── Apply gap weighting (7th parameter) ──
        gap_weight = cfg.get("gap_weight", 0.2)  # Default 0.2 (20% influence)
        gap_boost = 0
        gap_conf_adjust = 0

        if gap_info.get("status") == "complete":
            gap_dir = gap_info.get("direction")

            # Boost/penalty based on gap alignment with pattern SIGNAL
            # (not raw green_c/red_c — a bearish pattern with green TFs is still bearish)
            pattern_is_bullish = score > 0
            pattern_is_bearish = score < 0

            if gap_dir == "GREEN":
                if pattern_is_bullish:
                    gap_boost = gap_weight * 2.0
                    gap_conf_adjust = 15
                elif pattern_is_bearish:
                    gap_boost = -gap_weight * 1.5
                    gap_conf_adjust = -20
            elif gap_dir == "RED":
                if pattern_is_bearish:
                    gap_boost = -gap_weight * 2.0
                    gap_conf_adjust = 15
                elif pattern_is_bullish:
                    gap_boost = gap_weight * 1.5
                    gap_conf_adjust = 10

            score += gap_boost
            confidence += gap_conf_adjust

        signal = (
            "BULLISH"
            if score >= thresholds["bullish"]
            else ("BEARISH" if score <= thresholds["bearish"] else "NEUTRAL")
        )

        story = " | ".join(
            f"{tf}={colors.get(tf, '?')}"
            for tf in ["1440m", "240m", "60m", "30m", "15m", "5m", "1m"]
        )
        story += f" | GW={green_weight:.1f}/{total_weight} RW={red_weight:.1f}/{total_weight} | GAP={gap_info.get('direction', '?')}"

        # Completion-weighted confidence: completion IS weighted by TF significance.
        # 1m at 100% is 0.25/8.75 = 3% of total; 1440m at 0.3% is 3.0/8.75 = 34%.
        completion = live.get("completion_by_tf", {})
        if completion:
            tf_weights_w = {
                "1m": 0.25,
                "5m": 0.50,
                "15m": 0.75,
                "30m": 1.00,
                "60m": 1.25,
                "240m": 2.00,
                "1440m": 3.00,
            }
            total_w = sum(tf_weights_w.values())
            weighted_comp = (
                sum(completion.get(tf, 0) * tf_weights_w.get(tf, 0) for tf in tf_weights_w)
                / total_w
            )
            confidence = int(confidence * weighted_comp)
            story += f" | WCOMP={weighted_comp:.0%}"

        confidence = max(0, min(100, confidence))  # Clamp to 0-100

        return {
            "family": "TrafficLight",
            "signal": signal,
            "score": round(score, 2),
            "confidence": confidence,
            "reasoning": f"pattern={pattern} (Redis, no DuckDB) + gap_weighted",
            "key_indicators": {
                "pattern": pattern,
                "story": story,
                "n_bars": live.get("n_bars", 0),
                "gap": gap_info.get("direction"),  # 7th parameter
                "gap_boost": round(gap_boost, 2),
                "gap_conf_adjust": gap_conf_adjust,
            },
            "gap": gap_info,  # Include full gap details
            "timestamp": _dt.now().isoformat(),
            "_method": "redis",
        }

    @staticmethod
    def score_trend(index: str = "NIFTY") -> dict:
        """
        Score trend deterministically — no LLM.
        Reads DuckDB, applies TF weights + ADX gates + ST boost from config.
        Returns {family, signal, score, confidence, reasoning}.
        """

        cfg = get_DecisionEngine()._load_weights().get("trend", {})
        tf_weights = cfg.get(
            "tf_weights",
            {"5m": 0.1, "15m": 0.15, "30m": 0.15, "60m": 0.2, "240m": 0.2, "1440m": 0.2},
        )
        adx_cfg = cfg.get("adx", {})
        st_boost = cfg.get("st_boost", 2.0)
        thresholds = cfg.get("signal_thresholds", {"bullish": 3.0, "bearish": -3.0})
        conf_cfg = cfg.get("confidence", {})

        raw = _json.loads(_et().query_trend(index))
        if raw.get("insufficient_history"):
            return {
                "family": "trend",
                "signal": "insufficient_history",
                "score": 0.0,
                "confidence": 0.0,
                "reasoning": "trend: insufficient_history",
            }
        tfs = raw.get("timeframes", {})

        score = 0.0
        tf_count = 0
        aligned_count = 0
        reasoning_parts = []

        # TF-score loop
        for tf_key, weight in tf_weights.items():
            d = tfs.get(tf_key, {})
            sma_pos = d.get("sma_position", "neutral")
            if sma_pos in ("no_data", "error", "neutral"):
                reasoning_parts.append(f"{tf_key}:neutral(×{weight})")
                continue
            tf_count += 1
            tf_score = weight if sma_pos == "bullish" else -weight
            # ADX gate per TF
            adx_val = d.get("adx")
            if adx_val is not None:
                if adx_val < adx_cfg.get("noise_threshold", 10):
                    tf_score *= adx_cfg.get("noise_penalty", 0.0)
                    reasoning_parts.append(f"{tf_key}:{sma_pos}(×{weight},noise={adx_val})")
                elif adx_val < adx_cfg.get("weak_threshold", 20):
                    tf_score *= adx_cfg.get("weak_multiplier", 0.5)
                    reasoning_parts.append(f"{tf_key}:{sma_pos}(×{weight},weak={adx_val})")
                elif adx_val >= adx_cfg.get("strong_threshold", 35):
                    tf_score *= adx_cfg.get("strong_multiplier", 1.3)
                    aligned_count += 1
                    reasoning_parts.append(f"{tf_key}:{sma_pos}(×{weight},strong={adx_val})")
                else:
                    aligned_count += 1
                    reasoning_parts.append(f"{tf_key}:{sma_pos}(×{weight},adx={adx_val})")
            else:
                reasoning_parts.append(f"{tf_key}:{sma_pos}(×{weight},no_adx)")
                aligned_count += 1

            # ST boost
            st = (d.get("st_consensus") or "").upper()
            if st in ("BULLISH", "BEARISH"):
                tf_score += (
                    st_boost
                    if (sma_pos == "bullish" and st == "BULLISH")
                    else (-st_boost if (sma_pos == "bearish" and st == "BEARISH") else 0)
                )
            score += tf_score

        # v3.1 1m layer
        d31 = tfs.get("1m_v3.1", {})
        ema_pos = d31.get("ema_position")
        if ema_pos and ema_pos not in ("neutral", "no_data"):
            tf_score = 0.05 if ema_pos == "bullish" else -0.05
            adx31 = d31.get("adx")
            if adx31 and adx31 > 25:
                tf_score *= 1.5
            score += tf_score
            reasoning_parts.append(f"1m_v3.1:{ema_pos}(×0.05)")

        if tf_count == 0:
            signal = "NEUTRAL"
            score = 0.0

        # Signal
        signal = (
            "BULLISH"
            if score >= thresholds["bullish"]
            else ("BEARISH" if score <= thresholds["bearish"] else "NEUTRAL")
        )

        # Confidence
        max_tfs = len(tf_weights) + 1  # 6 v4 + 1 v3.1
        missing = max_tfs - tf_count
        penalty_per = conf_cfg.get("penalty_per_missing_tf", 12)
        if missing == max_tfs:
            confidence = conf_cfg.get("no_data", 15)
        elif aligned_count >= 5:
            confidence = conf_cfg.get("full_alignment", 90) - missing * penalty_per
        elif aligned_count >= 3:
            confidence = conf_cfg.get("high_alignment", 70) - missing * penalty_per
        else:
            confidence = conf_cfg.get("mixed", 40) - missing * penalty_per
        confidence = max(5, min(100, confidence))

        return {
            "family": "Trend",
            "signal": signal,
            "score": round(score, 2),
            "confidence": confidence,
            "reasoning": " | ".join(reasoning_parts) if reasoning_parts else "no_tf_data",
            "key_indicators": {
                "aligned_tfs": f"{aligned_count}/{max_tfs}",
                "raw_score": round(score, 2),
            },
            "timestamp": _dt.now().isoformat(),
            "_method": "deterministic",
        }

    @staticmethod
    def score_traffic_light(index: str = "NIFTY") -> dict:
        """
        Score traffic light deterministically — no LLM.
        Reads pattern from query_traffic_light, applies pattern scores from config.
        Returns {family, signal, score, confidence, reasoning}.
        """

        cfg = get_DecisionEngine()._load_weights().get("traffic_light", {})
        pattern_cfg = cfg.get("patterns", {})
        thresholds = cfg.get("signal_thresholds", {"bullish": 3.0, "bearish": -3.0})

        raw = _json.loads(_et().query_traffic_light(index))
        pattern = raw.get("pattern", "mixed")
        pat_data = pattern_cfg.get(
            pattern, pattern_cfg.get("mixed", {"score": 0, "confidence": 30})
        )
        raw_score = pat_data["score"]
        raw_conf = pat_data.get("confidence", 30)

        score = raw_score
        confidence = raw_conf

        # Adjust for exhaustion/reversal flags
        flags = []
        if raw.get("exhaustion"):
            score = max(-3, score - 3)
            confidence -= 15
            flags.append("exhaustion_discount")
        if raw.get("reversal_signal"):
            score = min(3, score + 3)
            confidence -= 10
            flags.append("reversal_add")

        signal = (
            "BULLISH"
            if score >= thresholds["bullish"]
            else ("BEARISH" if score <= thresholds["bearish"] else "NEUTRAL")
        )
        confidence = max(5, min(100, confidence))

        return {
            "family": "TrafficLight",
            "signal": signal,
            "score": score,
            "confidence": confidence,
            "reasoning": f"pattern={pattern} score={raw_score}{' flags=' + ','.join(flags) if flags else ''}",
            "key_indicators": {
                "pattern": pattern,
                "story": raw.get("summary", {}).get("story", ""),
                "exhaustion": raw.get("exhaustion", False),
                "reversal": raw.get("reversal_signal", False),
            },
            "timestamp": _dt.now().isoformat(),
            "_method": "deterministic",
        }

    @staticmethod
    def score_regime(market_ctx: dict = None) -> dict:
        """
        Deterministic regime assessment from VIX (entry gate) + ADX (morpher/position).
        ADX does NOT gate entry — it passes through for position manager.

        Returns: {signal: ENTER|CAUTION|SKIP, confidence, reason, vix, adx}
        """
        if not market_ctx:
            return {
                "signal": "CAUTION",
                "confidence": 50,
                "reason": "no_regime_context",
                "vix": None,
                "adx": None,
            }

        vix = market_ctx.get("vix") or 0
        adx = market_ctx.get("adx") or 0

        if vix > 25:
            return {
                "signal": "SKIP",
                "confidence": 95,
                "reason": f"VIX={vix:.1f} panic — no entries in stress regime",
                "vix": vix,
                "adx": adx,
            }

        # ADX: dummy pass-through. Does not gate entry.
        # ADX < 20 → morpher tightens stops (trend weak, expect reversals)
        # ADX > 30 → morpher loosens stops (trend strong, let it run)
        # Uncomment when position manager consumes this:
        # if adx and adx < 20:
        #     return {"signal": "ENTER", "confidence": 70, "adx_quality": "low", ...}

        if vix > 18:
            return {
                "signal": "CAUTION",
                "confidence": 65,
                "reason": f"VIX={vix:.1f} elevated — reduce size",
                "vix": vix,
                "adx": adx,
            }

        return {
            "signal": "ENTER",
            "confidence": 85,
            "reason": f"VIX={vix:.1f} — clear risk environment",
            "vix": vix,
            "adx": adx,
        }

    @staticmethod
    def combine_entry_scores(trend_score: dict, tl_score: dict, market_ctx: dict = None) -> dict:
        """
        Merge deterministic Trend + Traffic Light + Market Context scores into GO/NO-GO.
        Pure Python — no LLM. Reads weights from config.

        market_ctx: Optional dict with {vix, pcr_total, adx, matching_patterns, ...}
        """

        cfg = get_DecisionEngine()._load_weights().get("combine", {})
        rules = cfg.get("rules", {})
        go_thresh = cfg.get("go_threshold", {}).get("min_confidence", 35)

        t_sig = trend_score.get("signal", "NEUTRAL").upper()
        tl_sig = tl_score.get("signal", "NEUTRAL").upper()
        t_conf = trend_score.get("confidence", 50)
        tl_conf = tl_score.get("confidence", 50)
        t_score = trend_score.get("score", 0)
        tl_score_val = tl_score.get("score", 0)

        # Confidence-weighted direction vote.
        # Each family votes BULLISH(+1)/BEARISH(-1)/NEUTRAL(0) scaled by confidence.
        # A 90% BEARISH naturally dominates a 13% BULLISH — no hard threshold needed.
        def _dir(sig):
            return 1 if sig == "BULLISH" else -1 if sig == "BEARISH" else 0

        combined_vote = _dir(t_sig) * (t_conf / 100) + _dir(tl_sig) * (tl_conf / 100)

        if combined_vote > 0.10:
            signal = "BULLISH"
        elif combined_vote < -0.10:
            signal = "BEARISH"
        else:
            signal = "NEUTRAL"

        # Determine if this is a clean signal (both families agree) or a conflict
        same_dir = _dir(t_sig) == _dir(tl_sig)
        opposite = (_dir(t_sig) == 1 and _dir(tl_sig) == -1) or (
            _dir(t_sig) == -1 and _dir(tl_sig) == 1
        )

        if signal == "NEUTRAL":
            if opposite:
                reason = f"CONFLICT: Trend {t_sig}({t_conf}%) vs TL {tl_sig}({tl_conf}%) — weighted to NEUTRAL"
            else:
                reason = "Both NEUTRAL — no directional conviction"
            go = False
            mult = cfg.get("rules", {}).get("conflict", {}).get("confidence_mult", 0.3)
        elif signal != "NEUTRAL" and same_dir:
            reason = f"Trend + TL both {signal}"
            go = True
            mult = (
                cfg.get("rules", {})
                .get("both_bullish" if signal == "BULLISH" else "both_bearish", {})
                .get("confidence_mult", 1.0)
            )
        else:
            # One family dominates: e.g. BEARISH(90%) + BULLISH(13%) → BEARISH
            go = True
            dominant = t_sig if t_conf >= tl_conf else tl_sig
            other = tl_sig if t_conf >= tl_conf else t_sig
            reason = f"{signal}: {dominant}({max(t_conf, tl_conf)}%) dominates {other}({min(t_conf, tl_conf)}%)"
            mult = (
                cfg.get("rules", {})
                .get(
                    "bearish_plus_neutral" if signal == "BEARISH" else "bullish_plus_neutral",
                    {},
                )
                .get("confidence_mult", 0.75)
            )

        # ── Regime gate (VIX + ADX) — gates directional trades only ──
        regime = ScoringEngine.score_regime(market_ctx)
        if go and signal != "NEUTRAL":
            if regime["signal"] == "SKIP":
                go = False
                reason = f"REGIME SKIP: {regime['reason']}"
            elif regime["signal"] == "CAUTION":
                mult *= 0.70
                reason += f" [REGIME CAUTION: {regime['reason']}]"
        elif go and signal == "NEUTRAL":
            if regime.get("vix") and regime["vix"] > 25:
                go = False
                reason = f"REGIME SKIP: VIX={regime['vix']:.1f} panic — no entries"

        # Confidence-weighted: low-confidence families contribute less
        # A family with 5% confidence saying NEUTRAL is "I don't know", not a bearish signal
        total_weight = t_conf + tl_conf
        if total_weight > 0:
            confidence = int((t_conf * t_conf + tl_conf * tl_conf) / total_weight * mult)
        else:
            confidence = 0

        # Market context adjustment — VIX, raw PCR, and Feedback patterns (Option A)
        market_adjust = 1.0
        market_reason = ""
        if market_ctx:
            # VIX adjustment: high VIX reduces conviction (fear premium, non-directional)
            vix = market_ctx.get("vix")
            if vix and vix > 20:
                vix_weight = 0.15
                market_adjust *= 1.0 - vix_weight * min(1.0, (vix - 20) / 10)
                market_reason += f" [VIX={vix:.1f}]"

            # Raw PCR conflict: PCR extremes vs signal direction
            pcr = market_ctx.get("pcr_total")
            if pcr:
                if pcr >= 1.15 and signal == "BULLISH":
                    market_adjust *= 0.90
                    market_reason += f" [PCR={pcr:.2f} vs BULLISH]"
                elif pcr <= 0.85 and signal == "BEARISH":
                    market_adjust *= 0.90
                    market_reason += f" [PCR={pcr:.2f} vs BEARISH]"

            # Feedback patterns — Option A: Bearish Confirmation Gate
            # Patterns matched via ChromaDB trigger_conditions by EntryAgent
            # EMA family excluded (double-counts Trend checkpoint). 4-pattern pool.
            # All patterns detect market stress/pressure (ADX, PCR extremes, VIX)
            patterns = market_ctx.get("matching_patterns", [])
            pattern_count = len(patterns)
            if pattern_count >= 2:
                if signal == "BEARISH":
                    boost = 1.0 + 0.08 * min(pattern_count, 4)
                    market_adjust *= boost
                    market_reason += f" [FB confirm BEARISH +{int((boost - 1) * 100)}% ({pattern_count} patterns)]"
                elif signal == "BULLISH":
                    penalty = max(0.65, 1.0 - 0.12 * min(pattern_count, 4))
                    market_adjust *= penalty
                    market_reason += f" [FB warn bearish pressure -{int((1 - penalty) * 100)}% ({pattern_count} patterns)]"
                else:
                    market_adjust *= 0.90
                    market_reason += f" [FB lean bearish ({pattern_count} patterns)]"
            elif pattern_count > 0:
                market_reason += f" [FB {pattern_count} pattern — no adj]"

        if market_adjust != 1.0:
            confidence = int(confidence * market_adjust)
            reason += market_reason

        confidence = min(confidence, 100)

        # Compute combined score (weighted by confidence)
        if total_weight > 0:
            combined_score = (t_score * t_conf + tl_score_val * tl_conf) / total_weight
        else:
            combined_score = 0

        # Override: low confidence = NO-GO
        if go and confidence < go_thresh:
            go = False
            reason += f" (conf={confidence}% < min={go_thresh}%)"

        result = {
            "go": go,
            "signal": signal,
            "score": round(combined_score, 2),
            "confidence": confidence,
            "trend_signal": t_sig,
            "traffic_light_signal": tl_sig,
            "trend_confidence": t_conf,
            "traffic_light_confidence": tl_conf,
            "trend_score": round(t_score, 2),
            "traffic_light_score": round(tl_score_val, 2),
            "reasoning": reason,
            "suggested_trade": (
                "SELL_PUT"
                if (go and signal == "BULLISH")
                else "SELL_CALL"
                if (go and signal == "BEARISH")
                else "IRON_BUTTERFLY"
                if (go and signal == "NEUTRAL")
                else "NONE"
            ),
            "timestamp": _dt.now().isoformat(),
            "_method": "deterministic",
        }

        # Include gap details from traffic light (7th parameter)
        if "gap" in tl_score and tl_score["gap"]:
            result["gap"] = tl_score["gap"]

        # Include diagnostic fields for history log
        result["ema_source"] = trend_score.get("ema_source", "?")
        result["traffic_light_pattern"] = tl_score.get("key_indicators", {}).get("pattern", "?")
        result["regime_signal"] = regime.get("signal", "?")
        result["regime_reason"] = regime.get("reason", "?")

        return result
