# elements.py Hook Points — contract doc for an AI/agent attaching hooks

Companion to `docs/ELEMENTS_OOP_ARCHITECTURE.md` (the class hierarchy itself).
This doc is about the **13 hook points** every `Trader` class exposes — what
they are, when to use which, and the governance line on what an AI is and
isn't allowed to do through them.

**This doc is prose/judgment only, not the method list.** For the current,
guaranteed-accurate list of hookable methods (names/params/one-line purpose),
call `elements.describe_hooks()` — it introspects the actual
`@hookable`-decorated methods, so it can't drift out of sync the way a
hand-written table here could (that's exactly what happened to
`ELEMENTS_OOP_ARCHITECTURE.md`'s Neutron section before it was caught
2026-08-07 — a hand-maintained doc silently went stale against the code).

```python
import elements
for h in elements.describe_hooks():
    print(h["owner_class"], h["method"], h["params"], "-", h["doc"])
```

## The mechanism

Every `Trader.__init__` takes `hooks: HookRegistry | None`. A `HookRegistry`
is a per-instance `{method_name: callable}` map — nothing stops sharing one
`HookRegistry` across multiple Traders, but the default is one per instance
(a bad hook on a shared registry silently changes every tier at once; a
per-instance one contains the blast radius).

A hook function's signature is fixed, same for every method:

```python
def my_hook(trader, method_name: str, args: tuple, kwargs: dict, call_original) -> Any:
    ...
    return call_original(*args, **kwargs)   # or don't — see governance below
```

- `trader` — the Trader instance the call is happening on.
- `method_name` — which of the 13 hook points fired (useful if one hook
  function is attached to several methods).
- `args`/`kwargs` — exactly what the caller passed, positional args matching
  `describe_hooks()`'s `params` list for that method (minus `self`).
- `call_original(*args, **kwargs)` — invokes the REAL method. A hook that
  never calls this has fully replaced that call for this one invocation.

Attaching one:

```python
from elements import HookRegistry, TraderFactory

hooks = HookRegistry()
hooks.set("enter_side", my_hook)

trader = TraderFactory.create(
    api, product_type="NRML", cadence="MONTHLY", strike_method="WING_COUNT",
    broker="FLATTRADE", hooks=hooks,
)
```

Zero hooks are attached anywhere in production today (`hooks=None` default
everywhere) — this is scaffolding, not a deployed feature.

## Governance — what an AI is actually allowed to do here

Per [[feedback_risk_agent_stays_llm]] / [[feedback_trading_collaboration_mode]]
(evergreen rules, not specific to this file): an LLM stays **read-only on
risk** — advisory, not an autonomous actor on real order placement or exits.
That rule doesn't get weaker just because a technical mechanism (`call_original`
skipping) makes an override possible. Three tiers, by what the method does:

| Tier | Methods | An AI may... |
|---|---|---|
| **Read-only queries** | `check_account_margin`, `verify_positions`, `verify_real_entry` | Instrument freely. Override only for offline/paper simulation (never against a live-mode Trader) — even a "safe" read can mask a real problem if faked. |
| **Order-mutating** | `place_leg`, `place_resting_sl`, `cancel_order`, `cancel_resting_sl`, `confirm_fill`, `replace_resting_sl_order`, `replace_resting_sl`, `roll_leg` | Instrument (log) and diagnose (alert on divergence) freely. **Never override autonomously** — these move or protect real money. A case-by-case, explicitly-authorized override (e.g. a supervised shadow-mode experiment) is a conversation with the user first, not something to wire in on your own judgment. |
| **Entry/exit sequencing** | `enter_side`, `exit_side` | Same as order-mutating, but higher stakes — these ARE the trade. Instrumentation/diagnosis only. |

## Why you'd hook each one (the part `describe_hooks()` can't tell you)

| Method | Owner | Use it for |
|---|---|---|
| `verify_real_entry` / `verify_positions` | OptionsTrader / GenericTrader | Diagnosis: catch a naked-leg mismatch or phantom fill (the exact bug class the 2026-08-06/07 NEUTRON+ incident was) with richer, earlier alerting than the stage string alone gives today. |
| `enter_side` / `exit_side` | OptionsTrader | Instrumentation: structured per-leg timing/latency logging without editing `monthly_ic_pilot_orbiter.py` / `hydrogen_ic_pilot_orbiter.py` / `proton_live.py` directly. |
| `replace_resting_sl` / `replace_resting_sl_order` | OptionsTrader / GenericTrader | Diagnosis: alert when the broker-side resting SL drifts from what an LLM/alternate formula would have set — observation only, `call_original` always runs. |
| `check_account_margin` | GenericTrader | The one genuinely safe override target: inject a synthetic ceiling for margin-stress dry-runs (`mode="PAPER"` Trader) without a real broker round-trip. |
| `place_leg` / `place_resting_sl` / `cancel_order` / `cancel_resting_sl` / `confirm_fill` | GenericTrader | Low-level instrumentation (per-order latency, retry counting) — usually `enter_side`/`exit_side`-level hooks are the more useful granularity, these are for debugging one specific primitive. |
| `roll_leg` | OptionsTrader | Not worth hooking yet — unused placeholder, no tier calls it (Neutron's real roll logic stays local to `monthly_ic_pilot_orbiter.py`, see `ELEMENTS_OOP_ARCHITECTURE.md`'s method-reuse table). |

## Worked examples

**Instrumentation** (safe — logs, never alters behavior):

```python
def log_every_call(trader, method_name, args, kwargs, call_original):
    result = call_original(*args, **kwargs)
    LOG({"hook": method_name, "args": args, "result": result})
    return result

hooks.set("enter_side", log_every_call)
hooks.set("exit_side", log_every_call)
```

**Diagnosis** (safe — compares/alerts, never alters behavior — `call_original`
always runs, unconditionally):

```python
def diagnose_sl_drift(trader, method_name, args, kwargs, call_original):
    side, qty, new_trigger, remarks_prefix = args
    predicted = llm_predict_sl(side)          # read-only, advisory
    if abs(predicted - new_trigger) > 5.0:
        alert_telegram(f"SL diverges: broker={new_trigger} llm={predicted}")
    return call_original(*args, **kwargs)

hooks.set("replace_resting_sl", diagnose_sl_drift)
```

**Override** (real money — only on `check_account_margin`, and only against a
`mode="PAPER"` Trader; the pattern below is what "override" looks like
mechanically, not a license to point it at an order-mutating method):

```python
def synthetic_margin_ceiling(trader, method_name, args, kwargs, call_original):
    return (True, 50_000.0, 50_000.0)   # never calls call_original — full replace

hooks.set("check_account_margin", synthetic_margin_ceiling)
```
