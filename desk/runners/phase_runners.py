import os
import json
import logging
from typing import Dict
from datetime import datetime as _dt

from desk.state.desk_state import desk
from desk.models.desk_phase import DeskPhase
from desk.crew.builder import build_trading_desk_crew
from desk.events.listen_triggers import ListenTriggers
from desk.crew.tools import shifter_evaluate
from desk.engines.scout_engine import engine_scout_regime
from desk.engines.research_engine import engine_research_setup
from desk.engines.pm_engine import engine_pm_validate
from desk.engines.execute_engine import engine_execute_basket

logger = logging.getLogger("TradingDesk")


def initialize_desk(
    mock_mode: bool = False,
    mock_vix: float = 18.5,
    mock_nifty: float = 24500.0,
    mock_time: str = "10:30",
):
    """Initialize the trading desk before a session."""
    if mock_mode:
        os.environ["ANTARIKSH_MOCK_MODE"] = "1"
        os.environ["ANTARIKSH_MOCK_VIX"] = str(mock_vix)
        os.environ["ANTARIKSH_MOCK_NIFTY"] = str(mock_nifty)
        os.environ["ANTARIKSH_MOCK_TIME"] = mock_time

    # Setting globally as requested by original scripts
    global MOCK_MODE, MOCK_VIX, MOCK_NIFTY, MOCK_TIME
    MOCK_MODE = mock_mode
    MOCK_VIX = mock_vix
    MOCK_NIFTY = mock_nifty
    MOCK_TIME = mock_time

    logger.info(f"Desk initialized: Mock={mock_mode}, VIX={mock_vix}, NIFTY={mock_nifty}")
    return desk


def run_preparation_phase(
    mock_mode: bool = False,
    mock_vix: float = 18.5,
    mock_nifty: float = 24500.0,
    mock_time: str = "10:30",
) -> Dict:
    """Run the Preparation Phase: Scout → Researcher → PM validation."""
    initialize_desk(mock_mode, mock_vix, mock_nifty, mock_time)
    desk.transition(DeskPhase.PREPARATION)

    logger.info("=" * 70)
    logger.info("TRADING DESK — PREPARATION PHASE")
    logger.info("=" * 70)

    crew = build_trading_desk_crew()
    crew.kickoff(inputs={"phase": "preparation", "mock_mode": mock_mode})

    logger.info("=" * 70)
    logger.info("PREPARATION PHASE COMPLETE")
    logger.info("=" * 70)

    return {
        "phase": "preparation",
        "regime": desk.regime.regime if desk.regime else "UNKNOWN",
        "setup_atm": desk.setup.atm_strike if desk.setup else None,
        "order_authorized": desk.order.status == "AUTHORIZED" if desk.order else False,
    }


def run_action_phase() -> Dict:
    """Run the Action Phase: Executioner places orders, hands off to Risk."""
    if not desk.order or desk.order.status != "AUTHORIZED":
        return {"phase": "action", "status": "SKIPPED", "reason": "no_authorized_order"}

    desk.transition(DeskPhase.ACTION)

    logger.info("=" * 70)
    logger.info("TRADING DESK — ACTION PHASE")
    logger.info("=" * 70)

    result = {
        "phase": "action",
        "handoff_sent": desk.handoff is not None,
        "legs_filled": len(desk.handoff.fills) if desk.handoff else 0,
        "positions_open": desk.positions_open,
    }

    logger.info("=" * 70)
    logger.info("ACTION PHASE COMPLETE")
    logger.info("=" * 70)

    return result


def _init_mock_maintenance_state():
    """Initialize desk state for mock maintenance testing using engine functions."""
    regime = engine_scout_regime(mock_vix=18.5, mock_nifty=24500.0)
    setup = engine_research_setup(regime)
    order = engine_pm_validate(setup, mock_balance=200000.0)
    engine_execute_basket(order)
    desk.tsl_level = 75.0
    desk.tsl_active = True
    desk.highest_favorable = 80.0
    logger.info("MOCK: Maintenance state initialized via engine pipeline")


def run_maintenance_cycle() -> Dict:
    """Run ONE maintenance cycle: feed update + order update + shifter eval."""
    if not desk.positions_open:
        if os.environ.get("ANTARIKSH_MOCK_MODE", "0") == "1":
            _init_mock_maintenance_state()
        else:
            return {"phase": "maintenance", "status": "NO_POSITIONS"}

    desk.transition(DeskPhase.MAINTENANCE)

    MOCK_ENTRY = float(os.environ.get("ANTARIKSH_MOCK_ENTRY", "100.0"))

    tick_data = {
        "token": "NSE|35003",
        "lp": str(MOCK_ENTRY * 0.60),
        "ltq": "50",
        "ltt": _dt.now().isoformat(),
    }
    feed_result = ListenTriggers.on_feed_update(tick_data)

    order_data = {
        "order_id": list(desk.active_tp_orders.values())[0] if desk.active_tp_orders else "SIM-001",
        "status": "COMPLETE" if os.environ.get("ANTARIKSH_MOCK_MODE", "0") == "1" else "OPEN",
        "order_type": "TP",
    }
    triggers = ListenTriggers()
    order_result = triggers.on_order_update(order_data)

    shifter_result = shifter_evaluate.func()

    return {
        "phase": "maintenance",
        "feed_trigger": feed_result,
        "order_trigger": order_result,
        "shifter_eval": json.loads(shifter_result),
    }


