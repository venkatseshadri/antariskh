from typing import Any, Dict, List

from tools.ta._facade_ref import _ta


def validate_trade(spec: Dict[str, Any], trade: Dict[str, Any]) -> Dict:
    """Validate trade against PM strategy spec.

    Checks all SPEC_FIELDS: type, strikes, wings, lots, sl, tsl, broker.
    CRITICAL mismatches mean trade should be blocked.
    WARNING mismatches mean advisory flag raised.

    Returns:
        {valid: bool, violations: [{field, expected, actual, severity}, ...]}
    """
    ta = _ta()
    violations = []

    for field in ta.SPEC_FIELDS:
        expected = spec.get(field)
        actual = trade.get(field)

        if actual is None and expected is not None:
            violations.append(
                {
                    "field": field,
                    "expected": expected,
                    "actual": "MISSING",
                    "severity": "CRITICAL" if field in ta.CRITICAL_FIELDS else "WARNING",
                }
            )
            continue

        if expected is None:
            continue

        if isinstance(expected, list):
            if actual != expected:
                violations.append(
                    {
                        "field": field,
                        "expected": expected,
                        "actual": actual,
                        "severity": "CRITICAL" if field in ta.CRITICAL_FIELDS else "WARNING",
                    }
                )
        elif field in ("strikes",):
            if actual != expected:
                violations.append(
                    {
                        "field": field,
                        "expected": expected,
                        "actual": actual,
                        "severity": "CRITICAL",
                    }
                )
        elif actual != expected:
            violations.append(
                {
                    "field": field,
                    "expected": expected,
                    "actual": actual,
                    "severity": "CRITICAL" if field in ta.CRITICAL_FIELDS else "WARNING",
                }
            )

    return {"valid": len(violations) == 0, "violations": violations}


def check_slippage(
    expected_strike: float,
    actual_fill: float,
    tolerance: float = 50,
) -> Dict:
    """Check order fill slippage against tolerance.

    Returns:
        {ok: bool, slippage: float, evidence: str}
    """
    slippage = abs(actual_fill - expected_strike)
    ok = slippage <= tolerance
    return {
        "ok": ok,
        "slippage": round(slippage, 1),
        "evidence": (
            f"Slippage: {slippage:.1f} pts (expected {expected_strike}, "
            f"filled {actual_fill}, tolerance ±{tolerance})"
        ),
    }


def detect_duplicate(trade: Dict, session_trades: List[Dict]) -> Dict:
    """Check if trade duplicates an existing one in the same session.

    Duplicate = same type + same strikes + same lots.
    Trade IDs are ignored (IDs may differ for same trade if retried).

    Returns:
        {duplicate: bool, matched_with: str | None}
    """
    key_fields = ("type", "strikes", "lots")
    for existing in session_trades:
        if all(trade.get(f) == existing.get(f) for f in key_fields):
            return {
                "duplicate": True,
                "matched_with": existing.get("trade_id", "unknown"),
            }
    return {"duplicate": False, "matched_with": None}
