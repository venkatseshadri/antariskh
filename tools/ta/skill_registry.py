import json
from typing import Dict

from tools.ta._facade_ref import _ta

SKILL_REGISTRY = {
    "indicators": {
        "adx": {
            "name": "Average Directional Index",
            "range": "0-100",
            "interpretation": ">25 trending, >35 strong trend, <20 no trend",
            "use": "Determines if market is trending or sideways. High ADX = Iron Fly viable. Low ADX = Iron Condor preferred.",
            "data_source": "DuckDB market_data.adx",
        },
        "supertrend": {
            "name": "SuperTrend",
            "range": "BULLISH / BEARISH / NEUTRAL",
            "interpretation": "Trend direction. BULLISH = uptrend, BEARISH = downtrend.",
            "use": "Confirms ADX direction. Bearish SuperTrend + high ADX = credit spread signals.",
            "data_source": "DuckDB market_data.supertrend_direction",
        },
        "rsi": {
            "name": "Relative Strength Index",
            "range": "0-100",
            "interpretation": ">70 overbought, <30 oversold",
            "use": "Overbought RSI + high ADX = Iron Fly preference (expect reversion).",
            "data_source": "DuckDB market_data.rsi",
        },
        "atr": {
            "name": "Average True Range",
            "range": "points",
            "interpretation": "Daily volatility in points. ATR * 1.5 = expected range.",
            "use": "Helps set wing width and stop-loss. High ATR = wider wings needed.",
            "data_source": "DuckDB market_data.atr",
        },
        "ema_crossover": {
            "name": "EMA 5/20 Crossover",
            "range": "ALIGNED / DIVERGENT",
            "interpretation": "EMA5 > EMA20 = short-term bullish momentum",
            "use": "Confirms SuperTrend direction. Aligned EMAs = stronger conviction.",
            "data_source": "DuckDB market_data.ema_5, ema_20",
        },
        "vwap": {
            "name": "Volume-Weighted Average Price",
            "range": "ABOVE / BELOW",
            "interpretation": "Spot > VWAP = bullish intraday bias, < VWAP = bearish.",
            "use": "Intraday bias confirmation. Trade with VWAP direction.",
            "data_source": "DuckDB market_data.vwap",
        },
    },
    "greeks": {
        "delta": {
            "name": "Delta (Δ)",
            "range": "0 to 1 (calls), -1 to 0 (puts)",
            "interpretation": "Rate of option price change per ₹1 spot move. ATM = ~0.5, deep OTM = ~0.1.",
            "use": "Iron Butterfly wings should be at ~0.15-0.20 delta. ATM sells at ~0.50 delta. Delta-neutral = net zero — price moves don't affect P&L much (gamma-driven).",
        },
        "gamma": {
            "name": "Gamma (Γ)",
            "range": "positive, peaks at ATM",
            "interpretation": "Rate of delta change. High gamma near expiry = position P&L is sensitive to spot moves.",
            "use": "Iron Butterfly: gamma * (dS)² / 2 = daily P&L swing. Used to set SL.",
            "data_source": "DuckDB market_data.agg_gamma",
        },
        "theta": {
            "name": "Theta (Θ)",
            "range": "negative for option buyers, positive for sellers",
            "interpretation": "Time decay per day. ATM options decay fastest near expiry.",
            "use": "Iron Butterfly is theta-positive (you sell ATM). Near expiry (~3 days), theta accelerates. Good for sellers — you profit from time passing.",
            "data_source": "DuckDB market_data.agg_theta",
        },
        "vega": {
            "name": "Vega (ν)",
            "range": "positive, peaks at ATM",
            "interpretation": "Option price change per 1% VIX change.",
            "use": "High VIX entry → VIX crush → vega profit. Low VIX entry → VIX spike → vega loss. Monitor INDIAVIX trend.",
            "data_source": "DuckDB market_data.agg_vega",
        },
    },
    "strategies": {
        "iron_fly": {
            "name": "Iron Butterfly",
            "regime": "Trending (ADX > 25)",
            "structure": "Sell ATM CE + PE, buy OTM CE + PE at ±wing",
            "profit": "Premium decay if spot stays near ATM",
            "max_loss": "wing_width × lot_size - premium_received",
            "greeks": "Theta-positive, delta-neutral, gamma-negative near expiry",
            "best_conditions": "VIX 12-18, 3 days to expiry, clear SuperTrend direction, no event day",
        },
        "iron_condor": {
            "name": "Iron Condor",
            "regime": "Sideways (ADX < 25)",
            "structure": "Sell OTM CE + PE, buy further OTM CE + PE",
            "profit": "Premium decay if spot stays in range",
            "max_loss": "wing_width × lot_size - premium_received",
            "greeks": "Theta-positive, delta-neutral, lower gamma than IF",
            "best_conditions": "VIX 15-22, range-bound market, no breakout catalyst",
        },
        "credit_spread": {
            "name": "Credit Spread",
            "regime": "Trending Bear/Bull (ADX > 25)",
            "structure": "Sell OTM option, buy further OTM (directional)",
            "profit": "Premium decay + directional move",
            "max_loss": "spread_width × lot_size - premium_received",
            "greeks": "Theta-positive, delta-directional",
            "best_conditions": "VIX > 18, event day, trend confirmed by SuperTrend",
        },
    },
    "terminology": {
        "vix": "India VIX — fear index. >20 = high uncertainty, <12 = complacency. Daily range ≈ VIX/100 * spot / sqrt(252)",
        "lot_size": "NIFTY = 65 shares per lot. SENSEX = 20. BANKNIFTY = 30. Lot sizes change when NSE revises them (last: 2026-07) — verify against config/lot_size.py or the broker scrip master, don't trust this text as current.",
        "wing_width": "Distance in points between ATM sell strike and OTM buy (hedge) strike. Wider = more protection, more margin. Narrower = cheaper, higher breach risk.",
        "strike_grid": "NIFTY strikes are on 50-point grid (24500, 24550, 24600...). SENSEX on 100-point. Always snap to grid.",
        "atm_strike": "Round(spot / grid) × grid. The strike closest to current spot price.",
        "sl_vs_volatility": "SL should cover at least 1.5× expected daily range. For IF: gamma-driven P&L swing. For CS: delta-driven.",
        "expiry_weekly": "NIFTY weekly expiry = every Thursday. 3 days to expiry = best theta. 0 days (expiry day) = high gamma risk.",
    },
}


