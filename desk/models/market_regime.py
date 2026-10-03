from dataclasses import dataclass


@dataclass
class MarketRegime:
    """Scout → Researcher: Market regime detection packet."""

    regime: str = "UNKNOWN"  # TRENDING_BULL, TRENDING_BEAR, SIDEWAYS
    vix: float = 0.0
    nifty_spot: float = 0.0
    adx: float = 0.0
    supertrend: str = "NEUTRAL"
    gap_pct: float = 0.0
    event_day: bool = False
    timestamp: str = ""
