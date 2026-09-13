# SESSION CONTEXT — Updated 2026-09-13 23:39

Project: Antariksh — CrewAI options trading desk (NIFTY Iron Butterfly)
Branch: `feat/ouroboros-lld-gap` | Live data: VIX=12.25, NIFTY=23435.1, Regime=SIDEWAYS

## Locations
```
/home/trading_ceo/projects/antariksh/              ← Antariksh
/home/trading_ceo/projects/varaha/   ← Varaha (DuckDB capture)
/home/trading_ceo/projects/python-trader/Shoonya_oAuthAPI-py/  ← Shoonya API
```
GitHub: `github.com/venkatseshadri/antariskh`

## Last Built
refactor: split entry_tools.py (2707L) into tools/entry/ submodules with backward-compatible facade, fixed T22 holiday fixture

## Priority Queue
next monolith: pa_tools.py (1622L) or trading_desk.py (1928L)

## What's Where (read on demand)
  `trading_desk.py` (231 lines)
  `tests/test_integration_end_to_end.py` (263 lines)
  `ARCHITECTURE.md` (698 lines)
  `GAPS_AND_ROADMAP.md` (209 lines)
  `TRADING_DESK_VALIDATION.md` (443 lines)
  `crews/ta_crew.py` (428 lines)
  `crews/pm_crew.py` (170 lines)
  `tools/risk_tools.py` (606 lines)
  `tools/execution_tools.py` (621 lines)
  `tools/contract_tools.py` (526 lines)

## Verify State
```bash
cd /home/trading_ceo/projects/antariksh
git log --oneline -3
python3 tests/test_integration_end_to_end.py   # integration suite
python3 trading_desk.py --test-triggers        # 4 trigger tests
python3 -c "import os; os.environ.pop('ANTARIKSH_MOCK_MODE',''); from trading_desk import engine_scout_regime; r=engine_scout_regime(); print(f'Live: VIX={r.vix} Regime={r.regime}')"
```

## Recent Commits
```
e83d412 refactor: split tools/entry_tools.py into tools/entry/ submodules
1c4f349 feat: NIFTY VRP bypass on vol gate + EWMA RV for Hydrogen
4b39953 fix: PROTON+ nucleus margin check read HYDROGEN's ceiling, not its own
90662ec docs: Hydrogen fix + Monday-readiness summary
76cfdc0 feat: HYDROGEN+ gets the same reconciliation fix as Neutron/Proton
```
