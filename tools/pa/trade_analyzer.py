from typing import Dict, List, Tuple

from tools.pa._facade_ref import _pa


def analyze_sl_optimization(
    trades: List[Dict],
    sl_range: Tuple[int, int] = (1500, 5000),
    step: int = 250,
) -> Dict:
    """Find optimal SL by simulating what PnL would have been at different SL levels.

    For each SL level, re-evaluates past trades: did SL get hit? What was actual PnL?
    Returns the SL that maximizes net PnL.

    Returns:
        {current_sl, recommended_sl, current_pnl, optimized_pnl, improvement, evidence}
    """
    if not trades:
        return {"error": "No trade data", "recommended_sl": None}

    current_sl = trades[0].get("sl_used", 3500)
    current_pnl = sum(t.get("pnl", 0) for t in trades)

    best_sl = current_sl
    best_pnl = current_pnl

    for test_sl in range(sl_range[0], sl_range[1] + 1, step):
        test_pnl = 0
        for t in trades:
            pnl = t.get("pnl", 0)
            low = t.get("low", t.get("entry", 0))
            drawdown = max(0, (t.get("entry", 0) - low)) if t.get("entry") and low else 0
            if pnl < 0 and drawdown >= test_sl:
                test_pnl -= test_sl  # SL hit — capped loss
            else:
                test_pnl += pnl

        if test_pnl > best_pnl:
            best_pnl = test_pnl
            best_sl = test_sl

    improvement = best_pnl - current_pnl
    return {
        "current_sl": current_sl,
        "recommended_sl": best_sl,
        "current_pnl": current_pnl,
        "optimized_pnl": best_pnl,
        "improvement": improvement,
        "evidence": (
            f"SL ₹{best_sl} gives PnL ₹{best_pnl:+,} vs current ₹{current_pnl:+,} "
            f"(₹{improvement:+,}). "
            f"{'RECOMMEND CHANGE' if improvement > 0 else 'CURRENT SL IS OPTIMAL'}"
        ),
    }


