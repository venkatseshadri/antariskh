import json
import os
import logging
from typing import Optional, Dict
from datetime import datetime as _dt

from crewai.tools import tool

from desk.state.desk_state import desk
from desk.models.shift_proposal import ShiftProposal
from desk.engines.scout_engine import engine_scout_regime
from desk.engines.research_engine import engine_research_setup
from desk.engines.pm_engine import engine_pm_validate
from desk.engines.execute_engine import engine_execute_basket

logger = logging.getLogger("TradingDesk")


@tool
def scout_market_regime() -> str:
    """[CrewAI Tool] Scout market regime. Wraps engine_scout_regime()."""
    r = engine_scout_regime()
    return json.dumps(
        {
            "flow": "Scout → Researcher",
            "packet": "MarketRegime",
            "regime": r.regime,
            "vix": r.vix,
            "nifty_spot": r.nifty_spot,
        }
    )


@tool
def research_setup() -> str:
    """[CrewAI Tool] Build strategy setup. Wraps engine_research_setup()."""
    if desk.halt:
        return json.dumps({"flow": "Researcher → PM", "status": "HALTED"})
    s = engine_research_setup()
    return json.dumps(
        {
            "flow": "Researcher → PM",
            "packet": "ProposedSetup",
            "atm_strike": s.atm_strike,
            "wing_width": s.wing_width,
            "lots": s.lots,
            "legs": len(s.legs),
        }
    )


@tool
def pm_approve() -> str:
    """[CrewAI Tool] Capital check. Wraps engine_pm_validate()."""
    if desk.halt:
        return json.dumps({"flow": "PM → Executioner", "status": "HALTED"})
    o = engine_pm_validate()
    return json.dumps(
        {
            "flow": "PM → Executioner",
            "packet": "AuthorizedOrder",
            "authorized_lots": o.authorized_lots,
            "max_margin": o.max_margin,
            "status": o.status,
        }
    )


@tool
def execute_orders() -> str:
    """[CrewAI Tool] Place orders. Wraps engine_execute_basket()."""
    if desk.halt:
        return json.dumps({"flow": "Executioner → Risk", "status": "HALTED"})
    h = engine_execute_basket()
    return json.dumps(
        {
            "flow": "Executioner → Risk Agent",
            "packet": "HandoffReport",
            "legs_filled": h.total_legs,
            "order_ids": h.order_ids,
        }
    )


@tool
def shifter_evaluate() -> str:
    """
    Leg Shifter: Listen to feed_update for trade tokens.
    Evaluate if Theta is exhausted (premium decayed too low to stay).
    Produce ShiftProposal if shift is warranted → flows back to Researcher.
    """
    if not desk.positions_open:
        return json.dumps({"phase": "maintenance", "loop": "shifter", "action": "NO_POSITIONS"})

    handoff = desk.handoff
    if not handoff:
        return json.dumps({"error": "No handoff data for shifter"})

    avg_entry = sum(handoff.entry_prices.values()) / max(len(handoff.entry_prices), 1)

    ltps = [
        desk.latest_ltps.get(token, avg_entry * 0.40)
        for token in handoff.order_ids.values()
        if token
    ]
    current_ltp = sum(ltps) / max(len(ltps), 1) if ltps else avg_entry * 0.40
    premium_erosion = ((avg_entry - current_ltp) / avg_entry) * 100 if avg_entry > 0 else 0
    theta_exhausted = premium_erosion > 70.0

    if theta_exhausted and desk.shift_count < 2:
        desk.shift_count += 1
        current_spot = desk.regime.nifty_spot if desk.regime else 0
        entry_atm = desk.setup.atm_strike if desk.setup else 0
        shift_delta = 50

        if current_spot > entry_atm:
            option_type = "PE"
            new_strike = entry_atm + shift_delta
        elif current_spot < entry_atm:
            option_type = "CE"
            new_strike = entry_atm - shift_delta
        else:
            option_type = "PE"
            new_strike = entry_atm + shift_delta

        shift = ShiftProposal(
            reason="THETA_EXHAUSTED",
            old_leg={"strike": entry_atm, "option_type": option_type},
            new_strike=new_strike,
            theta_current=-2.5,
            theta_target=-8.0,
            premium_erosion_pct=round(premium_erosion, 1),
            timestamp=_dt.now().isoformat(),
        )
        desk.shift_proposals.append(shift)
        logger.info(
            f"SHIFTER: Theta exhausted ({premium_erosion:.0f}%) → Proposal: shift to {shift.new_strike}"
        )
        return json.dumps(
            {
                "phase": "maintenance",
                "loop": "Leg Shifter → Researcher",
                "packet": "ShiftProposal",
                "trigger": "THETA_EXHAUSTED",
                "premium_erosion_pct": round(premium_erosion, 1),
                "new_strike": shift.new_strike,
                "action": "PROPOSE_SHIFT",
            }
        )

    return json.dumps(
        {
            "phase": "maintenance",
            "loop": "shifter",
            "premium_erosion_pct": round(premium_erosion, 1),
            "theta_exhausted": theta_exhausted,
            "action": "HOLD" if not theta_exhausted else "BLOCKED",
        }
    )


