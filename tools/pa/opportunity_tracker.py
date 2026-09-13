from typing import Dict, List


def track_missed_opportunities(
    trades_taken: List[Dict],
    potential_setups: List[Dict],
) -> Dict:
    """Identify HIGH-CONFIDENCE setups that were NOT traded.

    Opportunity cost analysis: "I could have made ₹X but didn't"

    Args:
        trades_taken: Actual trades executed {trade_id, entry_time, pnl}
        potential_setups: All high-confidence setups identified {entry_time, direction, confidence, estimated_pnl}

    Returns:
        {
          total_setups: N,
          trades_taken: M,
          missed_opportunities: K,
          missed_pnl_estimate: ₹X,
          opportunity_cost: ₹X,
          missed_details: [{time, direction, confidence, reason}]
        }
    """
    if not potential_setups:
        return {
            "success": True,
            "total_setups": 0,
            "trades_taken": len(trades_taken),
            "missed_opportunities": 0,
            "missed_pnl_estimate": 0,
            "opportunity_cost": 0,
            "message": "No potential setups identified",
        }

    try:
        # Get entry times of actual trades
        taken_times = {t.get("entry_time") for t in trades_taken if t.get("entry_time")}

        missed = []
        total_potential_pnl = 0

        for setup in potential_setups:
            entry_time = setup.get("entry_time")
            confidence = setup.get("confidence", 0)
            estimated_pnl = setup.get("estimated_pnl", 500)  # Default estimate

            # High-confidence setups only
            if confidence >= 70 and entry_time not in taken_times:
                missed.append(
                    {
                        "entry_time": entry_time,
                        "direction": setup.get("direction", "?"),
                        "confidence": confidence,
                        "estimated_pnl": estimated_pnl,
                        "reason": f"High confidence ({confidence}%) but no trade taken",
                    }
                )
                total_potential_pnl += estimated_pnl

        # Summary
        actual_pnl = sum(t.get("pnl", 0) for t in trades_taken)
        potential_total = actual_pnl + total_potential_pnl
        opportunity_cost = total_potential_pnl

        return {
            "success": True,
            "total_setups": len(potential_setups),
            "trades_taken": len(trades_taken),
            "missed_opportunities": len(missed),
            "actual_pnl": round(actual_pnl, 0),
            "missed_pnl_estimate": round(total_potential_pnl, 0),
            "potential_total_pnl": round(potential_total, 0),
            "opportunity_cost": round(opportunity_cost, 0),
            "efficiency_pct": round(
                (actual_pnl / potential_total * 100) if potential_total != 0 else 0, 1
            ),
            "missed_details": sorted(missed, key=lambda x: x["estimated_pnl"], reverse=True)[
                :5
            ],  # Top 5 missed
            "summary": f"Actual P&L: ₹{actual_pnl:+,.0f}. "
            f"Could have made: ₹{potential_total:+,.0f}. "
            f"Missed opportunity: ₹{opportunity_cost:+,.0f} "
            f"({len(missed)} high-confidence setups not taken). "
            f"Efficiency: {round(actual_pnl / potential_total * 100) if potential_total != 0 else 0:.0f}%",
        }

    except Exception as e:
        return {"success": False, "message": f"Failed to track: {str(e)}"}
