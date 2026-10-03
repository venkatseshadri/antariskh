# Elements OOP Architecture

`antariksh/elements.py` — shared live-order execution code for the ORBITER v3.0
overnight/EOD tiers (NEUTRON+, HYDROGEN+, PROTON+). Built 2026-08-07, replacing an
earlier flat-function version of the same file after user direction to go OOP
before more tiers/instrument types (futures) arrive.

## Why this exists

Each tier used to keep its own copy-pasted entry/exit/SL-replace/roll logic. A bug
fix in one (e.g. NEUTRON+'s Aug6/7 stranded-leg and SL-replace-race fixes) never
reached the others without a second manual pass. One class hierarchy, all tiers
inherit from it.

## Class hierarchy

```mermaid
classDiagram
    class GenericTrader {
        +api
        +broker: str
        +mode: str
        +paper_orders: list~dict~
        +hooks: HookRegistry
        BROKER: str | None = None
        DEFAULT_MODE = "LIVE"
        +place_leg(action, exchange, tsym, qty, price, remarks, token) @hookable
        +place_resting_sl(action, exchange, tsym, qty, trigger, remarks) @hookable
        +cancel_order(orderno) @hookable
        +cancel_resting_sl(sl_order_ids) @hookable
        +confirm_fill(norenordno) @hookable
        +check_account_margin() @hookable
        +verify_positions(expected) @hookable
        +replace_resting_sl_order(...) @hookable
    }

    class HookRegistry {
        no-op by default
        +set(method_name, hook)
        +get(method_name)
    }
    GenericTrader o-- HookRegistry

    class MockGenericTrader {
        DEFAULT_MODE = "PAPER"
    }

    class DerivativesTrader {
        <<placeholder>>
        F&O tier: expiry-bound, margin-based.
        No methods yet — real seam is
        product_type=NRML baked into the
        primitives above, not parameterized.
    }

    class MockDerivativesTrader {
        DEFAULT_MODE = "PAPER"
    }

    class OptionsTrader {
        +verify_real_entry(legs, qty, margin_before) @hookable
        +enter_side(side, qty, remarks_prefix) @hookable
        +exit_side(side, qty, exit_prices, remarks_prefix) @hookable
        +replace_resting_sl(side, qty, new_trigger, remarks_prefix) @hookable
        +roll_leg(side, leg_name, resolve_new_leg, instrument, S, qty, atr, orbiter_initial_tsl_fn, remarks_prefix) @hookable
    }

    class MockOptionsTrader {
        DEFAULT_MODE = "PAPER"
    }

    class FuturesTrader {
        <<placeholder>>
        no futures tier built yet;
        would need its own contract-month
        rollover method, not roll_leg
    }

    class MockFuturesTrader {
        DEFAULT_MODE = "PAPER"
    }

    class OvernightOptionsTrader {
        PRODUCT_TYPE = "NRML"
        docs-only, not yet wired
        into actual order placement
    }

    class MockOvernightOptionsTrader {
        DEFAULT_MODE = "PAPER"
    }

    class IntradayOptionsTrader {
        <<placeholder, unverified>>
        PRODUCT_TYPE = "MIS" (assumed,
        not checked against ATOM's
        actual code). No tier wired yet.
    }

    class MockIntradayOptionsTrader {
        DEFAULT_MODE = "PAPER"
    }

    class HydrogenTrader {
        BROKER = None (passed per run,
        HYDROGEN_BROKER env, default FLATTRADE)
        EXPIRY_CADENCE = "WEEKLY"
        STRIKE_METHOD = "WING_COUNT"
        WING_STRIKES = 2
    }

    class MockHydrogenTrader {
        DEFAULT_MODE = "PAPER"
    }

    class ProtonTrader {
        BROKER = "SHOONYA"
        EXPIRY_CADENCE = "WEEKLY"
        STRIKE_METHOD = "DELTA_TARGET"
        INSTRUMENTS = (NIFTY, SENSEX)
        TARGET_DELTA = {NIFTY:.25, SENSEX:.20}
        WING_PCT = 0.0075
    }

    class MockProtonTrader {
        DEFAULT_MODE = "PAPER"
    }

    class NeutronTrader {
        <<not yet added>>
        real live money — migrated last,
        after Hydrogen + Proton proven.
        Will be EXPIRY_CADENCE="MONTHLY",
        STRIKE_METHOD="WING_COUNT",
        WING_STRIKES=2 (same method as
        Hydrogen, per monthly_ic_pilot_
        orbiter.py's current constant)
    }

    GenericTrader <|-- MockGenericTrader
    GenericTrader <|-- DerivativesTrader
    DerivativesTrader <|-- MockDerivativesTrader
    DerivativesTrader <|-- OptionsTrader
    DerivativesTrader <|-- FuturesTrader
    OptionsTrader <|-- MockOptionsTrader
    OptionsTrader <|-- OvernightOptionsTrader
    OptionsTrader <|-- IntradayOptionsTrader
    FuturesTrader <|-- MockFuturesTrader
    OvernightOptionsTrader <|-- MockOvernightOptionsTrader
    OvernightOptionsTrader <|-- HydrogenTrader
    OvernightOptionsTrader <|-- ProtonTrader
    OvernightOptionsTrader <|-- NeutronTrader
    IntradayOptionsTrader <|-- MockIntradayOptionsTrader
    HydrogenTrader <|-- MockHydrogenTrader
    ProtonTrader <|-- MockProtonTrader
```

**Intraday vs overnight, added 2026-08-07**: `OptionsTrader` splits into
`OvernightOptionsTrader` (NEUTRON+/HYDROGEN+/PROTON+ — NRML carry-forward,
positions held across sessions) and `IntradayOptionsTrader` (ATOM's shape —
forced same-day square-off, `PRODUCT_TYPE="MIS"`). **Confirmed 2026-08-08**
against ATOM's real `broker_live.py` (`product_type=INTRADAY`, Shoonya's
"I") — was an unverified assumption before that. A real tier is now wired
to it: `AtomTrader`, in ATOM's own repo
(`/home/trading_ceo/projects/atom/src/atom/elements.py`), a genuine cross-repo
subclass — `enter_side`/`verify_real_entry`/`verify_positions` inherited
unchanged, the primitives overridden to call ATOM's own broker functions,
and ATOM-specific new methods (`sync_exit`/`close_hedge_leg`/`step_tsl`/etc)
for the parts with no equivalent shape here (ATOM's exit is async and
broker-SL-fire-driven, not a synchronous `exit_side` call). See that file's
module docstring for the full inherited/overridden/new breakdown.

