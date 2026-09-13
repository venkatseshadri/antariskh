"""Entry Agent Tools Facade — backwards compatibility after encapsulation."""

import os as _os

MULTITF_SOURCE = _os.environ.get("MULTITF_SOURCE", "sqlite")  # "duckdb" | "sqlite"
TF_WINDOWS = [5, 15, 30, 60, 240, 1440]

from tools.entry.database_connector import DatabaseConnector
from tools.entry.redis_candle_service import RedisCandleService
from tools.entry.compute_service import ComputeService
from tools.entry.trend_query import TrendQuery
from tools.entry.momentum_query import MomentumQuery
from tools.entry.volatility_query import VolatilityQuery
from tools.entry.volume_query import VolumeQuery
from tools.entry.options_query import OptionsQuery
from tools.entry.flow_query import FlowQuery
from tools.entry.macro_query import MacroQuery
from tools.entry.traffic_light_query import TrafficLightQuery
from tools.entry.scoring_engine import ScoringEngine
from tools.entry.decision_engine import DecisionEngine
from tools.entry.all_families_query import AllFamiliesQuery


def _multitf_is_stale(*args, **kwargs):
    return DatabaseConnector._multitf_is_stale(*args, **kwargs)


def _capture_sqlite_path(*args, **kwargs):
    return DatabaseConnector._capture_sqlite_path(*args, **kwargs)


def _open_sqlite(*args, **kwargs):
    return DatabaseConnector._open_sqlite(*args, **kwargs)


def _snapshot(*args, **kwargs):
    return DatabaseConnector._snapshot(*args, **kwargs)


def _v4_db_path(*args, **kwargs):
    return DatabaseConnector._v4_db_path(*args, **kwargs)


def _v31_db_path(*args, **kwargs):
    return DatabaseConnector._v31_db_path(*args, **kwargs)


def _open_db(*args, **kwargs):
    return DatabaseConnector._open_db(*args, **kwargs)


def _r(*args, **kwargs):
    return ComputeService._r(*args, **kwargs)


def query_trend(*args, **kwargs):
    return TrendQuery.query_trend(*args, **kwargs)


def _query_trend_sqlite(*args, **kwargs):
    return TrendQuery._query_trend_sqlite(*args, **kwargs)


def query_momentum(*args, **kwargs):
    return MomentumQuery.query_momentum(*args, **kwargs)


def _query_momentum_sqlite(*args, **kwargs):
    return MomentumQuery._query_momentum_sqlite(*args, **kwargs)


def query_volatility(*args, **kwargs):
    return VolatilityQuery.query_volatility(*args, **kwargs)


def _query_volatility_sqlite(*args, **kwargs):
    return VolatilityQuery._query_volatility_sqlite(*args, **kwargs)


def query_volume(*args, **kwargs):
    return VolumeQuery.query_volume(*args, **kwargs)


def _query_volume_sqlite(*args, **kwargs):
    return VolumeQuery._query_volume_sqlite(*args, **kwargs)


def query_options(*args, **kwargs):
    return OptionsQuery.query_options(*args, **kwargs)


def query_flow(*args, **kwargs):
    return FlowQuery.query_flow(*args, **kwargs)


def query_macro(*args, **kwargs):
    return MacroQuery.query_macro(*args, **kwargs)


def _query_macro_sqlite(*args, **kwargs):
    return MacroQuery._query_macro_sqlite(*args, **kwargs)


def query_traffic_light(*args, **kwargs):
    return TrafficLightQuery.query_traffic_light(*args, **kwargs)


def _redis_connect(*args, **kwargs):
    return RedisCandleService._redis_connect(*args, **kwargs)


def _redis_queue_key(*args, **kwargs):
    return RedisCandleService._redis_queue_key(*args, **kwargs)


def get_live_candles(*args, **kwargs):
    return RedisCandleService.get_live_candles(*args, **kwargs)


def _aggregate_redis_bars(*args, **kwargs):
    return RedisCandleService._aggregate_redis_bars(*args, **kwargs)


def score_trend_redis(*args, **kwargs):
    return ScoringEngine.score_trend_redis(*args, **kwargs)


def _compute_sma_from_bars(*args, **kwargs):
    return ComputeService._compute_sma_from_bars(*args, **kwargs)


def _get_latest_indicator(*args, **kwargs):
    return ComputeService._get_latest_indicator(*args, **kwargs)


def _aggregate_to_tf(*args, **kwargs):
    return RedisCandleService._aggregate_to_tf(*args, **kwargs)


def _get_gap_from_redis(*args, **kwargs):
    return RedisCandleService._get_gap_from_redis(*args, **kwargs)


def _compute_completion_by_tf(*args, **kwargs):
    return RedisCandleService._compute_completion_by_tf(*args, **kwargs)


def score_traffic_light_redis(*args, **kwargs):
    return ScoringEngine.score_traffic_light_redis(*args, **kwargs)


def _load_weights(*args, **kwargs):
    return DecisionEngine._load_weights(*args, **kwargs)


def score_trend(*args, **kwargs):
    return ScoringEngine.score_trend(*args, **kwargs)


def score_traffic_light(*args, **kwargs):
    return ScoringEngine.score_traffic_light(*args, **kwargs)


def score_regime(*args, **kwargs):
    return ScoringEngine.score_regime(*args, **kwargs)


def combine_entry_scores(*args, **kwargs):
    return ScoringEngine.combine_entry_scores(*args, **kwargs)


def rl_update_weights(*args, **kwargs):
    return DecisionEngine.rl_update_weights(*args, **kwargs)


def llm_entry_decision(*args, **kwargs):
    return DecisionEngine.llm_entry_decision(*args, **kwargs)


def query_all_families(*args, **kwargs):
    return AllFamiliesQuery.query_all_families(*args, **kwargs)
