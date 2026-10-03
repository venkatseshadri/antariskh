from typing import Dict, List
from dataclasses import dataclass, field


@dataclass
class HandoffReport:
    """Executioner → Risk Agent: Filled orders + entry details."""

    symbol: str = "NIFTY"
    order_ids: Dict[str, str] = field(default_factory=dict)  # {leg_name: norenordno}
    fills: List[Dict] = field(default_factory=list)
    entry_prices: Dict[str, float] = field(default_factory=dict)  # {tsym: avg_entry}
    tsyms: Dict[str, str] = field(default_factory=dict)  # {leg_name: trading_symbol}
    total_legs: int = 0
    wings_count: int = 0
    center_count: int = 0
    timestamp: str = ""
