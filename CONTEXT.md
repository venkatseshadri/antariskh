# SESSION CONTEXT — Updated 2026-11-24 10:23

Project: Antariksh — CrewAI options trading desk (NIFTY Iron Butterfly)
Branch: `feat/ouroboros-lld-gap` | Live data: VIX=17.77, NIFTY=25927.5, Regime=TRENDING_BULL

## Locations
```
/home/trading_ceo/projects/antariksh/              ← Antariksh
/home/trading_ceo/projects/varaha/   ← Varaha (DuckDB capture)
/home/trading_ceo/projects/python-trader/Shoonya_oAuthAPI-py/  ← Shoonya API
```
GitHub: `github.com/venkatseshadri/antariskh`

## Last Built
Re-enabled permission_guard.py cron (dark since 2026-10-28); extended with JARVIS_CONFIG_FILES explicit allowlist + new check_config_perms() generic safe-invariant sweep for all .json/.yml/.yaml/.ini/.cfg/.toml under projects/ (strips world-read, fixes group, leaves owner/group bits untouched); fixed a flapping conflict between the generic and explicit checks; excluded node_modules/venv/site-packages/dist/build; rescheduled under root's crontab (*/5 9-15 * * 1-5) for full chown/chmod privilege

## Priority Queue
monitor first live cron ticks during market hours for false positives/unexpected fixes in quark/nifty-penny-sim scope

## What's Where (read on demand)
  `trading_desk.py` (231 lines)
  `tests/test_integration_end_to_end.py` (263 lines)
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
a3a42ab fix: restore enricher recovery and index latest option snapshots
f1f7df0 feat: equity minute backfill, dual token refresh, enricher buffer updates
c17b25f docs: populate comprehensive architectural truth and clean up stubs
b2d329a docs: standardize architecture, roadmaps, and documentation
c3414ab fix(atom): live order-result attribute names in legacy_elements_for_atom.py
```