def show_data_flows() -> str:
    """Display the complete data flow architecture."""
    flows = f"""
╔══════════════════════════════════════════════════════════════════════════════╗
║                    ANTARIKSH TRADING DESK — DATA FLOWS                       ║
╠══════════════════════════════════════════════════════════════════════════════╣
║                                                                              ║
║  CONVEYOR BELT (Forward Enrichment):                                         ║
║                                                                              ║
║   Scout ──MarketRegime──▶ Researcher ──ProposedSetup──▶ PM                  ║
║     │                          │                               │             ║
║     │   VIX, ADX,              │   Strikes, Wings,            │   Lots,     ║
║     │   SuperTrend             │   Exp P&L, Gamma/Vega        │   Margin    ║
║     │                          │                               │             ║
║     │                          ▼                               ▼             ║
║     │                   ┌──────────────┐              Executioner            ║
║     │                   │  Backtest    │                  │                  ║
║     │                   │  Tool        │◄─────────────────┘                  ║
║     │                   └──────────────┘                 AuthorizedOrder     ║
║     │                                                                        ║
║     │              Executioner ──HandoffReport──▶ Risk Agent (Sentry)        ║
║     │              (fills, order IDs, entry prices)        │                 ║
║     │                                                      │                 ║
║  LISTEN TRIGGERS (Event-Driven):                            │                 ║
║     │                                                      ▼                 ║
║     │   event_handler_order_update:                                         ║
║     │     TP COMPLETE → CANCEL all SL orders                                 ║
║     │     SL COMPLETE → CANCEL all TP orders                                 ║
║     │                                                                        ║
║     │   event_handler_feed_update:                                           ║
║     │     LTP crosses TSL → MODIFY SL trigger                                ║
║     │     LTP crosses Hard SL → EXIT all positions                           ║
║     │                                                                        ║
║  CIRCULAR LOOP (Leg Shifter):                                                ║
║     │                                                                        ║
║     │   Shifter ──ShiftProposal──▶ Researcher ──Backtest──▶ Risk Agent      ║
║     │     (theta exhausted)         (validated?)            (direct shift)   ║
║     │                                                              │         ║
║     │   Risk Agent ──COMMAND──▶ Executioner: {"              "}│         ║
║     │     EXIT old leg, EXECUTE new leg                        │         ║
║     │                                                          │         ║
║     │   Executioner ──CONFIRM──▶ Risk Agent (loop closed)      │         ║
║     │                                                                        ║
║  DESK PHASES (State Machine):                                                ║
║                                                                              ║
║   PREPARATION → VALIDATION → ACTION → MAINTENANCE → CLOSED                  ║
║                                                                              ║
╚══════════════════════════════════════════════════════════════════════════════╝
"""
    return flows


def run_full_session(
    mock_mode: bool = False,
    mock_vix: float = 18.5,
    mock_nifty: float = 24500.0,
    mock_time: str = "10:30",
) -> Dict:
    """Run the COMPLETE trading desk session: all phases in sequence."""
    initialize_desk(mock_mode, mock_vix, mock_nifty, mock_time)

    mock_vix_env = float(os.environ.get("ANTARIKSH_MOCK_VIX", str(mock_vix)))
    mock_nifty_env = float(os.environ.get("ANTARIKSH_MOCK_NIFTY", str(mock_nifty)))

    logger.info("=" * 70)
    logger.info("ANTARIKSH TRADING DESK — FULL SESSION")
    logger.info("=" * 70)

    crew = build_trading_desk_crew()
    crew.kickoff(inputs={"phase": "full_session", "mock_mode": mock_mode})

    logger.info("=" * 70)
    logger.info("TRADING DESK — FULL SESSION COMPLETE")
    logger.info("=" * 70)

    return {
        "preparation": {
            "regime": desk.regime.regime if desk.regime else "UNKNOWN",
            "vix": mock_vix_env,
            "nifty": mock_nifty_env,
            "atm_strike": desk.setup.atm_strike if desk.setup else None,
        },
        "validation": {
            "order_authorized": desk.order.status == "AUTHORIZED" if desk.order else False,
            "lots": desk.order.authorized_lots if desk.order else 0,
        },
        "action": {
            "legs_filled": len(desk.handoff.fills) if desk.handoff else 0,
            "order_ids": desk.handoff.order_ids if desk.handoff else {},
        },
        "maintenance": {
            "positions_open": desk.positions_open,
            "shift_proposals": len(desk.shift_proposals),
        },
        "flows_summary": show_data_flows(),
    }
