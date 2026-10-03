# Codebase Structure

**Analysis Date:** 2026-10-03

## Directory Layout

```
/home/trading_ceo/projects/antariksh/
├── agents/             # Logic implementations for distinct execution modules (e.g. entry/)
├── brahmand/           # Persistence layer & system-wide state coordination classes
├── config/             # Rule matrices, agent prompts JSON, system static rules
├── crews/              # CrewAI hierarchical agent assemblies (pm_crew, ta_crew, ceo_crew)
├── cron/               # Direct shell scripts injected into system /etc/cron.d
├── data/               # SQLite, DuckDB stores, CSV backtest shards, JSON agent states
├── deploy/             # Systemd .service and .timer units, shell startup wrappers
├── desk/               # Core Trading Desk state models and pipeline runners
├── docs/               # System documentation, PRDs, specs, and historic logs
├── enrichers/          # Data pipeline plugins (multitf, indicators, parity checks)
├── exec_reports/       # Generated markdown reports mapping trades and financials
├── logs/               # Raw outputs (JSONlines, errors, agent traces, daily rotations)
├── promptfoo/          # Eval setup for automated prompt injection / fidelity testing
├── ralph/              # Meta-verification scripts and PRD validation loops
├── sim/                # Backtesting framework, candlestick/path generation, mock broker
├── skills/             # JSON-based structured definitions for specific strategic roles
├── tests/              # Pytest harnesses (unit and deterministic integration suites)
└── tools/              # Calllable Python actions (bound to agents) grouped by crew
```

## Directory Purposes

**`crews/`:**
- Purpose: Organizes L1 Multi-Agent teams
- Contains: `*_crew.py` returning `Crew` objects
- Key files: `crews/om_crew.py`, `crews/pm_crew.py`, `crews/ceo_crew.py`

**`tools/`:**
- Purpose: Actions for crew logic
- Contains: Python implementations matching CrewAI tool specifications
- Key files: `tools/orchestrator.py`, `tools/om_tools.py`, `tools/pm_tools.py`

**`ralph/`:**
- Purpose: Meta-Verification engine oversight
- Contains: `.yaml` PRDs, loop runners, evaluation heuristics
- Key files: `ralph/ralph_loop.py`, `ralph/code_audit_loop.py`

**`deploy/` & `cron/`:**
- Purpose: Production triggering rules
- Contains: Service definitions, bash triggers
- Key files: `cron/ds_ralph_loop.sh`, `deploy/dispatch_crew.sh`

## Key File Locations

**Entry Points:**
- `pipeline_orchestrator.py`: Invokes the engineering auto-change QA loops
- `trading_desk.py`: Deterministic fast-path simulation and desk loop
- `agent_registry.py`: Root registry preventing direct circular dependencies

**Configuration:**
- `config/antariksh_rules.yaml`: Hard capital parameters, kill switches
- `ralph/constitution.yaml`: Top-level vision constraints
- `config/agents.json`: Specific backstory payloads for the LLM prompts

**Core Logic:**
- `tools/orchestrator.py`: Inter-Crew NLP routing logic

**Testing:**
- `tests/test_integration_end_to_end.py`: End-to-end data flow validation
- `tests/test_ralph_loop.py`: Meta-verification loop unit test

## Naming Conventions

**Files:**
- Snake Case: `pm_tools.py`, `trading_desk.py`
- Markdown Docs: Upper case or Camel Case dependent on type (e.g. `ARCHITECTURE.md` vs `usage_guide.md`)

**Directories:**
- Plural lower case: `crews/`, `tools/`, `agents/`

## Where to Add New Code

**New Feature (LLM capability):**
- Primary code: Add tool inside `tools/{crew_prefix}_tools.py`
- Tests: Expand `tests/test_{crew_prefix}_crew.py`

**New Constraint/Rule:**
- Implementation: Modify `config/antariksh_rules.yaml`
- Verification: Create heuristic inside `ralph/prds/`

**New Core Execution Logic (L0 - 0 LLM):**
- Implementation: Inside `agents/entry/`
- Testing: Add inside `tests/` marked with `@pytest.mark.engine` to avoid slowing down CI

## Special Directories

**`logs/` & `data/`:**
- Purpose: Data lake / persistence
- Generated: Yes (High I/O volume)
- Committed: No (Ignored via `.gitignore`)

**`exec_reports/`:**
- Purpose: Static rendering of performance
- Generated: Yes
- Committed: Usually Yes (serves as truth ledger)

---

*Structure analysis: 2026-10-03*