@tool
def researcher_backtest_shift() -> str:
    """
    Researcher: Run backtest on the Leg Shifter's proposal.
    If confirmed, produce validated shift for Risk Agent to direct.
    """
    if not desk.shift_proposals:
        return json.dumps(
            {"phase": "maintenance", "loop": "backtest_shift", "action": "NO_PROPOSALS"}
        )

    latest = desk.shift_proposals[-1]
    MOCK_NIFTY = float(os.environ.get("ANTARIKSH_MOCK_NIFTY", "24500.0"))
    spot = desk.regime.nifty_spot if desk.regime else MOCK_NIFTY
    wing = desk.setup.wing_width if desk.setup else 300
    target_pnl = desk.setup.exp_profit if desk.setup else 800
    max_loss = desk.setup.max_loss if desk.setup else 3000
    lots = desk.setup.lots if desk.setup else 1

    new_plan = {
        "spot": spot,
        "atm_strike": latest.new_strike,
        "wing_width": wing,
        "target_profit": target_pnl,
        "max_loss": max_loss,
        "lots": lots,
    }
    from backtester import IronFlyBacktester

    bt = IronFlyBacktester.backtest_iron_fly(new_plan, exit_spot=spot)
    pnl = bt.get("pnl_inr", 0) if bt else 0

    if pnl > 0:
        logger.info(
            f"RESEARCHER: Shift backtest PASSED — P&L ₹{pnl} | New strike={latest.new_strike}"
        )
        return json.dumps(
            {
                "phase": "maintenance",
                "flow": "Researcher → Risk Agent",
                "packet": "ValidatedShift",
                "backtest_pnl": pnl,
                "decision": "APPROVE_SHIFT",
                "close_leg": latest.old_leg,
                "open_leg": {"strike": latest.new_strike, "wing_width": wing},
            }
        )

    logger.info(f"RESEARCHER: Shift backtest FAILED — P&L ₹{pnl}")
    return json.dumps(
        {
            "phase": "maintenance",
            "flow": "Researcher → Risk Agent",
            "backtest_pnl": pnl,
            "decision": "REJECT_SHIFT",
        }
    )


@tool
def risk_direct_shift(validated_shift: Dict) -> str:
    """
    Risk Agent: Direct the Executioner to close old leg and open new leg.
    """
    decision = validated_shift.get("decision", "REJECT_SHIFT")
    if decision != "APPROVE_SHIFT":
        return json.dumps({"phase": "maintenance", "action": "SHIFT_REJECTED"})

    close_leg = validated_shift.get("close_leg", {})
    open_leg = validated_shift.get("open_leg", {})
    logger.info(f"RISK: Directing shift — Close {close_leg} → Open {open_leg}")
    return json.dumps(
        {
            "phase": "maintenance",
            "flow": "Risk Agent → Executioner",
            "commands": [
                {"command": "EXIT", "leg": close_leg, "reason": "SHIFT_CLOSE_OLD"},
                {"command": "EXECUTE", "leg": open_leg, "reason": "SHIFT_OPEN_NEW"},
            ],
        }
    )


@tool
def order_agent_place_order(
    symbol: str,
    action_type: str,
    quantity: int,
    price: Optional[float] = None,
    order_type: str = "ENTRY",
    component: str = "unknown",
    trade_id: Optional[str] = None,
    reason: str = "",
) -> str:
    """Order Agent: Place an order (PAPER or LIVE mode)."""
    from brahmand.order_routing import place_order

    result = place_order(
        symbol=symbol,
        action_type=action_type,
        quantity=quantity,
        price=price,
        order_type=order_type,
        component=component,
        trade_id=trade_id,
        reason=reason,
    )
    logger.info(f"[ORDER_AGENT] PLACED: {action_type} {quantity}x {symbol} @ {price} ({component})")
    return json.dumps(result)


@tool
def order_agent_modify_order(
    order_id: str, new_trigger: Optional[float] = None, reason: str = ""
) -> str:
    """Order Agent: Modify an existing order (SL/TP update)."""
    from brahmand.order_routing import modify_order

    result = modify_order(order_id=order_id, new_trigger=new_trigger, reason=reason)
    logger.info(f"[ORDER_AGENT] MODIFIED: {order_id} → trigger={new_trigger} ({reason})")
    return json.dumps(result)


@tool
def order_agent_cancel_order(order_id: str, reason: str = "") -> str:
    """Order Agent: Cancel an existing order."""
    from brahmand.order_routing import cancel_order

    result = cancel_order(order_id=order_id, reason=reason)
    logger.info(f"[ORDER_AGENT] CANCELLED: {order_id} ({reason})")
    return json.dumps(result)
