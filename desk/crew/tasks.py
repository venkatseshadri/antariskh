from crewai import Task
from desk.crew.agents import (
    scout_agent,
    researcher_agent,
    pm_agent,
    executioner_agent,
    risk_agent,
    shifter_agent,
    order_agent,
)

scout_task = Task(
    description=(
        "PREPARATION PHASE — Step 1: Scout the market regime.\n\n"
        "Call scout_market_regime tool to:\n"
        "1. Detect current market regime (TRENDING_BULL/BEAR/SIDEWAYS)\n"
        "2. Report VIX, NIFTY spot, ADX\n"
        "3. Flow the MarketRegime packet → Researcher\n\n"
        "This is the FIRST step. The Researcher cannot proceed without your regime."
    ),
    expected_output="MarketRegime packet with regime, VIX, NIFTY spot",
    agent=scout_agent,
)

research_task = Task(
    description=(
        "PREPARATION PHASE — Step 2: Design the strategy setup.\n\n"
        "1. Read the MarketRegime from the Scout\n"
        "2. Call research_setup tool to build IRON_BUTTERFLY with exact strikes\n"
        "3. Run backtest for P&L estimation\n"
        "4. Flow the ProposedSetup packet → PM\n\n"
        "Include: ATM strike, wing width, 4 legs, expected P&L, max loss, required margin."
    ),
    expected_output="ProposedSetup with 4-leg Iron Butterfly, P&L estimate",
    agent=researcher_agent,
)

pm_task = Task(
    description=(
        "VALIDATION PHASE — Step 3: Capital check and authorization.\n\n"
        "1. Read the ProposedSetup from the Researcher\n"
        "2. Call pm_approve tool to validate against capital limits\n"
        "3. Check: margin utilization, free cash floor, burn rate\n"
        "4. Authorize exact lot count\n"
        "5. Flow the AuthorizedOrder packet → Executioner\n\n"
        "If any check fails, HALT — do not authorize."
    ),
    expected_output="AuthorizedOrder with lots approved, margin validated",
    agent=pm_agent,
)

execution_task = Task(
    description=(
        "ACTION PHASE — Step 4: Execute the authorized order.\n\n"
        "1. Read the AuthorizedOrder from the PM\n"
        "2. Call execute_orders tool (wings-first: BUY hedges, then SELL straddle)\n"
        "3. Capture all order IDs, fill prices, and trading symbols\n"
        "4. Flow the HandoffReport packet → Risk Agent\n\n"
        "CRITICAL: Report every order ID. The Risk Agent needs them to monitor."
    ),
    expected_output="HandoffReport with all order IDs, fill prices, tsyms",
    agent=executioner_agent,
)

monitor_task = Task(
    description=(
        "MAINTENANCE PHASE — Continuous monitoring loop.\n\n"
        "Risk Agent responsibilities:\n"
        "1. Listen to event_handler_order_update:\n"
        "   - TP COMPLETE → CANCEL all SL orders\n"
        "   - SL COMPLETE → CANCEL all TP orders\n"
        "2. Listen to event_handler_feed_update:\n"
        "   - LTP crosses TSL → MODIFY SL order\n"
        "   - LTP crosses hard SL → EXIT all positions\n"
        "3. Call shifter_evaluate every cycle to check theta decay\n"
        "4. When Shifter proposes shift → Researcher backtests → Risk directs Executioner\n\n"
        "You COMMAND. The Executioner EXECUTES."
    ),
    expected_output="Live monitoring report: P&L, SL status, TSL state, theta condition",
    agent=risk_agent,
)

shifter_task = Task(
    description=(
        "MAINTENANCE PHASE — Leg Shifter loop.\n\n"
        "1. Call shifter_evaluate to check premium erosion\n"
        "2. If theta exhausted (premium decay > 70%): propose new optimal strike\n"
        "3. Flow ShiftProposal → Researcher for backtest\n"
        "4. If backtest validates → Risk Agent directs Executioner\n\n"
        "This creates a CIRCULAR loop that keeps the strategy fresh."
    ),
    expected_output="Theta condition + shift proposal if warranted",
    agent=shifter_agent,
)

order_agent_task = Task(
    description=(
        "ORDER ROUTING — Central order management (all phases).\n\n"
        "Responsibilities:\n"
        "1. Route orders from all components (Executioner, Leg Shifter, Risk Agent, Position Manager)\n"
        "2. In PAPER mode: Update data/order_ledger.json immediately\n"
        "3. In LIVE mode: Forward to Shoonya API, track broker order_id\n"
        "4. Maintain single source of truth for all fills and order status\n"
        "5. Support order lifecycle: PLACE → MODIFY → CANCEL\n"
        "6. Generate audit trail with component, reason, timestamp\n\n"
        "Do NOT make broker API calls in PAPER mode. Only update ledger."
    ),
    expected_output="Order confirmation with order_id, status, execution details",
    agent=order_agent,
)
