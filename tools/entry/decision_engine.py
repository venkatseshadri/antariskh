import json as _json
import os
from datetime import datetime as _dt, timezone as _tz, timedelta as _td
from pathlib import Path as _Path
from typing import Optional
import time as _time
import sys as _sys
from crewai import Agent, Task, Crew, Process, LLM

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


def get_ScoringEngine():
    from tools.entry.scoring_engine import ScoringEngine

    return ScoringEngine


class DecisionEngine:
    """Refactored class from entry_tools.py"""

    @staticmethod
    def _load_weights():
        """Load entry_weights.json from config dir."""

        cfg = _Path(_ANTARIKSH_ROOT) / "config" / "entry_weights.json"
        if cfg.exists():
            return _json.loads(cfg.read_text())
        return {}

    @staticmethod
    def rl_update_weights(session_results: list[dict]) -> dict:
        """
        Post-session RL: LLM analyzes today's trades and proposes updated weights.

        session_results = [{
            "entry_time": "...",
            "trend_score": {...},
            "tl_score": {...},
            "decision": {"go": true/false, "signal": "...", "confidence": ...},
            "pnl": 1250.50,        # <0 = loss, >0 = profit
            "exit_reason": "TP_HIT|SL_HIT|TIME_EXIT",
        }, ...]

        The LLM receives the full session ledger and outputs proposed weights.
        The proposed weights are stored in config/entry_weights.json.

        LLM task: "Which weights would have made better decisions?"
        - If trend calls were wrong → adjust TF weights
        - If ADX thresholds let through bad trades → raise thresholds
        - If pattern scores misranked → reorder patterns
        """

        cfg_path = _Path(_ANTARIKSH_ROOT) / "config" / "entry_weights.json"
        current_weights = _json.loads(cfg_path.read_text()) if cfg_path.exists() else {}

        # No trades this session → no update
        if not session_results:
            return {
                "status": "skipped",
                "reason": "no_trades_today",
                "weights_changed_at": _dt.now().isoformat(),
            }

        api_key = os.environ.get("DEEPSEEK_API_KEY", "")
        if not api_key:
            return {
                "status": "skipped",
                "reason": "no_api_key",
                "weights_changed_at": _dt.now().isoformat(),
            }

        try:
            llm = LLM(
                model="deepseek/deepseek-chat",
                base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
                api_key=api_key,
                temperature=0.1,
            )

            agent = Agent(
                role="RL Weight Tuner — Post-Session Performance Optimizer",
                goal=(
                    "Analyze today's trade ledger. Determine which weights or thresholds "
                    "would have produced better entry decisions. Propose minimal, data-backed changes."
                ),
                backstory=(
                    "You receive today's complete trade ledger with entry-time scores (Trend, Traffic Light) "
                    "and actual P&L outcomes. Your job:\n\n"
                    "1. For each trade, compare the deterministic entry scores against the outcome.\n"
                    "   - Did a Trend score of +5 lead to a loss? → Perhaps Trend TF weights are too bullish-heavy.\n"
                    "   - Did a BULLISH_MILD_PULLBACK pattern lead to a loss? → Perhaps that pattern needs lower confidence.\n"
                    "   - Did a NO-GO (both NEUTRAL) prevent a trade that would have won? → Maybe thresholds are too strict.\n\n"
                    "2. Identify which family was WRONG and propose weight adjustments.\n"
                    "   - Small adjustments only (max ±15% per TF weight). No wild swings.\n"
                    "   - If Trend called BULLISH but we lost → reduce bullish TF weights slightly.\n"
                    "   - If ADX was <15 but trade won → maybe noise_threshold can be lower.\n\n"
                    "3. Output ONLY valid JSON:\n"
                    '{"trend":{"tf_weights":{"5m":0.10,...},"adx":{"noise_threshold":10,...}},"traffic_light":{"patterns":{...}},"analysis":"summary of what changed and why"}'
                ),
                llm=llm,
                verbose=False,
                allow_delegation=False,
            )

            task = Task(
                description=(
                    f"Current weights:\n{_json.dumps(current_weights, indent=2)}\n\n"
                    f"Today's trade ledger ({len(session_results)} trades):\n"
                    f"{_json.dumps(session_results, indent=2)}\n\n"
                    "Analyze which weights produced good vs bad decisions. "
                    "Propose adjustments. Output updated weight JSON."
                ),
                expected_output="JSON with updated weights and analysis",
                agent=agent,
            )

            crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
            result = crew.kickoff()

            # Parse LLM output
            raw = str(result).strip()
            if raw.startswith("```"):
                raw = raw.lstrip("```json").lstrip("```").rstrip("```").strip()

            try:
                proposed = _json.loads(raw)
            except _json.JSONDecodeError:
                return {
                    "status": "parse_error",
                    "reason": "LLM output not valid JSON",
                    "raw": raw[:500],
                    "weights_changed_at": _dt.now().isoformat(),
                }

            # Validate proposed weights structure (minimal sanity)
            if "trend" in proposed and "traffic_light" in proposed:
                new_weights = {**current_weights, **proposed}
                new_weights["_last_rl_update"] = _dt.now().isoformat()
                new_weights["_rl_analysis"] = proposed.get("analysis", "")

                # Save
                cfg_path.write_text(_json.dumps(new_weights, indent=2))
                return {
                    "status": "updated",
                    "analysis": proposed.get("analysis", ""),
                    "weights_changed_at": _dt.now().isoformat(),
                    "previous": {k: current_weights.get(k, {}) for k in ["trend", "traffic_light"]},
                    "new": {k: proposed.get(k, {}) for k in ["trend", "traffic_light"]},
                }
            else:
                return {
                    "status": "invalid_structure",
                    "reason": "Missing trend or traffic_light keys",
                    "weights_changed_at": _dt.now().isoformat(),
                }

        except Exception as e:
            return {
                "status": "error",
                "reason": str(e),
                "weights_changed_at": _dt.now().isoformat(),
            }

    @staticmethod
    def llm_entry_decision(trend_score: dict, tl_score: dict) -> dict:
        """
        Single LLM call — receives pre-computed deterministic scores.
        The LLM adds WHAT THE DETERMINISTIC CODE CAN'T:
          - Edge-case judgment: "deterministic says GO but VIX is elevated"
          - Override reasoning: "Trend is borderline, TL says pullback has long wick"
          - Context: knows about news events, session phase, etc.

        Returns: same decision dict but with LLM-annotated reasoning.
        """

        # Only call LLM if API key is configured
        api_key = os.environ.get("DEEPSEEK_API_KEY", "")
        if not api_key:
            det = get_ScoringEngine().combine_entry_scores(trend_score, tl_score)
            det["_llm_override"] = False
            det["_llm_reasoning"] = "No API key — deterministic only"
            return det

        try:
            llm = LLM(
                model="deepseek/deepseek-chat",
                base_url=os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1"),
                api_key=api_key,
                temperature=0.2,
            )

            agent = Agent(
                role="Entry Gate Judge",
                goal="Review deterministic entry scores. Override only if you have a clear edge-case reason. Default to the deterministic decision.",
                backstory=(
                    "You get pre-computed Trend + Traffic Light scores. Your job:\n"
                    "1. Trust the deterministic recommendation UNLESS you see a specific reason to override.\n"
                    "2. Valid overrides: VIX spike, gap risk, session phase (avoid late entries), conflicting candle shapes.\n"
                    "3. If you override, explain EXACTLY why — cite specific values.\n"
                    "4. Never override just because confidence is borderline.\n"
                    'Output JSON: {"go":bool,"signal":"...","confidence":0-100,"override":false,"override_reason":"","note":"..."}'
                ),
                llm=llm,
                verbose=False,
                allow_delegation=False,
            )

            task = Task(
                description=(
                    f"Deterministic entry decision:\n"
                    f"  GO: {get_ScoringEngine().combine_entry_scores(trend_score, tl_score).get('go')}\n"
                    f"  Signal: {get_ScoringEngine().combine_entry_scores(trend_score, tl_score).get('signal')}\n"
                    f"  Confidence: {get_ScoringEngine().combine_entry_scores(trend_score, tl_score).get('confidence')}%\n\n"
                    f"Trend score: {_json.dumps(trend_score, indent=2)}\n\n"
                    f"Traffic Light score: {_json.dumps(tl_score, indent=2)}\n\n"
                    f"Review and output final JSON decision. Override ONLY with clear reason."
                ),
                expected_output="JSON with go, signal, confidence, override, override_reason, note",
                agent=agent,
            )

            crew = Crew(agents=[agent], tasks=[task], process=Process.sequential, verbose=False)
            result = crew.kickoff()

            llm_parsed = _json.loads(str(result).strip().lstrip("```json").rstrip("```"))
            det = get_ScoringEngine().combine_entry_scores(trend_score, tl_score)
            det["_llm_override"] = llm_parsed.get("override", False)
            det["_llm_reasoning"] = llm_parsed.get("override_reason", llm_parsed.get("note", ""))

            if llm_parsed.get("override"):
                det["go"] = llm_parsed.get("go", det["go"])
                det["signal"] = llm_parsed.get("signal", det["signal"])
                det["confidence"] = llm_parsed.get("confidence", det["confidence"])
                det["reasoning"] += f" | LLM OVERRIDE: {llm_parsed.get('override_reason', '')}"

            return det
        except Exception as e:
            det = get_ScoringEngine().combine_entry_scores(trend_score, tl_score)
            det["_llm_override"] = False
            det["_llm_reasoning"] = f"LLM call failed: {e} — deterministic fallback"
            return det
