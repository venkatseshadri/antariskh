from typing import Any, Dict, List

from tools.ta._facade_ref import _ta


def generate_compliance_report(
    trade_id: str,
    spec: Dict[str, Any],
    violations: List[Dict],
) -> Dict:
    """Generate compliance report for PM.

    Calculates accuracy as: (fields_checked - violations) / fields_checked.
    Reports each violation with field, expected, actual, severity.

    Returns:
        {title, trade_id, accuracy, violations, text}
    """
    total = len(_ta().SPEC_FIELDS)
    matched = total - len(violations)
    accuracy = round(matched / total, 3) if total > 0 else 1.0

    lines = [
        f"# Compliance Report — {trade_id}",
        f"**Accuracy:** {accuracy:.0%} ({matched}/{total} fields matched)",
        f"**Valid:** {'NO' if violations else 'YES'}",
        "",
    ]

    if violations:
        lines.append("## Violations")
        for v in violations:
            field = v["field"].upper()
            expected = v["expected"]
            actual = v["actual"]
            severity = v["severity"]
            lines.append(f"- **{field}** [{severity}]: expected `{expected}`, got `{actual}`")
    else:
        lines.append("## ✅ All checks passed — trade matches PM spec exactly")

    return {
        "title": f"Compliance Report — {trade_id}",
        "trade_id": trade_id,
        "accuracy": accuracy,
        "violations": violations,
        "text": "\n".join(lines),
    }


def generate_execution_ledger(
    trades: List[Dict[str, Any]],
    session: str,
) -> Dict:
    """Generate execution ledger for Asset Manager.

    Summarizes P&L, broker, fees, slippage for the session.

    Returns:
        {session, total_pnl, total_fees, total_slippage, trade_count, trades}
    """
    total_pnl = sum(t.get("pnl", 0) for t in trades)
    total_fees = sum(t.get("fees", 0) for t in trades)
    total_slippage = sum(t.get("slippage", 0) for t in trades)

    trade_summaries = []
    for t in trades:
        trade_summaries.append(
            {
                "trade_id": t.get("trade_id", "?"),
                "pnl": t.get("pnl", 0),
                "fees": t.get("fees", 0),
                "slippage": t.get("slippage", 0),
                "broker": t.get("broker", "unknown"),
            }
        )

    return {
        "session": session,
        "total_pnl": total_pnl,
        "total_fees": total_fees,
        "total_slippage": round(total_slippage, 1),
        "trade_count": len(trades),
        "trades": trade_summaries,
    }
