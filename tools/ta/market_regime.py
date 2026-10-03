from typing import Any, Dict

from tools.ta._facade_ref import _ta


def detect_market_regime(
    adx: float = None,
    supertrend: str = None,
    vix: float = None,
    indicators: Dict[str, Any] = None,
    target_date: str = None,
) -> Dict:
    """Detect market regime from DuckDB live data or for a specific date.

    Priority: provided parameters > indicators dict > DuckDB query.
    Uses ADX for trend strength, SuperTrend for direction, VIX for volatility context.

    Args:
        adx, supertrend, vix: Override values (for testing or programmatic use).
        indicators: Dict with keys 'adx', 'supertrend_direction', 'vix', 'spot'.
        target_date: ISO date string (YYYY-MM-DD). If provided, queries the last
                     row ON or BEFORE that date. Default None = latest data.

    Returns:
        {regime, adx, supertrend_direction, vix, vix_context,
         spot, suitable_strategies, evidence, data_source, target_date}
    """
    ta = _ta()
    spot = None
    data_source = "parameter"

    if adx is None or supertrend is None or vix is None:
        try:
            import duckdb

            if ta.DUCKDB_NIFTY.exists():
                con = duckdb.connect(str(ta.DUCKDB_NIFTY), read_only=True)

                if target_date:
                    row = con.execute(
                        """
                        SELECT adx, supertrend_direction, india_vix, spot
                        FROM market_data
                        WHERE adx IS NOT NULL AND date <= ?
                        ORDER BY id DESC
                        LIMIT 1
                    """,
                        [target_date],
                    ).fetchone()
                    data_source = "duckdb"
                else:
                    row = con.execute("""
                        SELECT adx, supertrend_direction, india_vix, spot
                        FROM market_data
                        WHERE adx IS NOT NULL
                        ORDER BY id DESC
                        LIMIT 1
                    """).fetchone()
                    data_source = "duckdb"

                con.close()
                if row:
                    if adx is None:
                        adx = row[0]
                    if supertrend is None:
                        supertrend = row[1]
                    if vix is None:
                        vix = row[2]
                    spot = row[3]
        except Exception:
            pass

    if indicators:
        if adx is None:
            adx = indicators.get("adx", indicators.get("ADX", 20.0))
        if supertrend is None:
            supertrend = indicators.get(
                "supertrend_direction",
                indicators.get("supertrend_1min", indicators.get("supertrend", "NEUTRAL")),
            ).upper()
        if vix is None:
            vix = indicators.get("vix", indicators.get("india_vix", indicators.get("VIX", 15.0)))
        if spot is None:
            spot = indicators.get("spot", indicators.get("nifty_spot"))

    adx = float(adx or 20.0)
    supertrend = (supertrend or "NEUTRAL").upper().strip()
    vix = float(vix or 15.0)
    spot = float(spot) if spot else None

    if adx >= ta.ADX_STRONG_TREND:
        if supertrend == "BULLISH":
            regime, suitable = "TRENDING_BULL", ["IRON_FLY"]
        elif supertrend == "BEARISH":
            regime, suitable = "TRENDING_BEAR", ["CREDIT_SPREAD"]
        else:
            regime, suitable = "TRENDING_UNCLEAR", ["IRON_FLY", "CREDIT_SPREAD"]
    elif adx >= ta.ADX_TRENDING_THRESHOLD:
        if supertrend == "BULLISH":
            regime, suitable = "TRENDING_BULL", ["IRON_FLY"]
        elif supertrend == "BEARISH":
            regime, suitable = "TRENDING_BEAR", ["CREDIT_SPREAD"]
        else:
            regime, suitable = "TRENDING_UNCLEAR", ["IRON_FLY"]
    else:
        regime, suitable = "SIDEWAYS", ["IRON_FLY"]

    vix_ctx = "LOW" if vix < 14 else "NORMAL" if vix < 20 else "HIGH" if vix < 25 else "EXTREME"

    evidence_parts = [
        f"ADX={adx:.1f} (trend≥{ta.ADX_TRENDING_THRESHOLD}, strong≥{ta.ADX_STRONG_TREND})",
        f"SuperTrend={supertrend}",
        f"VIX={vix:.1f}({vix_ctx})",
    ]
    if target_date:
        evidence_parts.insert(0, f"Date={target_date}")
    if spot:
        evidence_parts.append(f"Spot={spot:,.0f}")
    evidence_parts.append(f"Source: {data_source}")

    return {
        "regime": regime,
        "adx": round(adx, 1),
        "supertrend_direction": supertrend,
        "vix": round(vix, 1),
        "vix_context": vix_ctx,
        "spot": round(spot, 2) if spot else None,
        "suitable_strategies": suitable,
        "valid": True,
        "data_source": data_source,
        "target_date": target_date,
        "evidence": " | ".join(evidence_parts),
    }