def list_available_skills(category: str = None) -> Dict:
    """Return the skill registry for a category or all categories.

    Args:
        category: 'indicators', 'greeks', 'strategies', 'terminology', or None for all.

    Returns:
        {category: {skill_name: {name, description, ...}}}
    """
    registry = _ta().SKILL_REGISTRY
    if category and category in registry:
        return {category: registry[category]}
    return registry


def get_skill_info(skill_name: str) -> Dict:
    """Look up a specific skill by name across all categories.

    Args:
        skill_name: e.g., 'adx', 'delta', 'iron_fly', 'wing_width'

    Returns:
        {skill_name, category, info}
    """
    registry = _ta().SKILL_REGISTRY
    for category, skills in registry.items():
        if skill_name.lower() in skills:
            return {
                "skill": skill_name,
                "category": category,
                "info": skills[skill_name.lower()],
            }
    return {
        "skill": skill_name,
        "error": "Not found",
        "available_categories": list(registry.keys()),
    }


def search_skills(query: str) -> Dict:
    """Search skills by keyword across all categories."""
    results = []
    q = query.lower()
    for category, skills in _ta().SKILL_REGISTRY.items():
        for sname, sinfo in skills.items():
            if isinstance(sinfo, str):
                text = sname + " " + sinfo
                is_dict = False
            elif isinstance(sinfo, dict):
                text = sname + " " + " ".join(str(v) for v in sinfo.values())
                is_dict = True
            else:
                continue
            if q in text.lower():
                results.append(
                    {
                        "skill": sname,
                        "category": category,
                        "name": sinfo.get("name", sname) if is_dict else sname,
                        "snippet": (
                            sinfo
                            if isinstance(sinfo, str)
                            else sinfo.get("interpretation", sinfo.get("use", str(sinfo)))
                        )[:120],
                    }
                )
    return {"query": query, "results": results[:10]}


def load_skill_file(skill_file: str) -> Dict:
    """Load a skill knowledge file from the skills/ directory.

    Args:
        skill_file: Filename in skills/ dir (e.g., 'options-fundamentals.json',
                    'technical-scout.json')

    Returns:
        {file, title, categories: {category: {skill_name: info}}}
    """
    ta = _ta()
    fp = ta.SKILLS_DIR / skill_file
    if not fp.exists():
        available = [f.name for f in ta.SKILLS_DIR.glob("*.json")] if ta.SKILLS_DIR.exists() else []
        return {
            "file": skill_file,
            "error": f"Not found in skills/",
            "available": available,
        }

    try:
        data = ta.json.loads(fp.read_text())
        return {
            "file": skill_file,
            "title": data.get("title", "Untitled"),
            "version": data.get("version", "1.0"),
            "description": data.get("description", ""),
            "categories": list(data.get("categories", {}).keys()),
            "full_content": data,
        }
    except Exception as e:
        return {"file": skill_file, "error": str(e)[:200]}
