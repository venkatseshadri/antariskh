# Review request: skip real-broker margin check for PAPER order_mode

## Why
ATOM+ (paper, Phase1/2, no broker order path) and PROTON base (DRY_RUN,
LIVE_ENABLED=False) both call a REAL-broker-margin sanity check
(`broker_margin_available`/`check_account_margin`) even though neither ever
draws real margin. Today (2026-07-20) PROTON base's paper cron got
`REFUSE_ENTRY: margin_floor_check_failed` all day — a paper trade blocked
by a real shared-account margin shortfall it never actually needs.
PROTON+ (LIVE_ENABLED=True, real money since 2026-07-17) legitimately needs
this check and must keep it.

## Changes

### atom/src/atom/risk.py (evaluate(), ~line 191-205)
Before:
```python
if "broker_margin_available" in account:
    if account["broker_margin_available"]:
        floor = cfg.get("risk.broker_margin_floor_inr", 50000)
        if account.get("broker_free_margin", 0) < floor:
            reasons.append("BROKER_MARGIN_LOW")
    else:
        info_reasons.append(f"BROKER_MARGIN_UNKNOWN:{account.get('broker_margin_reason')}")
```
After: same body, gated by `and account.get("order_mode") != "PAPER"` on the
outer `if`. Missing/other order_mode still runs the check (fail-closed
default, matches this module's stated "fails CLOSED on ambiguity" invariant
in its docstring).

### atom/src/atom/atom_state.py (derive_account(), return dict)
Added a new key to the returned dict:
```python
"order_mode": "PAPER",  # Phase 1/2 has no broker order path at all yet — hardcoded
```
Constant, not a flag read — mirrors the exact same precedent/comment already
in run_live_once.py's decision-ledger event (`"order_mode": "PAPER"`, with a
"must become a real flag read if Phase 3 lands" note).

### antariksh/proton_live.py — 3 call sites of check_account_margin()
All three wrapped in `if LIVE_ENABLED:` (the existing module-level flag,
`PROTON_LIVE_TRADING == "YES_REAL_MONEY"`, already used elsewhere in this
file to gate real vs paper order placement):
1. `_try_enter()` (legacy path, ~line 596) — margin check only when LIVE_ENABLED.
2. `_try_enter_orbiter()` (~line 1192, the ORBITER v3 path — this is the ONE
   actually invoked in production; `__main__` always calls
   `run_live_once(use_orbiter=True)`) — same gate.
3. NUCLEUS-missing fallback margin check (~line 1257) — outer `if` gained
   `LIVE_ENABLED and` prefix so the whole fallback block (including its
   REFUSE_ENTRY and NUCLEUS_FALLBACK ledger log) is skipped in paper mode.

NUCLEUS ceiling check itself (`required_margin > nucleus_ceiling`, the
capital-allocation gate, separate from the broker margin *floor* check) was
left untouched — out of scope, user asked specifically about margin checks
blocking paper trades, not NUCLEUS capital sizing.

## Verification done
- `atom/`: full suite `pytest -q` → 567 passed (was already green before edit,
  re-ran after).
- `antariksh/`: `pytest tests/test_proton_live_broker_path.py -q` → 25 passed.
- `antariksh/`: mandatory `tests/test_integration_end_to_end.py` → 39/39 passed.

## What I want checked
1. Is `account.get("order_mode") != "PAPER"` in risk.py the right fail-closed
   direction, or should it be an explicit allowlist (`== "REAL"` to skip)
   instead of a denylist (`!= "PAPER"` to skip)? Reasoning either way — MCX
   (mcx_state.py's derive_account) never sets broker_margin_available at all,
   so this branch is currently ATOM-NIFTY/SENSEX-only regardless.
2. Any call path to proton_live.py's check_account_margin() I missed (e.g.
   test mocks that assert the OLD unconditional-call behavior and would now
   silently pass for the wrong reason)?
3. Any reason PROTON+'s real-money path could be affected by this change —
   i.e., does `LIVE_ENABLED` ever evaluate True unexpectedly for what should
   be a paper run, or False for what should be a real run? It's read once at
   import time from `os.environ.get("PROTON_LIVE_TRADING")`.
4. Not yet committed to git in either repo. Flag anything that should block
   this before a production push.
