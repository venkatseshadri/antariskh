"""Post-Mortem Analyst deterministic tools.

Review trades, run counterfactuals, detect patterns, recommend PM adjustments.
Now with DuckDB analysis, strategy selection, and ChromaDB RAG learning.
"""

from typing import Any, Dict, List, Optional, Tuple
from pathlib import Path
import os

from config.db_paths import get_v31_db_path
from tools.pa import (
    analyze_entry_window,
    analyze_lot_scaling,
    analyze_ohlc_shape,
    analyze_sl_optimization,
    analyze_strategy_selection,
    analyze_vix_threshold,
    compare_ohlc_sequence,
    detect_patterns,
    generate_pa_recommendations,
    generate_post_mortem_report,
    load_portfolio_state,
    query_similar_trades_from_rag,
    review_trade,
    run_counterfactuals,
    save_session_state,
    score_confidence,
    snapshot_indicators,
    snapshot_multitf,
    track_missed_opportunities,
    write_trade_review_to_rag,
)

DUCKDB_NIFTY = get_v31_db_path("NIFTY")
DUCKDB_SENSEX = get_v31_db_path("SENSEX")

_rag_manager = None
_state_manager = None


def _get_rag_manager():
    global _rag_manager
    if _rag_manager is None:
        try:
            from brahmand.persistence.rag_manager import RAGManager

            _rag_manager = RAGManager(verbose=False)
        except Exception:
            _rag_manager = False
    return _rag_manager if _rag_manager else None


def _get_state_manager():
    global _state_manager
    if _state_manager is None:
        try:
            from brahmand.persistence.state_manager import StateManager

            _state_manager = StateManager(verbose=False)
        except Exception:
            _state_manager = False
    return _state_manager if _state_manager else None


__all__ = [
    "DUCKDB_NIFTY",
    "DUCKDB_SENSEX",
    "analyze_entry_window",
    "analyze_lot_scaling",
    "analyze_ohlc_shape",
    "analyze_sl_optimization",
    "analyze_strategy_selection",
    "analyze_vix_threshold",
    "compare_ohlc_sequence",
    "detect_patterns",
    "generate_pa_recommendations",
    "generate_post_mortem_report",
    "load_portfolio_state",
    "query_similar_trades_from_rag",
    "review_trade",
    "run_counterfactuals",
    "save_session_state",
    "score_confidence",
    "snapshot_indicators",
    "snapshot_multitf",
    "track_missed_opportunities",
    "write_trade_review_to_rag",
]
