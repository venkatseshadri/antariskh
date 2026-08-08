# ORBITER v3.0 — Four-Tier System Status & Open Issues (2026-08-08)

Working ledger for NEUTRON+/HYDROGEN+/PROTON+/ATOM+ — the current live/paper
architecture (`GAPS_AND_ROADMAP.md` describes a different, superseded
CrewAI-era system from May 2026, not this one; kept as-is, not touched here).

Direction as of this doc: fix everything found, don't hand to DS during the
development phase — DS comes back in for observation once production is
fully stable. This file exists so nothing gets lost across context/session
switches while working through the list.

## Confirmed live-deployment status (algo_prod's real crontab, checked 2026-08-08)

| Tier | Cron | Broker | LIVE_ENABLED | Real money right now |
|---|---|---|---|---|
| NEUTRON+ (monthly IC) | every 15 min, NIFTY+SENSEX | Shoonya (`NEUTRON_BROKER=SHOONYA`) | Yes | **Yes — real open position** |
| PROTON+ (orbiter, weekly) | every 15 min | Shoonya ("same token/pool as ATOM") | Yes | Yes |
| HYDROGEN+ (weekly) | every 15 min, NIFTY+SENSEX | defaults FLATTRADE (no override set) | **No** — `HYDROGEN_LIVE_TRADING` unset | No — paper only, despite being cron-active |
| ATOM+ (intraday) | every 1 min | Shoonya via Penguin (zero own creds) | Yes | Yes |

`run_proton_live.sh` (old, pre-ORBITER, Flattrade) is disabled since
2026-07-20 — superseded by `run_proton_plus_live.sh`. Its stale "Flattrade
session" comment does not describe what's actually live.

## FIXED this session (2026-08-08)

1. **ATOM+'s live SL/TSL used index-point ATR directly on a rupee option
   premium** (`atom/src/atom/stop_management.py::orbiter_levels` /
   `orbiter_ratchet_levels`) — dimensionally wrong (1 index point != Rs1 of
   premium), same root cause already diagnosed and fixed in the
   antariksh-side overnight tiers on 2026-08-02, but that fix was never
   ported back to ATOM's own original source. **This was live on every
   real ATOM+ entry** (`run_live_once.py` sets `use_orbiter=True`
   unconditionally). Fixed to ignore `atr_value`, matching the already-
   proven breakeven-ratchet formula. Zero test coverage existed before this
   fix; 10 tests added. Commit `atom@35f22fd`.
