#!/usr/bin/env python3
"""
Antariksh Trading Desk — Unified Multi-Agent Options Trading System.

This module acts as a facade preserving backward compatibility.
The actual implementation has been decomposed into `desk/`.
"""

import sys
import os
import json
import logging
import argparse
from pathlib import Path
from datetime import datetime as _dt, timedelta

PROJECT_ROOT = Path(__file__).parent
sys.path.insert(0, str(PROJECT_ROOT.parent / "python-trader"))
sys.path.insert(0, str(PROJECT_ROOT.parent / "python-trader" / "Shoonya_oAuthAPI-py"))
sys.path.insert(0, str(PROJECT_ROOT))

# Setup logging before importing to make sure logger is configured
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)-18s | %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)

# ======================================================================
# EXPOSE API (FACADE)
# ======================================================================

from desk.models.desk_phase import DeskPhase
from desk.models.market_regime import MarketRegime
from desk.models.proposed_setup import ProposedSetup
from desk.models.authorized_order import AuthorizedOrder
from desk.models.handoff_report import HandoffReport
from desk.models.shift_proposal import ShiftProposal

from desk.state.desk_state import DeskState, desk

from desk.engines.scout_engine import (
    engine_scout_regime,
    _read_live_market_data,
    _read_penguin_sqlite,
)
from desk.engines.research_engine import engine_research_setup
from desk.engines.pm_engine import engine_pm_validate
from desk.engines.execute_engine import engine_execute_basket

from desk.crew.tools import (
    scout_market_regime,
    research_setup,
    pm_approve,
    execute_orders,
    shifter_evaluate,
    researcher_backtest_shift,
    risk_direct_shift,
    order_agent_place_order,
    order_agent_modify_order,
    order_agent_cancel_order,
)

from desk.events.listen_triggers import ListenTriggers

from desk.crew.agents import (
    scout_agent,
    researcher_agent,
    pm_agent,
    executioner_agent,
    risk_agent,
    shifter_agent,
    order_agent,
)

from desk.crew.tasks import (
    scout_task,
    research_task,
    pm_task,
    execution_task,
    monitor_task,
    shifter_task,
    order_agent_task,
)

from desk.crew.builder import build_trading_desk_crew
from desk.crew.builder import _get_llm

from desk.runners.phase_runners import (
    initialize_desk,
    run_preparation_phase,
    run_action_phase,
    _init_mock_maintenance_state,
    run_maintenance_cycle,
    show_data_flows,
    run_full_session,
)

# Constants imported for tests or scripts
MOCK_MODE = os.environ.get("ANTARIKSH_MOCK_MODE", "0") == "1"
MOCK_VIX = float(os.environ.get("ANTARIKSH_MOCK_VIX", "18.5"))
MOCK_NIFTY = float(os.environ.get("ANTARIKSH_MOCK_NIFTY", "24500.0"))
MOCK_TIME = os.environ.get("ANTARIKSH_MOCK_TIME", "10:30")
MOCK_ENTRY = float(os.environ.get("ANTARIKSH_MOCK_ENTRY", "100.0"))
MOCK_PNL = float(os.environ.get("ANTARIKSH_MOCK_PNL", "850.0"))

logger = logging.getLogger("TradingDesk")


def test_listen_triggers() -> dict:
    """Test the listen triggers with simulated events."""
    logger.info("Testing Listen Triggers...")

    desk.positions_open = True
    desk.active_sl_orders = {"sl_1": "ORD-SL-001"}
    desk.active_tp_orders = {"tp_1": "ORD-TP-001"}
    desk.handoff = HandoffReport(
        order_ids={"sl_1": "ORD-SL-001", "tp_1": "ORD-TP-001"},
        entry_prices={"NIFTY_24400_PE": 100.0},
        tsyms={"leg": "NIFTY14MAY202624400PE"},
    )
    desk.highest_favorable = 80.0
    desk.tsl_level = 75.0
    desk.tsl_active = True
    desk.setup = ProposedSetup(atm_strike=24400, wing_width=300)

    results = {}

    triggers = ListenTriggers(desk_ref=desk)

    results["tp_complete_trigger"] = triggers.on_order_update(
        {
            "order_id": "ORD-TP-001",
            "status": "COMPLETE",
            "order_type": "TP",
        }
    )

    results["tsl_breach_trigger"] = ListenTriggers.on_feed_update(
        {
            "token": "NSE|35003",
            "lp": "90.0",
            "ltq": "50",
        }
    )

    results["executioner_respond"] = ListenTriggers.on_risk_command(
        {
            "command": "MODIFY",
            "order_id": "ORD-SL-001",
            "new_trigger": 95.0,
        }
    )

    desk.positions_open = True
    desk.handoff.entry_prices = {"NIFTY_24400_PE": 100.0}
    shift_event = shifter_evaluate.func()
    results["shifter_eval"] = json.loads(shift_event)

    return results


def _initialize_registries():
    """Initialize agent and tools registries."""
    try:
        from agent_registry import register_trading_desk_agents
        from tools_registry import register_trading_desk_tools

        register_trading_desk_agents()
        register_trading_desk_tools()
        logger.info("[REGISTRY] Agent and Tools registries initialized")
    except Exception as e:
        logger.warning(f"[REGISTRY] Could not initialize registries: {e}")


_initialize_registries()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Antariksh Trading Desk — Multi-Agent Options Trading System",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=show_data_flows(),
    )
    parser.add_argument("--mock", action="store_true", help="Enable mock mode")
    parser.add_argument("--vix", type=float, default=18.5, help="Mock VIX")
    parser.add_argument("--nifty", type=float, default=24500.0, help="Mock NIFTY spot")
    parser.add_argument("--time", type=str, default="10:30", help="Mock time (HH:MM)")
    parser.add_argument("--full-session", action="store_true", help="Run full session")
    parser.add_argument("--preparation-only", action="store_true", help="Preparation phase only")
    parser.add_argument(
        "--maintenance-cycle", action="store_true", help="Run one maintenance cycle"
    )
    parser.add_argument("--test-triggers", action="store_true", help="Test listen triggers")
    parser.add_argument("--show-flows", action="store_true", help="Show data flow diagram")
    parser.add_argument("--trace", action="store_true", help="Enable trace logging")

    args = parser.parse_args()

    if args.trace:
        logging.getLogger().setLevel(logging.DEBUG)

    if args.show_flows:
        print(show_data_flows())
    elif args.test_triggers:
        results = test_listen_triggers()
        print(json.dumps(results, indent=2))
    elif args.maintenance_cycle:
        if args.mock:
            os.environ["ANTARIKSH_MOCK_MODE"] = "1"
        result = run_maintenance_cycle()
        print(json.dumps(result, indent=2))
    elif args.preparation_only:
        result = run_preparation_phase(
            mock_mode=args.mock,
            mock_vix=args.vix,
            mock_nifty=args.nifty,
            mock_time=args.time,
        )
        print(json.dumps(result, indent=2))
    elif args.full_session or args.mock:
        result = run_full_session(
            mock_mode=args.mock or args.full_session,
            mock_vix=args.vix,
            mock_nifty=args.nifty,
            mock_time=args.time,
        )
        print(json.dumps(result, indent=2))
    else:
        print(show_data_flows())
        print("\nUse --mock --full-session to run a simulated session.")
