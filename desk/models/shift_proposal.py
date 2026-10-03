from typing import Dict
from dataclasses import dataclass, field


@dataclass
class ShiftProposal:
    """Leg Shifter → Researcher: Strike shift for theta optimization."""

    reason: str = ""  # THETA_EXHAUSTED, GAMMA_SQUEEZE
    old_leg: Dict = field(default_factory=dict)
    new_strike: int = 0
    theta_current: float = 0.0
    theta_target: float = 0.0
    premium_erosion_pct: float = 0.0
    timestamp: str = ""
