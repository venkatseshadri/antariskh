import os
import logging
from datetime import datetime as _dt

from desk.state.desk_state import desk
from desk.models.authorized_order import AuthorizedOrder
from desk.models.handoff_report import HandoffReport
from desk.models.desk_phase import DeskPhase

logger = logging.getLogger("TradingDesk")


def engine_execute_basket(order: AuthorizedOrder = None) -> HandoffReport:
    """Execute the authorized order. Returns HandoffReport."""
    if desk.halt:
        raise RuntimeError(f"Desk halted: {desk.halt_reason}")

    if order is None:
        order = desk.order
    if order is None or order.status != "AUTHORIZED":
        raise ValueError("No authorized order to execute")

    MOCK_MODE = os.environ.get("ANTARIKSH_MOCK_MODE", "0") == "1"
    MOCK_ENTRY = float(os.environ.get("ANTARIKSH_MOCK_ENTRY", "100.0"))

    spec = order.spec
    legs = spec.get("legs", [])
    instrument = spec.get("instrument", "NIFTY")

    from tools.contract_tools import get_weekly_expiry, build_tsym

    fills = []
    order_ids = {}
    tsyms = {}
    entry_prices = {}

    for i, leg in enumerate(legs):
        action = leg["action"]
        strike = leg["strike"]
        opt = leg["option_type"]
        tsym = (
            build_tsym(instrument, strike, opt)
            if not MOCK_MODE
            else f"NIFTY{get_weekly_expiry()}{strike}{opt}"
        )
        sim_id = f"SIM-{tsym}-{i + 1:03d}"

        fills.append(
            {
                "leg": f"{opt}_{strike}_{action}",
                "tsym": tsym,
                "status": "filled",
                "order_id": sim_id,
                "fill_price": MOCK_ENTRY,
            }
        )
        key = f"leg_{i}"
        if action == "SELL":
            key = f"TP_LEG_{i}" if "CE" in opt else f"SL_LEG_{i}"
        order_ids[key] = sim_id
        tsyms[key] = tsym
        entry_prices[tsym] = MOCK_ENTRY

    handoff = HandoffReport(
        symbol=order.symbol,
        order_ids=order_ids,
        fills=fills,
        entry_prices=entry_prices,
        tsyms=tsyms,
        total_legs=len(fills),
        wings_count=sum(1 for l in legs if l.get("role", "").startswith("LONG")),
        center_count=sum(1 for l in legs if l.get("role", "").startswith("SHORT")),
        timestamp=_dt.now().isoformat(),
    )
    desk.handoff = handoff
    desk.active_sl_orders = {k: v for k, v in order_ids.items() if "SL" in k}
    desk.active_tp_orders = {k: v for k, v in order_ids.items() if "TP" in k}
    desk.positions_open = True
    desk.highest_favorable = MOCK_ENTRY
    desk.transition(DeskPhase.ACTION)

    logger.info(
        f"EXECUTIONER → Handoff: {len(fills)} legs filled | Orders: {list(order_ids.values())}"
    )
    return handoff
