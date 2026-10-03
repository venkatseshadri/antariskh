from typing import Dict
from dataclasses import dataclass, field


@dataclass
class AuthorizedOrder:
    """PM → Executioner: Capital-checked, lot-authorized trade."""

    status: str = "AUTHORIZED"
    symbol: str = "NIFTY"
    strategy: str = "IRON_BUTTERFLY"
    authorized_lots: int = 1
    max_margin: float = 0.0
    spec: Dict = field(default_factory=dict)
    sl_level: float = 0.0
    tp_level: float = 0.0
    tsl_config: Dict = field(default_factory=dict)
    timestamp: str = ""