**`PRODUCT_TYPE`/`EXPIRY_CADENCE`/`STRIKE_METHOD`/etc. are documentation
only right now** — none of them are read by any method in `elements.py`.
The underlying `place_leg`/`place_resting_sl` (`monthly_ic_pilot.py`)
hardcode `NRML` regardless of what `PRODUCT_TYPE` says, and the real
strike-selection/expiry logic still lives entirely in each tier's own
outer module (`hydrogen_ic_pilot_orbiter.py`, `proton_live.py`), not in
these classes. These attributes exist so the differences are named and
correct in one place, not so behavior changes today.

Every level of the real hierarchy now has a same-name `Mock*` sibling
(`DEFAULT_MODE = "PAPER"`) — `MockGenericTrader`, `MockDerivativesTrader`,
`MockOptionsTrader`, `MockFuturesTrader`, `MockOvernightOptionsTrader`,
`MockIntradayOptionsTrader`, plus the tier leaves
`MockHydrogenTrader`/`MockProtonTrader`. Each tests only what its real
counterpart adds: `MockGenericTrader` exercises the raw order primitives
with no spread/F&O assumptions; `MockDerivativesTrader` is currently
identical in surface (placeholder parent, no methods yet) but is in place
for whenever `DerivativesTrader` gets real methods; `MockOptionsTrader`
exercises the spread orchestration; `MockFuturesTrader` is a placeholder
ready for whenever `FuturesTrader` is real. This avoids re-proving the same
base-class logic once per tier — a bug in `place_leg` itself only needs
`MockGenericTrader` to catch it, not every tier's mock separately.

## Factory pattern: processes ask for a trader by parameters, not by class name

