from typing import Any, Dict

from tools.ta._facade_ref import _ta


def _expected_daily_range(spot: float, vix: float) -> float:
    """Expected 1-day move in points: VIX/100 * spot / sqrt(252)."""
    ta = _ta()
    return (vix / 100.0) * spot / ta.math.sqrt(252)


def _min_wing_for_vix(vix: float) -> int:
    """Minimum viable wing width for given VIX. Interpolates MIN_WING_BY_VIX."""
    minimums = _ta().MIN_WING_BY_VIX
    bands = sorted(minimums.keys())
    vix = max(bands[0], min(bands[-1], vix))
    for i in range(len(bands) - 1):
        if vix <= bands[i + 1]:
            lo, hi = bands[i], bands[i + 1]
            frac = (vix - lo) / (hi - lo) if hi != lo else 0
            return round(minimums[lo] + frac * (minimums[hi] - minimums[lo]))
    return minimums[bands[-1]]


def validate_strike_logic(
    spec: Dict[str, Any],
    vix: float,
    nifty_spot: float,
    grid: int = 50,
) -> Dict:
    """Validate that strikes make market sense for an options trade.

    Checks:
    1. ATM sell strikes are on the grid (e.g., 24500, 24550 on 50-grid)
    2. Wing width is adequate for current VIX
    3. Expiry is current week (not expired, not too far)

    Args:
        spec: PM strategy spec dict {type, strikes, wings, lots, sl, tsl}
        vix: Current VIX
        nifty_spot: Current spot price
        grid: Strike grid (50 for NIFTY)

    Returns:
        {valid, issues: [{field, expected, actual, severity}], evidence}
    """
    ta = _ta()
    issues = []
    strikes = spec.get("strikes", [])
    strategy_type = spec.get("type", "")
    wing_width = spec.get("wings", 300)

    atm_strike = round(nifty_spot / grid) * grid
    atm_sells = []
    for s in strikes:
        if s == atm_strike:
            atm_sells.append(s)
        elif s == atm_strike + grid or s == atm_strike - grid:
            pass

    if strategy_type == "IRON_FLY":
        sell_strikes = [
            s for s in strikes if s in (atm_strike, atm_strike + grid, atm_strike - grid)
        ]
        if len(sell_strikes) < 2:
            issues.append(
                {
                    "field": "strikes",
                    "expected": f"Two sell legs near ATM ({atm_strike})",
                    "actual": f"Sell legs at: {sell_strikes}",
                    "severity": "CRITICAL",
                }
            )

    min_wing = ta._min_wing_for_vix(vix)
    if wing_width < min_wing:
        issues.append(
            {
                "field": "wings",
                "expected": f"≥{min_wing} (VIX={vix:.1f})",
                "actual": wing_width,
                "severity": "WARNING",
            }
        )

    if wing_width <= 0:
        issues.append(
            {
                "field": "wings",
                "expected": ">0",
                "actual": wing_width,
                "severity": "CRITICAL",
            }
        )
    if wing_width > 1000:
        issues.append(
            {
                "field": "wings",
                "expected": "≤1000 (practical maximum)",
                "actual": wing_width,
                "severity": "WARNING",
            }
        )

    return {
        "valid": len([i for i in issues if i["severity"] == "CRITICAL"]) == 0,
        "issues": issues,
        "evidence": (
            f"ATM={atm_strike}, wings={wing_width}, min_wing@VIX{vix}={min_wing}, "
            f"strikes={strikes}, range={ta._expected_daily_range(nifty_spot, vix):.0f}pts/day"
        ),
    }


