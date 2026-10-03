import logging
import threading
from typing import Optional, List, Dict

from desk.models.desk_phase import DeskPhase
from desk.models.market_regime import MarketRegime
from desk.models.proposed_setup import ProposedSetup
from desk.models.authorized_order import AuthorizedOrder
from desk.models.handoff_report import HandoffReport
from desk.models.shift_proposal import ShiftProposal

logger = logging.getLogger("TradingDesk")


class DeskState:
    """Thread-safe shared state for the entire trading desk."""

    def __init__(self):
        self.phase: DeskPhase = DeskPhase.PREPARATION
        self.halt: bool = False
        self.halt_reason: str = ""

        # Forward flow packets
        self.regime: Optional[MarketRegime] = None
        self.setup: Optional[ProposedSetup] = None
        self.order: Optional[AuthorizedOrder] = None
        self.handoff: Optional[HandoffReport] = None

        # Maintenance state
        self.positions_open: bool = False
        self.session_pnl: float = 0.0
        self.mtd_pnl: float = 0.0
        self.mtm_history: List[float] = []

        # Leg Shifter state
        self.shift_proposals: List[ShiftProposal] = []
        self.shift_count: int = 0

        # Order lifecycle tracking (for event handlers)
        self.active_sl_orders: Dict[str, str] = {}  # {leg_name: order_id}
        self.active_tp_orders: Dict[str, str] = {}  # {leg_name: order_id}
        self.completed_orders: List[str] = []

        # TSL state
        self.highest_favorable: float = 999999.0  # For SELL: lowest LTP seen
        self.tsl_active: bool = False
        self.tsl_level: float = 0.0

        # Latest market prices (from broker feed)
        self.latest_ltps: Dict[str, float] = {}  # {token: ltp} — updated on each tick

        # Thread safety
        self._lock = threading.Lock()

    def transition(self, new_phase: DeskPhase):
        with self._lock:
            old = self.phase
            self.phase = new_phase
            logger.info(f"DESK PHASE: {old.value} → {new_phase.value}")

    def set_halt(self, reason: str):
        with self._lock:
            self.halt = True
            self.halt_reason = reason
            logger.warning(f"DESK HALT: {reason}")

    def update_mtm(self, pnl: float):
        with self._lock:
            self.session_pnl = pnl
            self.mtm_history.append(pnl)

    def record_order_complete(self, order_id: str, order_type: str):
        with self._lock:
            self.completed_orders.append(order_id)
            logger.info(f"ORDER COMPLETE: {order_type} {order_id}")


# Singleton desk state
desk = DeskState()
