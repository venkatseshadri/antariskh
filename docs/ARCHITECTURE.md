<!-- refreshed: 2026-10-03 -->
# Architecture

**Analysis Date:** 2026-10-03

## System Overview

```text
┌─────────────────────────────────────────────────────────────┐
│                 L3: Ralph Loop (Meta/Oversight)              │
│                 `ralph/ralph_loop.py`                        │
├─────────────────────────────────────────────────────────────┤
│                 L2: Chairman Orchestrator                    │
│                 `tools/orchestrator.py`                      │
├──────────────────┬──────────────────┬───────────────────────┤
│    PM Crew       │    TA Crew       │    Trading Desk       │
│ `crews/pm_crew.py`│ `crews/ta_crew.py`│ `trading_desk.py`     │
└────────┬─────────┴────────┬─────────┴──────────┬────────────┘
         │                  │                     │
         ▼                  ▼                     ▼
┌─────────────────────────────────────────────────────────────┐
│                L0: Entry Gate (Deterministic)                │
│                `agents/entry/`                              │
├─────────────────────────────────────────────────────────────┤
│                L-1: Data Capture & State                     │
│                `data_capture_v4_queue_aggregator.py`         │
└─────────────────────────────────────────────────────────────┘
         │
         ▼
┌─────────────────────────────────────────────────────────────┐
│  DuckDB (Static) & Redis (Volatile) & Local Files            │
│  `data/`                                                     │
└─────────────────────────────────────────────────────────────┘
```

## Component Responsibilities

| Component | Responsibility | File |
|-----------|----------------|------|
| Chairman Orchestrator | Query routing, crew learning injection | `tools/orchestrator.py` |
| Trading Desk | E2E execution state machine (Scout->PM->Exec) | `trading_desk.py` |
| Ralph Loop | PRD-driven crew verification and escalations | `ralph/ralph_loop.py` |
| Data Capture | Stores fast-moving ticks + Greeks into DuckDB/Redis | `data_capture_v4_queue_aggregator.py` |
| Token Refresher | Authenticates daily with broker systems | `token_refresh_dual.py` |

## Pattern Overview

**Overall:** Hierarchical Multi-Agent Event-Driven Architecture

**Key Characteristics:**
- Strict multi-crew boundaries (LLM logic bounded by defined roles and specific tools)
- Heavy deterministic gates (LLMs analyze, determininstic L0 limits risk and executes)
- Meta-oversight loop (Ralph) continuously grading system output vs goals

## Layers

**L3: Oversight (Ralph Loop):**
- Purpose: Goal-oriented test-verification on crew output via `.yaml` PRDs
- Location: `ralph/`
- Contains: Evaluation scripts, feedback rules, scheduler daemons
- Depends on: Crew execution traces
- Used by: CEO/Governance tasks, `cron` daemons

**L2: Orchestrator:**
- Purpose: Connects specialized CrewAI clusters (PM, TA, OM, etc.)
- Location: `tools/orchestrator.py`
- Contains: NLP routing logic, learning extraction (`inject_learnings`)
- Depends on: Crew modules
- Used by: External bash triggers, cron

**L1: Crews:**
- Purpose: Tactical analysis, reasoning, and reporting
- Location: `crews/` & `tools/`
- Contains: Agent initialization logic, Pydantic tool schemas
- Depends on: L0 logic, Data stores (DuckDB)
- Used by: Orchestrator

**L0: Deterministic Entry:**
- Purpose: Millisecond reaction gating (Trend, Traffic Light) without LLMs
- Location: `agents/entry/`
- Contains: Fast Python mathematical constraints and event triggers
- Depends on: Redis caching, Broker Websockets
- Used by: Pipeline hooks

## Data Flow

### Primary Request Path (Morning Flow)

1. OM Pre-check cron spins up Operations MGR (`tools/om_tools.py`)
2. L-1 ticks captured to DuckDB (`data_capture_v4_queue_aggregator.py`)
3. TA Scout scans duckdb market regime (`tools/ta/market_regime.py`)
4. PM designs specific structure based on TA output (`tools/pm_tools.py`)
5. TradingDesk `Executioner` fires broker orders (`trading_desk.py`)

## Key Abstractions

**Learning Pipeline:**
- Purpose: Share insights across isolated CrewAI boundaries safely
- Examples: `orchestrator.py` (ingest_learnings)
- Pattern: Regex scraping + inject into LLM prompts downstream

**DeskState Singleton:**
- Purpose: Represent exact positions and pipeline phase across threads/agents
- Examples: `desk/` state handling
- Pattern: Mutable shared object with Thread locks

## Entry Points

**Orchestrator Terminal:**
- Location: `deploy/dispatch_crew.sh`
- Triggers: Cron / Manual Bash wrapper
- Responsibilities: Loads environment, identifies crew, calls python hook

**Ralph Loop Daemon:**
- Location: `ralph/ralph_scheduler_daemon.py`
- Triggers: Systemd
- Responsibilities: Oversees and tests PRD validations

## Architectural Constraints

- **Threading:** Asyncio/gevent wrappers for DB access / websockets; explicit threading boundaries inside `TradingDesk` via locks.
- **Global state:** `DeskState` is a singleton acting as a bulletin board for agent phases (`trading_desk.py`).
- **Circular imports:** Addressed by string-loading crews and a dynamic `AgentRegistry` (`agent_registry.py`).
- **Trade Gating:** `TRADE_MODE` check mandates `LIVE` string match + valid `LIVE_KEY` to emit side effects.

## Anti-Patterns

### Raw Order Dispatch
**What happens:** Firing orders bypassing `Risk Sentry` agent limits.
**Why it's wrong:** Limits cannot track drawdown or scale thresholds.
**Do this instead:** Push `AuthorizedOrder` packets into the `DeskState` and let the Risk / Executioner agents process it.

## Error Handling

**Strategy:** Fail Closed + Daemon Auto-Restart

**Patterns:**
- Pydantic strictly validates parameters between Crew instances
- Unhandled broker disconnects trap to L0 failure modes, triggering Telegram hooks (`tools/notifications.py`) and reverting to `HALT=True` in DeskState.

## Cross-Cutting Concerns

**Logging:** Agent traces via AgentOps + extensive JSON audit logs in `logs/`
**Validation:** Pydantic validation across all L1 boundaries + DuckDB constraints
**Authentication:** Nightly cron logic refreshes Shoonya tokens outside of primary execution logic

---

*Architecture analysis: 2026-10-03*