def analyze_entry_window(trades: List[Dict]) -> Dict:
    """Find best 30-min entry window by win rate and avg PnL per window."""
    if not trades:
        return {"error": "No trade data"}

    windows: Dict[str, List] = {}
    for t in trades:
        entry = t.get("entry_time", "")
        if len(entry) >= 5:
            hh, mm = entry.split(":")[:2]
            minutes = int(hh) * 60 + int(mm)
            window_start = (minutes // 30) * 30
            w_hh, w_mm = window_start // 60, window_start % 60
            key = f"{w_hh:02d}:{w_mm:02d}"
            windows.setdefault(key, []).append(t)

    best_win_rate = 0.0
    best_window = ""
    current_window_win_rate = 0.0
    results = []

    for wkey, wtrades in sorted(windows.items()):
        wins = sum(1 for t in wtrades if t.get("pnl", 0) > 0)
        avg_pnl = sum(t.get("pnl", 0) for t in wtrades) / len(wtrades) if wtrades else 0
        wr = wins / len(wtrades) if wtrades else 0
        results.append({"window": wkey, "trades": len(wtrades), "win_rate": wr, "avg_pnl": avg_pnl})

        if wr > best_win_rate:
            best_win_rate = wr
            best_window = wkey

    # Current window is typically 10:00-11:30
    current = next(
        (r for r in results if r["window"] in ("10:00", "10:30", "11:00")),
        results[0] if results else None,
    )
    if current:
        current_window_win_rate = current["win_rate"]

    return {
        "best_window": best_window,
        "best_win_rate": round(best_win_rate, 3),
        "current_window_win_rate": round(current_window_win_rate, 3),
        "improvement": round(best_win_rate - current_window_win_rate, 3),
        "all_windows": results,
        "evidence": (
            f"Best window: {best_window} at {best_win_rate:.1%} win rate "
            f"(current: {current_window_win_rate:.1%}, Δ{best_win_rate - current_window_win_rate:+.1%})"
        ),
    }


def analyze_strategy_selection(
    trades: List[Dict],
    market_regime: str = "UNKNOWN",
    current_vix: float = 18.0,
    trend_strength: float = 0.5,
) -> Dict:
    """Recommend strategy (Iron Fly vs Credit Spread) based on regime + historical performance.

    Iron Fly: best in sideways/low-VIX markets. Credit Spread: better in trending/high-VIX.

    Returns: {recommended_strategy, score, rationale, evidence}
    """
    if not trades:
        return {
            "recommended_strategy": "IRON_FLY",  # default conservative
            "confidence": 0.5,
            "evidence": "No trade history",
        }

    # Categorize past trades by strategy type (assume Iron Fly by default if not specified)
    iron_fly_trades = [t for t in trades if t.get("strategy", "IRON_FLY") == "IRON_FLY"]
    credit_spread_trades = [t for t in trades if t.get("strategy") == "CREDIT_SPREAD"]

    # Calculate win rates by strategy
    if iron_fly_trades:
        if_win_rate = sum(1 for t in iron_fly_trades if t.get("pnl", 0) > 0) / len(iron_fly_trades)
        if_avg_pnl = sum(t.get("pnl", 0) for t in iron_fly_trades) / len(iron_fly_trades)
    else:
        if_win_rate, if_avg_pnl = 0.0, 0.0

    if credit_spread_trades:
        cs_win_rate = sum(1 for t in credit_spread_trades if t.get("pnl", 0) > 0) / len(
            credit_spread_trades
        )
        cs_avg_pnl = sum(t.get("pnl", 0) for t in credit_spread_trades) / len(credit_spread_trades)
    else:
        cs_win_rate, cs_avg_pnl = 0.0, 0.0

    # Score based on regime + performance
    if_score = 0.0
    cs_score = 0.0

    # Regime signal
    if market_regime == "SIDEWAYS" or (current_vix >= 15 and current_vix <= 22):
        if_score += 60  # Iron Fly thrives in low-volatility, sideways
    elif market_regime == "TRENDING" or current_vix > 25:
        cs_score += 60  # Credit Spread better in trending, high-vol

    # Historical performance
    if if_win_rate > cs_win_rate:
        if_score += 20
    elif cs_win_rate > if_win_rate:
        cs_score += 20

    if if_avg_pnl > cs_avg_pnl:
        if_score += 20
    elif cs_avg_pnl > if_avg_pnl:
        cs_score += 20

    recommended = "IRON_FLY" if if_score >= cs_score else "CREDIT_SPREAD"
    confidence = abs(if_score - cs_score) / max(100, if_score + cs_score)
    confidence = min(1.0, max(0.0, confidence))

    return {
        "recommended_strategy": recommended,
        "confidence": round(confidence, 3),
        "iron_fly_score": round(if_score, 1),
        "credit_spread_score": round(cs_score, 1),
        "iron_fly_wr": round(if_win_rate, 3) if iron_fly_trades else None,
        "credit_spread_wr": round(cs_win_rate, 3) if credit_spread_trades else None,
        "iron_fly_avg_pnl": round(if_avg_pnl, 1),
        "credit_spread_avg_pnl": round(cs_avg_pnl, 1),
        "evidence": (
            f"Market regime: {market_regime} (VIX={current_vix}). "
            f"{recommended} recommended ({confidence:.0%} confidence). "
            f"IF: {if_win_rate:.0%} WR, ₹{if_avg_pnl:+,.0f} avg. "
            f"CS: {cs_win_rate:.0%} WR, ₹{cs_avg_pnl:+,.0f} avg."
        ),
    }


def analyze_vix_threshold(trades: List[Dict]) -> Dict:
    """Find VIX breakpoint where Iron Fly stops working."""
    if not trades:
        return {"error": "No trade data"}

    # Sort by VIX and find cutoff
    by_vix = sorted(trades, key=lambda t: t.get("vix_at_entry", 15))
    vix_levels = range(10, 30, 2)
    best_ceiling = 20

    for vix_cut in vix_levels:
        below = [t for t in by_vix if t.get("vix_at_entry", 15) <= vix_cut]
        above = [t for t in by_vix if t.get("vix_at_entry", 15) > vix_cut]
        if above and len(below) >= 5:
            below_wr = sum(1 for t in below if t.get("pnl", 0) > 0) / len(below)
            above_wr = sum(1 for t in above if t.get("pnl", 0) > 0) / len(above)
            if above_wr < below_wr * 0.7:  # significant dropoff
                best_ceiling = vix_cut
                break

    return {
        "vix_ceiling": best_ceiling,
        "evidence": (
            f"VIX ceiling: {best_ceiling} — trades above this VIX show significant "
            f"win rate decline. Current ceiling: 20."
        ),
    }


def analyze_lot_scaling(
    total_available: float,
    total_used: float,
    recent_pnl: float,
    lot_margin: float = 45000,
) -> Dict:
    """Recommend lot scaling based on margin trend and PnL trajectory."""
    free_cash = total_available - total_used
    affordable = int(free_cash / lot_margin)

    # Conservative scaling: require 5x margin buffer per additional lot
    buffer_per_lot = lot_margin * 3  # ₹135k buffer per additional lot
    safe_lots = 1
    for n in range(2, 6):
        if free_cash >= (n * lot_margin + (n - 1) * buffer_per_lot):
            safe_lots = n

    return {
        "current_lots": 1,
        "recommended_lots": min(safe_lots, 2),  # capped at 2 from rules
        "affordable_lots_raw": affordable,
        "safe_lots_with_buffer": safe_lots,
        "free_cash": free_cash,
        "next_scale_at_profit": (safe_lots + 1) * buffer_per_lot - free_cash
        if affordable > 1
        else lot_margin - free_cash,
        "evidence": (
            f"Free cash ₹{free_cash:,.0f} supports {affordable} lots raw, "
            f"{safe_lots} with safety buffer. "
            f"{'READY TO SCALE' if safe_lots >= 2 else f'Need ₹{lot_margin - free_cash:,.0f} more for next lot'}"
        ),
    }


def generate_pa_recommendations(
    trades: List[Dict],
    total_margin_available: float = 0,
    total_margin_used: float = 0,
    market_regime: str = "UNKNOWN",
    current_vix: float = 18.0,
) -> Dict:
    """Run ALL PA analyses and return ranked recommendations for PM.

    This is the ONE function the PA crew task calls.
    Includes: strategy selection, entry window, SL optimization, lot scaling, VIX ceiling.
    """
    recommendations = []
    strategy_analysis = _pa().analyze_strategy_selection(trades, market_regime, current_vix)
    sl_analysis = _pa().analyze_sl_optimization(trades)
    window_analysis = _pa().analyze_entry_window(trades)
    vix_analysis = _pa().analyze_vix_threshold(trades)
    lot_analysis = _pa().analyze_lot_scaling(
        total_margin_available, total_margin_used, sum(t.get("pnl", 0) for t in trades)
    )

    # Rank recommendations by impact (strategy first, then entry, then risk/sizing)
    if strategy_analysis.get("confidence", 0) > 0.5:
        recommendations.append(
            f"STRATEGY: Use {strategy_analysis['recommended_strategy']} "
            f"({strategy_analysis['confidence']:.0%} confidence). "
            f"IF WR: {strategy_analysis.get('iron_fly_wr', '?')}, "
            f"CS WR: {strategy_analysis.get('credit_spread_wr', '?')}"
        )
    if window_analysis.get("improvement", 0) > 0.02:
        recommendations.append(
            f"ENTRY: Shift from current to {window_analysis['best_window']} "
            f"(+{window_analysis['improvement']:+.1%} win rate)"
        )
    if sl_analysis.get("improvement", 0) > 0:
        recommendations.append(
            f"SL: Change from ₹{sl_analysis['current_sl']} to ₹{sl_analysis['recommended_sl']} "
            f"(+₹{sl_analysis['improvement']:+,} PnL)"
        )
    if vix_analysis.get("vix_ceiling", 20) < 20:
        recommendations.append(
            f"VIX: Lower ceiling from 20 to {vix_analysis['vix_ceiling']} "
            f"(avoid low-probability trades)"
        )
    if lot_analysis.get("recommended_lots", 1) > 1:
        recommendations.append(
            f"SCALING: Increase from 1 to {lot_analysis['recommended_lots']} lots "
            f"(₹{lot_analysis['free_cash']:,.0f} free cash)"
        )

    return {
        "recommendations": recommendations,
        "strategy_analysis": strategy_analysis,
        "sl_analysis": sl_analysis,
        "window_analysis": window_analysis,
        "vix_analysis": vix_analysis,
        "lot_analysis": lot_analysis,
        "trades_analyzed": len(trades),
        "evidence": "\n".join(f"  {i + 1}. {r}" for i, r in enumerate(recommendations))
        if recommendations
        else "No improvements found — current strategy is optimal",
    }
