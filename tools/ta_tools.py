"""Trading Analyst deterministic tools.

Validates trade execution against PM strategy spec.
Reports compliance to PM, execution ledger to AM.

v2: Options Market Analyst tools — validates trade PLAN (not just execution)
against options market reality: greeks, strikes, premiums, volatility.
"""

import json
import math
import os
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Dict, List, Any, Optional, Tuple

from config.db_paths import get_v31_db_path as _get_v31_db_path
from risk_config import RISK, EXECUTION
from tools.ta.market_regime import detect_market_regime
from tools.ta.options_validation import (
    _expected_daily_range,
    _min_wing_for_vix,
    generate_options_validation_report,
    validate_sl_vs_volatility,
    validate_strike_logic,
)
from tools.ta.reports import generate_compliance_report, generate_execution_ledger
from tools.ta.skill_registry import (
    SKILL_REGISTRY,
    get_skill_info,
    list_available_skills,
    load_skill_file,
    search_skills,
)
from tools.ta.trade_validation import check_slippage, detect_duplicate, validate_trade

DUCKDB_DATA_DIR = Path("/home/trading_ceo/projects/varaha/data")
DUCKDB_NIFTY = _get_v31_db_path("NIFTY")

IST = timezone(timedelta(hours=5, minutes=30))

SPEC_FIELDS = ["type", "strikes", "wings", "lots", "sl", "tsl", "broker"]

CRITICAL_FIELDS = {"type", "strikes", "lots", "sl"}
WARNING_FIELDS = {"wings", "tsl", "broker"}

SLIPPAGE_TOLERANCE = 50

SKILLS_DIR = Path(__file__).parent.parent / "skills"

ADX_TRENDING_THRESHOLD = 25
ADX_STRONG_TREND = 35

MIN_WING_BY_VIX = {
    10: 100,
    12: 150,
    15: 200,
    18: 250,
    20: 300,
    25: 350,
    30: 400,
}

MAX_SHORT_PREMIUM_RATIO = 0.04

SL_VIX_MULTIPLIER = 1.5


def _now_ist() -> str:
    return datetime.now(IST).strftime("%H:%M:%S IST")