def validate_sl_vs_volatility(
    spec: Dict[str, Any],
    vix: float,
    nifty_spot: float,
) -> Dict:
    """Validate stop-loss is adequate for current volatility.

    For delta-neutral strategies (IRON_FLY): P&L is gamma-driven.
    Daily P&L swing ≈ gamma × (day_range)² / 2 × lot_size.
    SL should be ≥ 2× expected gamma P&L swing.

    For directional strategies (CREDIT_SPREAD): P&L is delta-driven.
    Daily P&L swing ≈ |delta| × day_range_pts × lot_size.

    Returns:
        {valid, sl_actual, sl_recommended, daily_pnl_swing, issues, evidence}
    """
    ta = _ta()
    daily_range_pts = ta._expected_daily_range(nifty_spot, vix)
    lots = spec.get("lots", 1)
    lot_size = ta.EXECUTION.nifty_lot_size
    strategy_type = spec.get("type", "")
    wing_width = spec.get("wings", 300)
    sl_actual = spec.get("sl", ta.RISK.daily_sl)

    sigma = vix / 100.0
    T = 3 / 365.0
    atm_gamma = 1.0 / (nifty_spot * sigma * ta.math.sqrt(T)) if sigma > 0 and T > 0 else 0.0003
    gamma_inr = atm_gamma * lot_size

    if strategy_type == "CREDIT_SPREAD":
        delta_est = 0.3
        daily_pnl_swing = abs(delta_est) * daily_range_pts * lot_size * lots
    else:
        daily_pnl_swing = gamma_inr * (daily_range_pts**2) / 2.0 * lots

    sl_recommended = daily_pnl_swing * ta.SL_VIX_MULTIPLIER

    issues = []
    if sl_actual < sl_recommended:
        issues.append(
            {
                "field": "sl",
                "expected": f"≥₹{sl_recommended:,.0f}",
                "actual": f"₹{sl_actual:,.0f}",
                "severity": "WARNING",
            }
        )

    tsl = spec.get("tsl", 250)
    if tsl < daily_range_pts and strategy_type != "CREDIT_SPREAD":
        issues.append(
            {
                "field": "tsl",
                "expected": f"≥{daily_range_pts:.0f} pts",
                "actual": f"{tsl} pts",
                "severity": "WARNING",
            }
        )

    return {
        "valid": len(issues) == 0,
        "sl_actual": sl_actual,
        "sl_recommended": round(sl_recommended),
        "daily_range_points": round(daily_range_pts, 1),
        "daily_pnl_swing": round(daily_pnl_swing),
        "gamma_estimate": round(gamma_inr, 6),
        "vix": vix,
        "lots": lots,
        "issues": issues,
        "evidence": (
            f"VIX={vix}, day_range={daily_range_pts:.0f}pts, gamma={gamma_inr:.6f}/lot, "
            f"daily_PnL_swing≈₹{daily_pnl_swing:,.0f}, SL=₹{sl_actual:,.0f}, "
            f"recommended≥₹{sl_recommended:,.0f}"
        ),
    }


def generate_options_validation_report(
    spec: Dict[str, Any],
    vix: float,
    nifty_spot: float,
) -> Dict:
    """Run all options market validations and produce a combined pass/fail report.

    Uses validate_strike_logic + validate_sl_vs_volatility.
    Does NOT call external APIs — all checks are deterministic against spec and VIX.

    Returns:
        {valid, checks: {strike_check, sl_check}, evidence, text}
    """
    ta = _ta()
    strike_check = ta.validate_strike_logic(spec, vix, nifty_spot)
    sl_check = ta.validate_sl_vs_volatility(spec, vix, nifty_spot)

    all_valid = strike_check["valid"] and sl_check["valid"]
    all_issues = strike_check.get("issues", []) + sl_check.get("issues", [])

    lines = [
        "# Options Market Validation",
        f"**Strategy:** {spec.get('type', '?')}",
        f"**Spot:** ₹{nifty_spot:,.0f}  |  VIX: {vix:.1f}",
        f"**Strikes:** {spec.get('strikes', [])}",
        f"**Wings:** {spec.get('wings', '?')}  |  **Lots:** {spec.get('lots', '?')}",
        f"**SL:** ₹{spec.get('sl', '?'):,}  |  **TSL:** {spec.get('tsl', '?')}pts",
        "",
        "## Strike Logic",
        f"- Strikes valid: {'YES ✅' if strike_check['valid'] else 'NO ❌'}",
    ]
    for issue in strike_check.get("issues", []):
        lines.append(
            f"  - [{issue['severity']}] {issue['field']}: expected {issue['expected']}, got {issue['actual']}"
        )

    lines += [
        "",
        "## Volatility-Adjusted SL",
        f"- SL adequate: {'YES ✅' if sl_check['valid'] else 'NO ⚠️'}",
        f"- Daily range: {sl_check['daily_range_points']}pts",
        f"- Daily P&L swing: ₹{sl_check.get('daily_pnl_swing', 0):,} (gamma estimate)",
        f"- SL actual: ₹{sl_check['sl_actual']:,}  |  Recommended: ≥₹{sl_check['sl_recommended']:,}",
        f"- TSL: {spec.get('tsl', '?')}pts vs {sl_check['daily_range_points']}pts daily range",
    ]
    for issue in sl_check.get("issues", []):
        lines.append(
            f"  - [{issue['severity']}] {issue['field']}: expected {issue['expected']}, got {issue['actual']}"
        )

    lines += [
        "",
        f"**Verdict:** {'✅ Options market validation PASSED' if all_valid else '⚠️ Issues found — review before execution'}",
    ]

    return {
        "valid": all_valid,
        "checks": {
            "strike_check": strike_check,
            "sl_check": sl_check,
        },
        "issues": all_issues,
        "text": "\n".join(lines),
    }
