from typing import List, Dict
from dataclasses import dataclass, field


@dataclass
class ProposedSetup:
    """Researcher → PM: Strategy proposal with full leg details."""

    strategy_type: str = "IRON_BUTTERFLY"
    instrument: str = "NIFTY"
    spot: float = 0.0
    atm_strike: int = 0
    wing_width: int = 300
    lots: int = 1
    exp_profit: float = 0.0  # Expected P&L (backtested)
    max_loss: float = 0.0  # Max loss estimate
    req_margin: float = 0.0  # Required margin
    legs: List[Dict] = field(default_factory=list)
    sl_level: float = 0.0
    tp_level: float = 0.0
    gamma_risk: str = "LOW"
    vega_risk: str = "LOW"
    timestamp: str = ""
