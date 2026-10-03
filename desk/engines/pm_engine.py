import logging
from datetime import datetime as _dt

from desk.state.desk_state import desk
from desk.models.proposed_setup import ProposedSetup
from desk.models.authorized_order import AuthorizedOrder
from desk.models.desk_phase import DeskPhase

logger = logging.getLogger("TradingDesk")


def engine_pm_validate(
    setup: ProposedSetup = None, mock_balance: float = 200000.0
) -> AuthorizedOrder:
    """Validate setup against capital. Returns AuthorizedOrder."""
    if desk.halt:
        raise RuntimeError(f"Desk halted: {desk.halt_reason}")

    if setup is None:
        setup = desk.setup
    if setup is None:
        raise ValueError("No setup provided")

    # Capital check: reject if margin > 85% of balance
    if mock_balance > 0 and setup.req_margin > mock_balance * 0.85:
        order = AuthorizedOrder(
            status="REJECTED",
            symbol=setup.instrument,
            strategy=setup.strategy_type,
            authorized_lots=0,
            max_margin=setup.req_margin,
            spec={"rejection_reason": f"Margin ₹{setup.req_margin} > 85% of ₹{mock_balance}"},
            timestamp=_dt.now().isoformat(),
        )
        desk.order = order
        logger.warning(f"PM REJECTED: margin ₹{setup.req_margin} > 85% of ₹{mock_balance}")
        return order

    authorized_lots = 1
    max_margin = setup.req_margin
    if setup.req_margin < 100000.0 and mock_balance > 200000:
        authorized_lots = 2

    order = AuthorizedOrder(
        status="AUTHORIZED",
        symbol=setup.instrument,
        strategy=setup.strategy_type,
        authorized_lots=authorized_lots,
        max_margin=max_margin,
        spec={
            "legs": setup.legs,
            "atm_strike": setup.atm_strike,
            "wing_width": setup.wing_width,
            "lots": authorized_lots,
            "instrument": setup.instrument,
        },
        sl_level=setup.sl_level,
        tp_level=setup.tp_level,
        tsl_config={"tsl_activation_pct": 50.0, "tsl_lock_ratio": 0.5},
        timestamp=_dt.now().isoformat(),
    )
    desk.order = order
    desk.transition(DeskPhase.VALIDATION)
    logger.info(f"PM AUTHORIZED: {authorized_lots} lots | Margin ₹{max_margin}")
    return order