Added 2026-08-07, after clarifying the actual goal — **not** merging the separate
cron-invoked processes into one generic runner (that would entangle genuinely
different strike-selection/signal logic that's deliberately kept apart per tier).
Each process (`hydrogen_ic_pilot_orbiter.py`, `proton_live.py`, and
`monthly_ic_pilot_orbiter.py` once migrated) stays its own file, its own cron
schedule, its own lock — only *which Trader class backs it* is no longer
hardcoded by import.

```python
class TraderFactory:
    _REGISTERED = [HydrogenTrader, ProtonTrader, NeutronTrader]

    @classmethod
    def create(cls, api, *, product_type, cadence, strike_method, broker=None, mode=None):
        key = (product_type, cadence, strike_method)
        ...
```

Registry keys are **read off each class's own `PRODUCT_TYPE`/`EXPIRY_CADENCE`/
`STRIKE_METHOD` attributes** (the same ones added above), not hardcoded as a
separate literal dict — so the registry can never drift out of sync with the
classes it registers. 3 dimensions, not fewer: `HydrogenTrader` and
`NeutronTrader` are both `(NRML, WING_COUNT)` — only `CADENCE`
(`WEEKLY` vs `MONTHLY`) tells them apart, so 2 dimensions wouldn't disambiguate.
`broker`/`mode` stay runtime constructor args, not registry keys — they
configure an instance, they don't change which class you get.

All three wired call sites:

```python
# hydrogen_ic_pilot_orbiter.py
def _get_trader(api):
    return TraderFactory.create(api, product_type="NRML", cadence="WEEKLY",
                                 strike_method="WING_COUNT", broker=BROKER)

# proton_live.py — no broker= passed, ProtonTrader.BROKER="SHOONYA" static default covers it
def _get_trader(api):
    return TraderFactory.create(api, product_type="NRML", cadence="WEEKLY",
                                 strike_method="DELTA_TARGET")

# monthly_ic_pilot_orbiter.py — env-selected broker, same reasoning as Hydrogen
def _get_trader(api):
    return TraderFactory.create(api, product_type="NRML", cadence="MONTHLY",
                                 strike_method="WING_COUNT", broker=BROKER)
```

If a tier's implementation ever gets renamed or restructured, only
`TraderFactory._REGISTERED` changes — no process file needs touching.
Requesting an unregistered combination raises `ValueError` rather than
silently returning nothing.

## Why the methods live where they do (2026-08-07 Q&A)

Real question raised: "a trade is a trade, you just call place_leg — why is
enter_side/verify_real_entry/replace_resting_sl on OptionsTrader instead of
GenericTrader?" Answers, per method:

- **`enter_side`/`exit_side`**: not "enter a trade" — `place_leg` (on
  `GenericTrader`) already is that, instrument-agnostic. These are one level
  up: orchestrating TWO correlated legs (hedge+short) as one atomic sequence
  with naked-leg safety. That sequencing only exists because a 2-leg spread
  exists — a single-instrument trade has no "side" to enter. Genuinely
  options/spread-specific.
- **`verify_real_entry`**: **not** inherently options-specific — the
  underlying operation ("does the broker's actual position match what I
  expect for this one tsym") is generic. **Pushed down 2026-08-07** to
  `GenericTrader.verify_positions({tsym: expected_qty, ...})`; `OptionsTrader.
  verify_real_entry` is now a thin 2-leg wrapper over it. See the push-down
  section below for the exact behavior-preservation details (retry timing,
  API-call count).
- **`replace_resting_sl`**: same story as `verify_real_entry` — hardcoded
  `side["legs"]["short"]`, but "cancel old SL, place new SL, don't place
  before checking the cancel" applies to any single position with a resting
  stop, options or not. **Pushed down 2026-08-07** to
  `GenericTrader.replace_resting_sl_order(old_ordno, action, exchange, tsym,
  qty, new_trigger, remarks_prefix)`; `OptionsTrader.replace_resting_sl` is
  now a thin wrapper.
- **`roll_leg`**: genuinely options-specific, no ambiguity — rolling a
  strike (close one strike, open a different strike, same expiry) is an
  options-only concept. Futures' analogous operation is contract-month
  rollover — conceptually similar, mechanically different, would be its
  own method on `FuturesTrader`, not shared code.
- **`GenericTrader` isn't actually asset-class-generic today**: the
  underlying `place_leg`/`place_resting_sl` (imported from
  `monthly_ic_pilot.py`) hardcode `product_type=NRML` (F&O carry-forward).
  Real cash/equity/crypto trading needs a different product type — that's
  the actual reason `DerivativesTrader` exists as a named layer: it's where
  "NRML, expiry-bound, margin-based" lives conceptually, even though no
  code lives there yet. A future cash/crypto tier would be a
  `GenericTrader` sibling of `DerivativesTrader`, not a child of it.

## Testing: mode injection + PAPER call recording

`mode` ("LIVE"/"PAPER") is a constructor arg on `GenericTrader`, not hardcoded —
subclasses set `DEFAULT_MODE` and a caller can still override it explicitly.
In PAPER mode every order-placing primitive (`place_leg`, `place_resting_sl`,
`cancel_order`, `cancel_resting_sl`) short-circuits to a canned successful
result **without touching `self.api`** — so `api=None` works — and appends
the call's exact parameters to `self.paper_orders`. That list is the
assertion surface for tests: correct action/exchange/tsym/qty/price/trigger
reached the placement call, and in the right order (hedge before short on
entry, short before hedge on exit, cancel before replace on SL-replace).

**Deliberately out of scope**: whether the broker actually accepts/fills the
order, WS behavior, rejection handling — that's the broker's own
responsibility, already covered by the separate Shoonya/Flattrade test
suites. This hierarchy's tests stop at "did we send the right order," not
"did the order execute."

`MockOptionsTrader`, `MockHydrogenTrader`, `MockProtonTrader` are thin
subclasses that just set `DEFAULT_MODE = "PAPER"` — self-documenting test
fixtures. Functionally identical to constructing the real tier class with
`mode="PAPER"` explicitly; the Mock names exist for readability at call
sites in tests, not because they behave differently.

```python
from elements import MockProtonTrader

t = MockProtonTrader(api=None)
t.enter_side(side, qty, "TEST_PROTON")
assert t.paper_orders[0]["call"] == "place_leg"
assert t.paper_orders[0]["action"] == "B"   # hedge BUY first
assert t.paper_orders[1]["action"] == "S"   # short SELL second
assert t.paper_orders[2]["trigger"] == side["dynamic_sl"]
```

## What's live vs planned

| Class | Status | Notes |
|---|---|---|
| `GenericTrader` | Built | Broker-agnostic order primitives only — no spread-shape assumptions. Not fully asset-class-generic yet (NRML hardcoded downstream, see Q&A below). |
| `DerivativesTrader` | Built, placeholder | No methods — names the F&O (NRML, expiry-bound) seam between options/futures and any future cash/crypto tier. |
| `OptionsTrader` | Built | 2-leg (short+hedge) spread execution. All current tiers are options tiers. |
| `FuturesTrader` | Stub only | Sibling of `OptionsTrader`, empty — no futures tier exists to justify building it out yet. |
| `OvernightOptionsTrader` | Built, placeholder | `PRODUCT_TYPE="NRML"` — documents the shape all 3 overnight tiers share; not read by any method yet. |
| `IntradayOptionsTrader` | Built + wired (2026-08-08) | `PRODUCT_TYPE="MIS"` confirmed against ATOM's real `broker_live.py`. `AtomTrader` (ATOM's own repo) is a real cross-repo subclass — see elements.py's `IntradayOptionsTrader` docstring. |
| `HydrogenTrader` | Built + wired | `hydrogen_ic_pilot_orbiter.py`'s wrapper functions call this class. `EXPIRY_CADENCE`/`STRIKE_METHOD`/`WING_STRIKES` are metadata only. |
| `ProtonTrader` | Built + wired | `proton_live.py`'s wrapper functions call this class. `EXPIRY_CADENCE`/`STRIKE_METHOD`/`INSTRUMENTS`/`TARGET_DELTA`/`WING_PCT` are metadata only. |
| `NeutronTrader` | Built + wired (2026-08-07, migrated last per plan) | `monthly_ic_pilot_orbiter.py`'s wrapper functions call this class. `EXPIRY_CADENCE="MONTHLY"`, `STRIKE_METHOD="WING_COUNT"`, `WING_STRIKES=4` (widened from 2 same day, separate change). `roll_leg` NOT migrated — `_roll_leg_live` stays local, has illiquid-strike/hedge-cash-shortfall checks `OptionsTrader.roll_leg` doesn't. |
| `MockGenericTrader` / `MockDerivativesTrader` / `MockOptionsTrader` / `MockFuturesTrader` / `MockOvernightOptionsTrader` / `MockIntradayOptionsTrader` / `MockHydrogenTrader` / `MockProtonTrader` / `MockNeutronTrader` | Built | One `DEFAULT_MODE = "PAPER"` mock per level of the real hierarchy, not just the leaves — see Testing section below. |

## Per-tier properties — what's generic vs what's overridden

Real values, pulled from each tier's actual code (not assumed) on 2026-08-07. All of
these are **metadata attributes only** — none are read by any method in `elements.py`
yet; the real strike-selection/expiry/instrument logic still lives entirely in each
tier's own outer module. Recorded here so the differences are documented in one place,
per the user's ask, not because behavior changed.

| Attribute | `HydrogenTrader` | `ProtonTrader` | `NeutronTrader` | Owner if generic |
|---|---|---|---|---|
| `BROKER` | `None` (env-selected per run, `HYDROGEN_BROKER`, default `FLATTRADE`) | `"SHOONYA"` (hardcoded) | `None` (env-selected per run, `NEUTRON_BROKER`, default `FLATTRADE`, isolated session from ATOM) | `GenericTrader.BROKER` (per-instance override) |
| `PRODUCT_TYPE` | `"NRML"` | `"NRML"` | `"NRML"` (inherited) | `OvernightOptionsTrader` — genuinely shared by all 3 |
| `EXPIRY_CADENCE` | `"WEEKLY"` | `"WEEKLY"` | `"MONTHLY"` | Not generic — differs by tier |
| `STRIKE_METHOD` | `"WING_COUNT"` (`WING_STRIKES=2`) | `"DELTA_TARGET"` (`TARGET_DELTA`, `WING_PCT`) | `"WING_COUNT"` (`WING_STRIKES=4`, widened from 2 same day — separate change, same as Hydrogen's *method*, not its wing count) | Not generic — Hydrogen/Neutron share one method, Proton uses a different one |
| Instrument scope | Runtime CLI arg — 2 separate cron processes (`..._nifty.sh` / `..._sensex.sh`) | `INSTRUMENTS=("NIFTY","SENSEX")` — both handled inside 1 process, alternation logic | Same pattern as Hydrogen (2 separate cron processes, `..._nifty.sh` / `..._sensex.sh`) | Not generic — structurally different, not just a different value |

The instrument-scope row matters more than it looks: Hydrogen and Neutron are each
**two independent OS processes** (one per index), so "instrument" can never be a fixed
class attribute for them — it's a runtime argument to the outer script. Proton is
**one process** handling both indices with its own alternation logic, so `INSTRUMENTS`
being a tuple is a real structural fact, not just a stylistic choice.

## Method reuse across tiers

Every method below is defined **once**, in `OptionsTrader` (or `GenericTrader` for the
lower-level primitives), and reused unchanged by every tier's leaf class. A tier only
differs by `broker` and whatever instrument/expiry params live outside this file in
each tier's own module — this file only owns order execution, not signal/entry-timing
logic.

| Method | Owner class | Used by |
|---|---|---|
| `place_leg`, `place_resting_sl`, `cancel_order`, `cancel_resting_sl`, `confirm_fill`, `check_account_margin` | `GenericTrader` | Hydrogen, Proton, Neutron |
| `verify_positions` | `GenericTrader` **(new 2026-08-07)** | Generic N-tsym position check — pushed down from `verify_real_entry`, which wasn't actually 2-leg-specific, just implemented as if it were. |
| `replace_resting_sl_order` | `GenericTrader` **(new 2026-08-07)** | Generic single-order cancel-then-replace-with-retry — pushed down from `replace_resting_sl`, same reasoning. |
| `verify_real_entry` | `OptionsTrader` (thin wrapper over `verify_positions`) | Hydrogen, Proton, Neutron |
| `enter_side` | `OptionsTrader` | Hydrogen, Proton, Neutron |
| `exit_side` | `OptionsTrader` | Hydrogen, Proton, Neutron |
| `replace_resting_sl` | `OptionsTrader` (thin wrapper over `replace_resting_sl_order`) | Hydrogen, Proton, Neutron |
| `roll_leg` | `OptionsTrader` | Not used by any tier — Neutron (the only tier that currently rolls legs) keeps its own `_roll_leg_live` local, deliberately unmigrated (has illiquid-strike + hedge-cash-shortfall checks this method doesn't). |

**2026-08-07 push-down**: per the stated design rule — generality decreases as you go
down the hierarchy, a fix's blast radius should match its level — `verify_real_entry`
and `replace_resting_sl` had real generic logic hardcoded to the 2-leg shape (checking
`legs["hedge"]`/`legs["short"]` by name, `side["legs"]["short"]` by name) even though
neither operation is inherently spread-specific. Pushed the actual position-check and
cancel-then-replace logic down to `GenericTrader.verify_positions`/
`replace_resting_sl_order` (both take plain tsym/qty args, no `side`/`legs` dict shape
assumed). `OptionsTrader.verify_real_entry`/`replace_resting_sl` kept their exact
original external signatures and return shapes (both are still what every call site in
`hydrogen_ic_pilot_orbiter.py`/`proton_live.py` calls) — they're now thin wrappers that
translate the 2-leg `side`/`legs` shape into calls on the generic primitives. `verify_positions`
does ONE `get_positions()` read per retry attempt checked against ALL requested tsyms at
once (not a separate retry loop per tsym), so calling it for a 2-leg spread costs exactly
the same API calls and worst-case wait as the original hardcoded version — pushing the
logic down was verified not to silently add latency or extra broker calls. Verified with
both a PAPER-mode and a stub-broker LIVE-mode test: retry-loop behavior, cancel-failure
short-circuit (no new SL placed after a failed cancel), and `side["sl_order_ids"]`
side-effect all match pre-refactor behavior exactly.

## Extension points: indicator plugin registry (enrichment layer)

Added 2026-08-07, same session, different layer than `HookRegistry` above and
deliberately so: a new indicator (e.g. Alligator) can't be reached by hooking
`elements.py`, because indicators get computed upstream, in
`enrichers/instrument_enricher.py`, hours before `enter_side`/`exit_side` are ever
called — separate live cron processes per instrument, feeding one shared
`market_data_enriched` table that ATOM (intraday), the overnight tiers, and any future
MCX-futures tier all read from. This registry is that layer's equivalent extension
point: `enrichers/lib/indicator_plugins.py` — `register(name, fn)`, empty by default,
zero effect on any existing row until something registers. `instrument_enricher.py`'s
`enrich_bar()` calls `compute_all(buf, bar, spot, row)` once per bar, after building its
row from the existing `compute_pivots`/`compute_fibs`/`compute_smc_indicators`/etc.
calls (all unchanged) — every plugin's output gets JSON-serialized into one
`plugin_indicators` column (added to `ENRICHED_COLUMNS` as a one-time schema change;
adding any number of future plugins never needs another schema/ALTER TABLE step).

**Fault isolation, not a policy gate**: each plugin runs in its own try/except —
verified a broken plugin logs and is silently skipped rather than crashing the live
enrichment process or blocking other plugins' output. This is basic engineering
necessity (a live per-instrument cron process cannot go down because of one
experimental indicator), not the deliberate review/approval gating a real AI-authored
plugin would need before its output feeds actual trading decisions — that gating is
explicitly not built, same "guardrails come later, entry point comes now" reasoning as
`HookRegistry` above.

Verified standalone (isolated from any live DB/broker dependency): empty-registry
no-op, a registered plugin's output correctly appears in `compute_all`'s result, and a
broken plugin is caught/logged without affecting a simultaneously-registered good
plugin. `instrument_enricher.py`'s wiring itself verified via syntax check + clean
import (constructing a full live `Enricher` instance requires DB/broker setup out of
scope for this verification pass).

## Extension points: HookRegistry (for a future AI/optimization layer)

Added 2026-08-07. Every real operation on `GenericTrader` and `OptionsTrader` (13
methods — everything except `__init__` and private `_`-prefixed helpers) is decorated
`@hookable`. No-op today — this is scaffolding, not active behavior, per explicit
direction ("add hookpoints now... where it is going to not do anything yet").

**Model: AOP "around" advice**, one mechanism covers all three needs raised (observe,
override, inject):

```python
class HookRegistry:
    def set(self, method_name: str, hook): ...   # hook(instance, name, args, kwargs, call_original) -> result

def hookable(method):
    # wraps method: if a hook is registered for method.__name__, calls
    # hook(self, name, args, kwargs, call_original) instead of method directly.
    # No hook registered -> falls straight through, zero overhead/behavior change.
```

A hook receives `call_original` — a bound callable for the real implementation — and
decides whether/when/how to call it:

| What the hook does | Effect |
|---|---|
| Calls `call_original(*args, **kwargs)`, returns its result unchanged | Pure observation (logging, instrumentation, diagnosis) |
| Calls `call_original`, inspects/logs the result before returning it | Observation with post-processing |
| Mutates `args`/`kwargs` before calling `call_original` | Parameter override — e.g. swap `side["legs"]["hedge"]` to a different already-resolved contract before `enter_side` runs (see below) |
| Never calls `call_original`, returns its own value | Full bypass/replace |

**Wiring — per-instance, not global**: `Trader(api, hooks=my_registry)` (default
`hooks=None` → an empty no-op `HookRegistry()`, created fresh per instance). Both
`TraderFactory.create(...)` and both processes' `_get_trader(api, hooks=None)` helpers
already forward a `hooks=` param through — currently always `None` at every real call
site, so this is fully inert today. Deliberately NOT a class-level/global registry (a
global mutable hook silently changing every tier at once is a much bigger footgun on a
live trading system) — but `HookRegistry` is just an object, so constructing **one** and
passing the same instance into multiple traders gets shared/global-like behavior without
a separate global mechanism being built in.

**Resolved ambiguity — does an AI need hooks outside `elements.py` too?** No. The
motivating example ("AI wants next week's hedge instead of current week's") looked like
it needed hooks in each tier's own strike/expiry-resolution code (outside this file,
untouched by this migration) — but it doesn't: `side` is a plain mutable dict, and a
hook is an arbitrary Python callable with full access to whatever it needs (it can call
`TokenResolver` itself). A hook on `enter_side` can resolve the alternate contract and
mutate `side["legs"]["hedge"]` before invoking `call_original` — verified working (see
below). Hooking only inside `elements.py` is sufficient for this class of override.

**Verified** (`api=None`, `MockProtonTrader`/`MockHydrogenTrader`):
1. No hooks attached → byte-identical behavior to before this round (exact-dict
   equality against pre-hook `enter_side`/`verify_real_entry` output).
2. Pure observation hook on `enter_side` — before/after log captured correctly,
   result unchanged.
3. Full bypass hook — hook never calls `call_original`; confirmed the real `place_leg`
   never ran (`paper_orders` stayed empty) and the hook's substituted result was
   returned.
4. Arg-mutation hook — swapped `side["legs"]["hedge"]["tsym"]` before calling
   `call_original`; confirmed the swapped tsym is what actually reached `place_leg`.

**Not built, and worth flagging for whoever wires a real hook in later**: if a hook
bypasses `enter_side` (case 3 above) to intentionally skip an entry, its return value's
`"stage"` needs to be something the *existing* caller code in `hydrogen_ic_pilot_orbiter.py`/
`proton_live.py` interprets sanely — those callers check `stage.startswith("complete")`
and treat anything else as a failure, which can trip stranded-leg alerting meant for
real failures, not intentional skips. Not a problem today (nothing calls a bypass hook
yet), but a real design constraint for whoever builds the first one.

## Design decisions worth remembering

- **Instances are cheap, never persisted.** Each tier is a one-shot cron script;
  state lives in JSON on disk, not in a long-lived object. A `Trader` instance is
  built fresh per call (or per tick), not held across ticks.
- **Broker as constructor arg, not global.** `ProtonTrader.BROKER = "SHOONYA"` is a
  static default because Proton hardcodes Shoonya everywhere. `HydrogenTrader` has
  no static default — its broker is env-selected per run (`HYDROGEN_BROKER`,
  default `FLATTRADE`) and passed in explicitly at construction.
- **`FuturesTrader` is a placeholder, not a real implementation.** Built only to
  establish the sibling slot next to `OptionsTrader` — no methods, because there's
  no futures tier yet to derive real requirements from. Fleshing it out before a
  futures tier exists would be guessing at an interface with no real caller to
  validate it against.
- **Instrument/exchange/timeframe overrides live outside this file, for now.**
  Each tier's own module (`hydrogen_ic_pilot_orbiter.py`, `proton_live.py`)
  already owns instrument selection and expiry-cadence logic. This hierarchy only
  covers order *execution*. Pulling instrument/timeframe config into the class
  hierarchy itself is a plausible next step but not done yet — no second
  instrument type exists to prove the abstraction against.

## Migration order

Hydrogen → Proton → Neutron, same order as the earlier flat-function migration.
Neutron was real live money and stayed on its own code until the other two were
verified live-cron-safe on the new class hierarchy — migrated last, 2026-08-07,
after both proved solid. `_roll_leg_live` (Neutron's only tier-specific real-order
function) was NOT migrated — kept local, see the method-reuse table above.