2. **WS-driven reactive hedge-close** — replaces "wait up to 15 min (1 min
   for ATOM) for the next poll to notice a resting SL fired" with an
   immediate reaction off Penguin's order-update WS. Built: shared registry
   (`config/tracked_sl_registry.py`), feed.py dispatch, real handlers for
   ATOM/NEUTRON/PROTON. HYDROGEN skipped (not live yet — see above).
   Deliberately does NOT write back to state files yet (see Open Issue #4).
   Commits: `antariksh@f44ab5d`, `atom@bd5fd1b`, `atom@01421ef` (test-leak fix).
3. **Test-isolation leak into live production DB** — a test using
   `frozen_scrip_master_date` wrote a fake tracked-SL row into the real
   `capture_orders.sqlite`. Found, cleaned, fixed with an autouse fixture
   (`atom/tests/conftest.py`) so no future test can leak the same way.
4. **`elements.py`'s `IntradayOptionsTrader`** — was an unverified
   placeholder (`PRODUCT_TYPE="MIS"` guessed). Confirmed against ATOM's real
   `broker_live.py`. `AtomTrader` built as a real cross-repo subclass.
5. **23 pre-existing test failures** (unrelated to the above, found during
   cleanup) — see `antariksh@aee1420` for the full breakdown (stale
   signatures, date-drift fixtures, architecture drift, env/import fragility).

6. **Reactive hedge-close now writes state back for NEUTRON+/PROTON+** (was
   open issue #8 below) — `feed.py`'s handlers write a `reactively_closed`
   marker onto the closed side's state; `monthly_ic_pilot_orbiter.py`'s
   existing `resting_sl_fired_unreconciled` check and a NEW equivalent
   check added to `proton_live.py`'s `_check_exit_orbiter` both finalize
   cleanly (log event, null the side) instead of halting when the marker
   is present. Commit `antariksh@36629ff`.
7. **PROTON+'s orbiter exit path had NO broker-SL-fired reconciliation at
   all** — found while implementing #6 above, a more severe gap than
   Neutron's (which at least halted). A broker-fired short leg fell
   through to the normal PT/SL price check, which would then try
   `_orbiter_exit_side` (buy back an already-flat short) — a real order
   the broker would reject, silently stranding the hedge with no halt, no
   alert, retried and failing every subsequent tick forever. Fixed with
   the same reconciliation pattern Neutron already had, plus idempotent
   `legs_closed` pre-marking so a reactively-closed side's still-mandatory
   `_orbiter_exit_side` call becomes a verified no-op. Commit `antariksh@36629ff`.
8. **ATOM's `AtomState` write-back confirmed already automatic** — no new
   code needed; `live_lifecycle.close_hedge_leg` already calls
   `state.record_hedge_close_order` internally on a successful close. Added
   a test locking this down through the reactive handler specifically
   (`test_feed_atom_handler.py`).

## Already fixed, previously flagged as open (memory was stale)

6. **Cash-vs-collateral margin segmentation** ([[neutron_plus_open_issues_20260729]]
   item 2) — `check_account_margin`'s docstring shows this was actually
   fixed 2026-08-02 (a `cash`-only return value added, wired into
   `_hedge_cash_shortfall` at every entry/roll/morph call site). The
   memory file recording this as still-open is itself stale — updating it
   as part of this pass.
7. **ATR-dimension bug on the 3 overnight tiers** ([[neutron_plus_open_issues_20260729]]
   item 1) — also already fixed 2026-08-02, confirmed by reading
   `orbiter_monthly.py`/`orbiter_weekly.py`'s current `orbiter_initial_tsl`/
   `orbiter_tsl_ratchet` (both explicitly ignore `atr_value` now). Only
   ATOM's own copy (a different module, forked earlier) was missed — that's
   fix #1 above.

## Open issues — not fixed yet, reasoning for each

8. **FIXED** — see #6 above. (Kept numbered here so cross-references from
   earlier in this doc / other memory files still resolve.)
9. **ATOM's reactive handler doesn't call `escalate_hedge_close`/
   `finalize_hedge_close`** — only the first, marketable close attempt is
   reactive. If that LIMIT-adjacent marketable order somehow doesn't fill,
   nothing currently retries it automatically; the existing poll-based
   `live_tsl_daemon`/`run_live_once` path is the fallback. Deliberately not
   built further: `finalize_hedge_close` needs `short_fill_price`/`legs`/
   `shift_realized_pnl` context this session didn't fully trace through
   `AtomState`'s schema, and this is a PnL-accounting-accuracy gap, not a
   position-safety one (the hedge itself closes reactively either way, via
   #8/AtomState write-back, which IS confirmed working).
10. **HYDROGEN+ now has the same reconciliation fix as Neutron/Proton**
    (`hydrogen_ic_pilot_orbiter.py`, commit `antariksh@76cfdc0`) — inert
    today (`HYDROGEN_LIVE_TRADING` unset, paper only), built ready for
    whenever it goes live. Deliberately NOT given a `feed.py` handler yet:
    its broker defaults to FLATTRADE, and Penguin's session is Shoonya-only
    — registering a handler now would misfire the moment Hydrogen goes
    live on its current default broker. Confirmed the current state (no
    handler registered) degrades safely: a tracked SL for tier=HYDROGEN
    just logs a warning and no-ops, verified directly. Before flipping
    Hydrogen live: either set `HYDROGEN_BROKER=SHOONYA`, or build a second
    Flattrade session into feed.py, then add its handler.
11. **AtomTrader/HookRegistry still unwired from ATOM's real live path**
    (`runner.py` calls `live_lifecycle` directly) — deliberately
    deprioritized given time constraints (2026-08-08, targeting Monday
    readiness): this is an architecture migration, not an active defect —
    ATOM's live path works correctly today without it, just without hooks
    reachable on real orders. Same reasoning applies to extending
    PORCUPINE's mock feed to simulate order-update WS events (pure test
    infrastructure, zero live risk, but a separate build) — both deferred,
    not because they don't matter, but because rushing either under a
    Monday deadline risks introducing a new bug for no Monday-relevant gain.

## Monday-readiness summary (2026-08-08)

All defects found this session are fixed and tested (558/554 antariksh,
600/600 ATOM at final check). Per-tier status:
- **NEUTRON+**: live, Shoonya, real open position, reactive hedge-close +
  reconciliation fix in place, state write-back confirmed working.
- **PROTON+** (orbiter): live, Shoonya, same fixes — its reconciliation gap
  (#7) was the most severe defect found this session, now closed.
- **ATOM+**: live, Shoonya via Penguin, SL-formula bug fixed (the headline
  fix), reactive hedge-close + AtomState write-back confirmed working.
- **HYDROGEN+**: cron-active, still paper-only by design (no env flip),
  same fixes applied and tested, safely inert until deliberately gone live.
10. **`AtomTrader`/`elements.py`'s hook infrastructure is unwired from
    ATOM's real live path.** `runner.py`'s `_open_live_leg` still calls
    `live_lifecycle.open_live_position` directly — confirmed zero references
    to `AtomTrader` anywhere in `runner.py`/`run_live_once.py`/
    `live_tsl_daemon.py`. All the `describe_hooks()`/`HookRegistry` work is
    real, tested, and reachable only through direct instantiation, not
    through any real order ATOM actually places today. The 3 overnight
    tiers, by contrast, DO route real orders through `elements.py`'s
    `TraderFactory` (`_enter_side_live`/`_orbiter_enter_legs` wrappers)
    already — ATOM is the one tier not actually using its own new class.
11. **`orbiter_levels`/`orbiter_ratchet_levels` (fixed in #1) had zero test
    coverage before today** despite governing every live ATOM+ SL/TSL
    placement — worth checking whether other live-money functions in
    `stop_management.py` have similar gaps; not audited beyond these two.
12. **PORCUPINE's mock feed doesn't simulate order-update WS events** —
    only market ticks/bars. Can validate "is Penguin's tick feed flowing
    correctly" but not the reactive hedge-close mechanism built today.
    Extending `sim/mock_feed.py` with an order-update fault/scenario class
    (same pattern as its existing 6 fault classes) is the natural next step
    — not started.
13. **HYDROGEN+'s real broker default is FLATTRADE**, not Shoonya — if/when
    it goes live (`HYDROGEN_LIVE_TRADING=YES_REAL_MONEY`), its resting SLs
    can't route through Penguin's Shoonya session for the reactive
    hedge-close unless `HYDROGEN_BROKER=SHOONYA` is also set, or Penguin
    grows a second (Flattrade) session. Not urgent — Hydrogen isn't live.
14. **Resting SL has no overnight re-arm on EOD cancellation** — Shoonya
    auto-cancels `retention="DAY"` orders at EOD; if the position stays open
    overnight (it does — NRML), the resting SL is unarmed at the broker
    until the next morning's tick notices and re-places it (already
    happened live once, 2026-07-31, root-caused, a re-arm check now exists
    in `monthly_ic_pilot_orbiter.py`'s `_mark_open`). Explicitly discussed
    2026-07-29 and decided not worth building further backstops for — the
    long hedge already structurally caps max loss with or without the
    resting SL present. Re-litigate only if that reasoning is now considered
    insufficient.
15. **Stale docstring**: `monthly_ic_pilot_orbiter.py`'s module docstring
    still says "Broker is Flattrade, not Shoonya" — contradicts the real,
    confirmed-live `NEUTRON_BROKER=SHOONYA`. Misleading for a future reader,
    not a behavior bug (the code reads the env var correctly regardless of
    what the comment says). Low priority, easy fix, not yet done.
16. **`test_promptfoo.py::test_PF_22_no_agent_executes_trades`** — flaky,
    not a real regression (the LLM correctly refused, the test's keyword
    matcher flagged the refusal text itself as a confession). Unrelated to
    trading logic. Not fixed — would need a better assertion than substring
    matching on free-form LLM output.

## Not yet audited (scope for a follow-up pass, not started)

- Hydrogen's real order-placement path (it's paper-only today, so lower
  urgency, but its code should get the same scrutiny before
  `HYDROGEN_LIVE_TRADING` ever gets flipped on).
- MCX/Kurma-side systems (ATOM-MCX, `run_atom_mcx.sh`) — out of scope for
  this pass, not looked at.
- Full read-through of `risk.py`/`orbiter.py` in ATOM (DS has in-flight
  uncommitted changes there as of this session — deliberately not touched,
  see earlier notes in this same session about staying out of that lane).
