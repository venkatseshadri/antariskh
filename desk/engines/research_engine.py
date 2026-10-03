import logging
from datetime import datetime as _dt

from desk.state.desk_state import desk
from desk.models.market_regime import MarketRegime
from desk.models.proposed_setup import ProposedSetup

logger = logging.getLogger("TradingDesk")


def engine_research_setup(regime: MarketRegime = None) -> ProposedSetup:
    """Build strategy from a MarketRegime. Returns ProposedSetup."""
    if desk.halt:
        raise RuntimeError(f"Desk halted: {desk.halt_reason}")

    if regime is None:
        regime = desk.regime
    if regime is None:
        raise ValueError("No market regime provided")

    spot = regime.nifty_spot
    atm_strike = round(spot / 50) * 50
    wing = 300 if regime.vix < 20 else 350
    lots = 1

    legs = [
        {
            "action": "BUY",
            "strike": atm_strike - wing,
            "option_type": "PE",
            "role": "LONG_PUT_WING",
        },
        {"action": "SELL", "strike": atm_strike, "option_type": "PE", "role": "SHORT_PUT_BODY"},
        {"action": "SELL", "strike": atm_strike, "option_type": "CE", "role": "SHORT_CALL_BODY"},
        {
            "action": "BUY",
            "strike": atm_strike + wing,
            "option_type": "CE",
            "role": "LONG_CALL_WING",
        },
    ]

    setup = ProposedSetup(
        strategy_type="IRON_BUTTERFLY",
        instrument="NIFTY",
        spot=spot,
        atm_strike=atm_strike,
        wing_width=wing,
        lots=lots,
        exp_profit=1000.0,
        max_loss=3500.0,
        req_margin=150000.0,
        legs=legs,
        sl_level=3500.0,
        tp_level=1000.0,
        timestamp=_dt.now().isoformat(),
    )
    desk.setup = setup
    logger.info(f"RESEARCHER → Setup: ATM={atm_strike} | Wings={wing} | Exp Profit=₹1000")
    return setup
