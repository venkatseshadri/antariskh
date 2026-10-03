import os
import math
import logging
from pathlib import Path
from datetime import datetime as _dt

from desk.state.desk_state import desk
from desk.models.market_regime import MarketRegime
from desk.models.desk_phase import DeskPhase

logger = logging.getLogger("TradingDesk")


def engine_scout_regime(mock_vix: float = None, mock_nifty: float = None) -> MarketRegime:
    if mock_vix is not None or mock_nifty is not None:
        vix = mock_vix if mock_vix is not None else 18.5
        nifty = mock_nifty if mock_nifty is not None else 24500.0
        adx = 22.5 if vix > 18 else 15.0
        st = "DOWN" if nifty < 24000 else "UP"
        source = "mock_args"
    elif os.environ.get("ANTARIKSH_MOCK_MODE", "0") == "1":
        vix = float(os.environ.get("ANTARIKSH_MOCK_VIX", "18.5"))
        nifty = float(os.environ.get("ANTARIKSH_MOCK_NIFTY", "24500.0"))
        adx = 22.5 if vix > 18 else 15.0
        st = "DOWN" if nifty < 24000 else "UP"
        source = "mock_env"
    else:
        db_row = _read_live_market_data()
        if db_row:
            nifty = (
                float(db_row[3])
                if db_row[3] is not None
                and not (isinstance(db_row[3], float) and math.isnan(db_row[3]))
                else 24500.0
            )
            vix = (
                float(db_row[2])
                if db_row[2] is not None
                and not (isinstance(db_row[2], float) and math.isnan(db_row[2]))
                else 18.5
            )
            adx_raw = db_row[0]
            adx = (
                float(adx_raw)
                if adx_raw is not None and not (isinstance(adx_raw, float) and math.isnan(adx_raw))
                else 0.0
            )
            st_raw = db_row[1] or ""
            st = "DOWN" if "bear" in str(st_raw).lower() else "UP"
            source = "duckdb_live"
        else:
            logger.warning("SCOUT: DuckDB read failed — using fallback defaults")
            vix = 18.5
            nifty = 24500.0
            adx = 15.0
            st = "UP"
            source = "fallback"

    regime_type = "SIDEWAYS"
    if vix > 20:
        regime_type = "TRENDING_BEAR" if nifty < 24000 else "TRENDING_BULL"
    if adx > 25 and st in ("UP", "DOWN"):
        if st == "UP":
            regime_type = "TRENDING_BULL"
        else:
            regime_type = "TRENDING_BEAR"

    regime = MarketRegime(
        regime=regime_type,
        vix=vix,
        nifty_spot=nifty,
        adx=adx,
        supertrend=st,
        gap_pct=0.0,
        event_day=False,
        timestamp=_dt.now().isoformat(),
    )
    desk.regime = regime
    desk.transition(DeskPhase.PREPARATION)
    logger.info(
        f"SCOUT → Regime: {regime_type} | VIX={vix} | NIFTY={nifty} | "
        f"ADX={adx} | ST={st} | source={source}"
    )
    return regime


def _read_live_market_data():
    return _read_penguin_sqlite()


def _read_penguin_sqlite():
    try:
        import sqlite3 as _sqlite3

        db_path = Path("/home/trading_ceo/projects/varaha/data/capture_nifty.sqlite")
        if not db_path.exists():
            return None
        conn = _sqlite3.connect(str(db_path))
        row = conn.execute(
            """SELECT e.adx, e.supertrend_direction, e.india_vix, m.close
               FROM market_data m
               LEFT JOIN market_data_enriched e
                 ON m.timestamp = e.timestamp AND m.instrument = e.instrument
               WHERE m.instrument = 'NIFTY'
                 AND e.adx IS NOT NULL
               ORDER BY m.timestamp DESC LIMIT 1"""
        ).fetchone()
        conn.close()
        return row
    except Exception as e:
        logger.debug("SCOUT: Penguin SQLite query failed: %s", e)
        return None
