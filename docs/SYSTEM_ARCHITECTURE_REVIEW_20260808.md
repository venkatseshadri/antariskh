# Trading System Architecture Review — Atom, Proton, Neutron, Hydrogen

**Date:** 2026-08-08
**Purpose:** Full architecture reference for external review — extensibility assessment and enhancement planning.
**Repos covered:** `/home/trading_ceo/projects/antariksh` (Proton, Neutron, Hydrogen, Penguin, HALOGEN) and `/home/trading_ceo/projects/atom` (Atom, shared ORBITER gate logic).

This document distinguishes **what the code actually does** from **what docstrings/comments claim it does** throughout — several real gaps between the two were found during this review and are called out explicitly rather than smoothed over, since that's exactly the kind of thing an enhancement review needs to know about.

---

## 1. System map

Four sibling trading systems, all NIFTY/SENSEX options iron-condor/iron-fly strategies (Atom also trades MCX commodity futures intraday):

| System | Repo | Strategy | Cadence | Broker (today) | Live status |
|---|---|---|---|---|---|
| **Atom (Atom+)** | `atom/` | Intraday iron-condor/fly, ORBITER-gated | Every 1 min, 9:15–15:30 | Shoonya (hardcoded) | **Paper only** — cron currently disabled, entrypoint never receives a broker session (§9.5) |
| **Atom-MCX** | `atom/` | Intraday MCX futures directional | Every 1 min, gated on NIFTY/SENSEX capital flatness, not clock | n/a (futures) | Paper only, same as above |
| **Proton / Proton+** | `antariksh/` | Weekly NIFTY/SENSEX iron condor, Friday-anchored | Every 15 min, 9:15–15:30 | Shoonya (Proton+) | **Proton+ is scheduled live** (real-money history 2026-07-17→07-20, currently paper); base Proton dormant, not scheduled |
| **Hydrogen (Hydrogen+)** | `antariksh/` | Next-week NIFTY+SENSEX iron condor | Every 15 min | Env-selected, default Flattrade | Paper, scheduled |
| **Neutron (Neutron+)** | `antariksh/` | Monthly NIFTY+SENSEX iron condor | Every 15 min | Env-selected (NIFTY live entry uses Shoonya) | **NIFTY is LIVE real money** (since 2026-07-29); SENSEX paper |

All four share:
- One class hierarchy (`elements.py`, §2) for order placement/broker abstraction.
- One market-data pipeline ("Penguin", §5).
- One shared gate-logic implementation ("ORBITER", §7) for entry/exit decisions — though **not** one shared set of threshold values (§7.5 flags this precisely).
- As of today, one generic cron dispatcher ("HALOGEN", §6) for 7 of the paper-mode tier variants.

---

## 2. Class architecture — `elements.py`

Two parallel hierarchies live in `antariksh/elements.py` (and `atom/src/atom/elements.py`, which imports and extends it cross-repo): a **Broker abstraction** (3-layer, wraps the actual API calls) and a **Trader hierarchy** (order-placement primitives + strategy-specific behavior).

### 2.1 Broker abstraction (3 layers)

```
Layer 1 — Generic broker interface       Broker(ABC)                    elements.py:172
Layer 2 — Per-broker wrapper             ShoonyaBroker / FlattradeBroker elements.py:215/234
Layer 3 — Real API call                  monthly_ic_pilot.py functions  (place_leg, cancel_order, etc.)
                                          → self.api.place_order(...)   (actual NorenApiPy/Shoonya SDK call)
```

- `Broker(ABC)` declares 5 abstract methods: `place_leg`, `place_resting_sl`, `cancel_order`, `cancel_resting_sl`, `check_margin`.
- `ShoonyaBroker`/`FlattradeBroker` both wrap the *same* underlying Noren-API functions (Shoonya and Flattrade are white-labeled from the same API, identical method signatures) — this is a **pure refactor making an existing implicit seam explicit**, not a reimplementation; both are currently behaviorally identical, ready to diverge once a real difference is found.
- `create_broker(name, api)` (elements.py:256) is a registry-by-name factory: `_BROKER_REGISTRY = {"SHOONYA": ShoonyaBroker, "FLATTRADE": FlattradeBroker}`. Callers never import a concrete broker class directly.
- **Dynamic instantiation confirmed**: `GenericTrader.__init__` resolves `self.broker` (a string) from a constructor param or class default, then does `self.broker_impl = create_broker(self.broker, api)` — broker selection flows through config/env at runtime, not a hardcoded class reference.
- **Where the broker *name* itself still comes from**: for Hydrogen/Neutron, an env var (`HYDROGEN_BROKER`, `NEUTRON_BROKER`, default `FLATTRADE`) set in the cron wrapper — genuinely config-driven. For **Proton and Atom, the broker name is a hardcoded class attribute** (`ProtonTrader.BROKER = "SHOONYA"`, `AtomTrader.BROKER = "SHOONYA"`) with no env-var override path at all. **Flagged as an open item, not yet built** (see §10).
- Dynamic cross-broker failover (splitting a hedge across two live broker accounts if one is down) was explicitly discussed and **deliberately deferred by Board decision (2026-08-08)** — described in `Broker`'s own docstring as a real operational/risk tradeoff needing its own decision, not just an engineering one.

### 2.2 Trader hierarchy

```
GenericTrader                        (broker-agnostic order primitives; elements.py:267)
 └─ DerivativesTrader                 elements.py:440
     └─ OptionsTrader                 elements.py:472
         └─ OvernightOptionsTrader    elements.py:742
             ├─ HydrogenTrader        elements.py:781   BROKER = env-selected, default FLATTRADE
             ├─ ProtonTrader          elements.py:806   BROKER = "SHOONYA" (hardcoded)
             └─ NeutronTrader         elements.py:832   BROKER = env-selected, default FLATTRADE
         └─ IntradayOptionsTrader     elements.py:758
             └─ AtomTrader            atom/src/atom/elements.py:89   BROKER = "SHOONYA" (hardcoded)
     └─ FuturesTrader                 elements.py:728
```

- `TraderFactory` (elements.py:858) is a second registry-by-name factory (`_REGISTERED` dict), same pattern as `create_broker`.
- `AtomTrader` genuinely subclasses `IntradayOptionsTrader` **across the repo boundary** — `atom/src/atom/elements.py` does `sys.path.insert(0, ".../antariksh")` then `from elements import IntradayOptionsTrader, HookRegistry, hookable`. This is real, deliberate coupling (explicitly documented as "accepted tradeoff," 2026-08-08): a breaking change to `antariksh/elements.py`'s `OptionsTrader` can break ATOM's import.
- **Adding a 5th tier is NOT a single-registry-entry change** — real hidden coupling exists beyond `TraderFactory`:
  - `feed.py` does a dynamic `getattr(elements_module, "NeutronTrader")` lookup and **hardcodes `broker="SHOONYA"`** regardless of the tier's actual broker, inside its SL-fired WS handler.
  - `feed.py`'s `_write_reactively_closed_marker` has an explicit `if tier == "NEUTRON": ... elif tier == "PROTON": ... else: log.warning(...)` — a new tier's state-file shape must be hand-added as a new branch or the reactive-close marker silently no-ops.
  - WATCHER's `SYSTEMS` dict (§9 below) and several hardcoded per-system loops in `llm_validator.py` would also need code changes.
- **Adding a 3rd broker is close to genuinely one entry point**: new `Broker` subclass + one `_BROKER_REGISTRY` entry. `grep` confirms `ShoonyaBroker`/`FlattradeBroker` are referenced only inside `elements.py` — no hidden coupling for the abstraction itself (the env-var broker-selection strings elsewhere are pre-existing, not new coupling caused by the factory).

### 2.3 Hook points (`HookRegistry` / `@hookable`)

- `HookRegistry` (elements.py:79) is a plain per-instance `dict`: `.set(method_name, hook_fn)`, `.get(method_name)`, `.clear(method_name)`. No event-name system, no class-level/global registry — sharing across traders is opt-in only (pass the same `HookRegistry` instance to multiple constructors).
- `@hookable` (elements.py:115) wraps a method so at call time it checks `self.hooks.get(name)`; if set, the hook function `(self, name, args, kwargs, call_original)` runs instead of/around the real method — full override, wrap, or pure observation, hook's choice.
- **13 hookable methods** across `GenericTrader`/`OptionsTrader` (place_leg, place_resting_sl, cancel_order, cancel_resting_sl, confirm_fill, check_account_margin, verify_positions, replace_resting_sl_order, verify_real_entry, enter_side, exit_side, replace_resting_sl, roll_leg), plus **11 more** in `AtomTrader` (overrides + 6 new: reserve_span_margin, sync_exit, close_hedge_leg, escalate_hedge_close, finalize_hedge_close, step_tsl).
- A parallel mechanism, `@hookable_indicator` + module-level `INDICATOR_HOOKS = HookRegistry()`, exists in `atom/src/atom/phase1.py` for the 7 regime-vote functions (trend/momentum/price_action/structure/sentiment/participation/volatility) — same pattern, function-level instead of method-level.
- **Both mechanisms are fully wired end-to-end (constructor → registry → decorator interception) but have zero real hooks registered anywhere in production code today.** Every `hooks=` parameter in live entrypoints (`monthly_ic_pilot_orbiter.py`, `proton_live.py`, `hydrogen_ic_pilot_orbiter.py`, `TraderFactory.create`, `AtomTrader.__init__`) is only ever called with `hooks=None`, falling back to an empty registry. `.set()` is only ever called in test files (`test_elements.py`, `test_indicator_hooks.py`). This is a genuine, ready-to-use extension point — currently unused, not currently broken.
- A related, explicitly-dead extension point: `enrichers/lib/indicator_plugins.py`'s `_REGISTRY = {}` for custom indicator plugins — its own docstring says it "changes nothing for the live/cron-driven enricher processes today."

---

## 3. Penguin — the shared market-data pipeline (`antariksh/feed.py`)

**Correcting a stale assumption**: `feed.py`'s own module docstring describes a Redis-based publish path (`LPUSH feed:{instrument}`) — this is **aspirational/stale documentation**. Redis was **deliberately purged** from this pipeline on 2026-06-11 (commits `37b7e24`, `a41700f`). The `consumer-{nifty,sensex,mcx}` systemd units are still enabled and scheduled but are zombies — connecting to Redis successfully and reading nothing (frozen bar counts, unchanging checkpoints since the purge date).

**Actual live pipeline today**:
```
Shoonya WebSocket (feed.py, one process, one session)
   → normalize() / bucket_minute()
   → flat-file log: data/live/{instrument}_1min.log
   → direct SQLite write: capture_{instrument}.sqlite (market_data, option_prices tables)
   → instrument_enricher.py tails the flat-file log
   → SQLite write: market_data_enriched, market_data_multitf tables (same file)
```
- `capture_orders.sqlite` (a separate file, same directory) holds `order_updates` — broker order-status events, written by `feed.py`'s order-update callback. Not the same schema/data as the price-bar files.
- **`AtomTrader`'s `PenguinReader`** (`atom/src/atom/penguin.py`) is the one existing consumer that reads this SQLite output read-only (`sqlite3.connect("file:...?mode=ro")`) — no fallback logic by design, deliberately narrow. This is a template other tiers could adopt for reading shared ticks instead of calling the broker API directly per-cycle, though none currently do (Neutron/Proton/Hydrogen still call `api.get_quotes()` live per order-placement cycle).
- Multiple ZeroMQ pub/sub proposals were discussed this session as a possible future replacement for the dead-Redis idea (data-read only, not triggering) — **not built**, flagged as a follow-on if faster shared tick access is ever needed. Considered and explicitly rejected: moving cron-dispatch triggering logic into Penguin's own tick callback — would couple tier-dispatch reliability to Penguin's own uptime (real incident history: WS disconnects, an enricher-lock bug documented in `docs/PENGUIN_ENRICHER_LOCK_FIX.md`), the same blast-radius risk already avoided by keeping tier logic out of Penguin's process.

---

## 4. Indicators (`market_data_enriched` table)

`antariksh/config/sqlite_schema.py`'s `market_data_enriched` table has **104 columns**. Grouped:

- **Trend**: `ema_5/20/50`, `supertrend_value/direction`, `adx`, `ema20_slope`, multi-timeframe SuperTrend (`st_5min_*`, `st_15min_*`, `st_consensus`)
- **Momentum**: `rsi`
- **Volatility**: `atr`, `bb_pct_b`, `bb_width`, IV family (`iv_current`, `iv_52w_high/low`, `iv_rank`, `iv_regime`, `iv_short/long/slope`), realized vol (`hv_20`, `hv_60`), `india_vix`
- **Structure/price-action**: pivots (`pivot_pp`, `r1-3`, `s1-3`), CPR (`cpr_tc/bc/width`), Fibonacci levels, opening range, gap/prior-day stats, SMC structure (order blocks, fair-value gaps, swing highs/lows, liquidity sweeps), pivot clusters
- **Options/sentiment**: greeks (`agg_delta/gamma/vega/theta`, `wings_delta`, `body_delta`), PCR (`pcr_total`, `pcr_atm`), OI structure (`max_pain_strike`, `call/put_oi_concentration`, `oi_skew`)
- **Session state**: `session_phase`, distance-to-pivot/support/resistance percentages

**What's actually live vs. dead/placeholder** (from direct code inspection, not schema alone):
- `data_source`, `buffer_bars` — schema columns, never written by the INSERT list, permanently NULL/default.
- `iv_short`, `iv_long`, `iv_slope` — **real bug**: `compute_iv_term_structure` is imported but never called; these 3 columns are hardcoded to `None` and always NULL in the live table.
- `plugin_indicators` — the documented-dead extension point mentioned in §2.3, empty registry.
- **Broker-gated cluster** (IV rank/regime, all greeks, PCR/OI, VIX, futures) only computes `if self.broker and self.broker.connected` — NULL for the entire row on any day the broker session fails to establish, with no separate alert beyond a log line.
- **Always-computed regardless of broker health**: pivots, fibs, SMC structure, multi-timeframe SuperTrend, historical volatility, session metrics, pivot clusters, and the core ADX/ATR/RSI/EMA/VWAP/BB set — these are genuine, real implementations (no stub markers found).

---

## 5. Regime classification — two independent, differently-thresholded systems

**These are not the same thing and should not be conflated during review:**

1. **`classify_regime()`** (`atom/src/atom/phase1.py`) — a 7-family consensus vote (trend, momentum, price-action, structure, sentiment, participation, volatility-as-confidence), ADX-strength ramped to a cap of 40 (smooth, no cliff), producing `TREND_UP`/`TREND_DOWN`/`SIDEWAYS` with a probability split. **This is computed every cycle but does not gate ORBITER entries** — it's informational/logging only on the live path.
2. **ORBITER Gate 1** (`atom/src/atom/orbiter.py`) — a binary ADX≤25-AND-CPR-wide filter (hard cliff, not a ramp). **This is what actually gates every live ORBITER entry** across all 4 systems (shared implementation, imported cross-repo into `antariksh/orbiter_monthly.py`/`orbiter_weekly.py`).

`orbiter.py`'s own docstring is explicit about the divergence: its directional-bias logic "uses VWAP vs spot... simpler than 7-family vote, per ORBITER docs which only gate via ADX/CPR, not a consensus model."

---

## 6. ORBITER — the shared entry/exit gate logic

Canonical implementation: `atom/src/atom/orbiter.py` (imported cross-repo by `antariksh/orbiter_monthly.py` and `orbiter_weekly.py` — one shared implementation, not 3 hand-forked copies, centralized 2026-07-19).

### 6.1 Sequencing (`orbiter_decide`)
```
1. Not FLAT, no open spreads → SKIP
2. Past EOD cutoff (15:00) → STAND_DOWN
3. Gate 1 (Regime): ADX ≤ 25 AND CPR wide → PASS, else BLOCKED
     → Tiger-override: if blocked, PASS anyway (Iron-Fly only) if ADX < 40 and time ≥ 10:00
     → still blocked after override → STAND_DOWN (nothing downstream can reopen this)
4. Consolidation check (1 open spread + trigger) → MORPH_ADD, returned immediately, before Gate 2/3
5. Gate 2 (Map): strike anchoring via VWAP-vs-spot direction + Bollinger Band / Max-Pain-biased strikes
     → tiger-override path bypasses Gate 3 entirely (OPEN_IRON_FLY returned immediately)
6. Gate 3 (Engine): PCR-divergence abort check → STAND_DOWN if extreme
7. Else → OPEN
```

### 6.2 Take-profit — 5-point priority array (first trigger wins)
1. **Statistical Stretch**: spot ≥/≤ VWAP ± 2.5σ
2. **IV Crush**: ≥55% of net credit captured in <25% of elapsed session time
3. **PCR Divergence**: exits a profitable position on extreme PCR (0.75/1.25 bull/bear)
4. **Standard Decay**: ≥80% of max theoretical decay achieved
5. **EOD Hard Stop**: 15:00 cutoff, lowest priority, evaluated last

### 6.3 Trailing stop-loss
- Initial SL = entry + 1.5×ATR(3min), falls back to entry×1.35 if ATR unavailable.
- Ratchet: every 25% premium drop → lower SL by 0.5×ATR, never moves up, floored at short-entry LTP.
- Catastrophe stop: hard exchange-side SL-M at 50% above the dynamic SL — a VPS/network-failure failsafe.

### 6.4 Strike construction — per-tier differences

Two separate ports of `gate2_strikes` exist in `antariksh/`, plus the canonical `atom/orbiter.py` version — **not identical**:
- `orbiter_weekly.py` — no `step` parameter, hardcoded `STRIKE_GAP=50` (NIFTY-only assumption baked in structurally).
- `orbiter_monthly.py` — has `step`, plus a **forward-looking sigma-anchor** (spot ± σ√T × multiplier, targeting ~1-SD forward move — added 2026-08-03 to fix Bollinger Bands trailing-20-day width being roughly half NEUTRON+'s actual 27-30 day forward move) and a **100-strike liquidity snap** (NEUTRON+-only, avoids landing on a zero-OI 50-ending strike next to liquid 100-ending neighbors).

**A live discrepancy worth a reviewer's attention**: `proton_live.py`'s actual live entrypoint (`_try_enter_orbiter`) uses `orbiter_weekly.gate2_strikes` — the no-`step`-parameter, hardcoded-50 version — for **both NIFTY and SENSEX**, despite the module's own top-of-file docstring describing a different, delta-selected strike method as canonical (that method, `_try_enter`, is only reachable when `use_orbiter=False`, which the live CLI entrypoint never sets). If a SENSEX Proton+ cycle reaches this path, strikes would compute on a 50-point grid instead of SENSEX's real 100-point grid. Worth checking recent SENSEX Proton+ logs to confirm whether this has actually fired.

### 6.5 Threshold values are NOT centrally configurable — three independent copies

This is more significant than a single dead-config bug: **three separate hardcoded threshold dicts exist**, not one shared config feeding three tiers:
- `atom/src/atom/config.py`'s `DEFAULTS` dict — feeds `atom.orbiter.ORBITER_CFG` at import time. `atom.conf`'s `orbiter.*` keys are **dead** — self-documented in both files, confirmed by code trace: `orbiter.py` never calls `config.load_config()`.
- `antariksh/orbiter_monthly.py:38-74` — its own separate hardcoded `ORBITER_CFG` dict (imports only the gate *functions* from `atom.orbiter`, not its config).
- `antariksh/orbiter_weekly.py:45-67` — a third, independently-maintained dict, already showing copy-drift (differing comment text from the monthly version on the same key).

**Changing one gate threshold for all 4 systems today requires 3 separate code edits** (`config.py` DEFAULTS + both antariksh files), with real risk of a 4th silent drift each time. There is no config file that reaches all three.

A second, separately-discovered divergence: `atom.conf`'s `strategy.wing.strikes=2` (a documented Board-approved live bug fix, 2026-07-16, narrowing tiger-override hedge legs to stay within SENSEX's live tick-subscription range) is **not actually live** — `config.py`'s `DEFAULTS` still hardcodes `4`, and the live call path reads `DEFAULTS` directly, not `atom.conf`. Similarly `strategy.lot.size` diverges (`atom.conf`: 75, `DEFAULTS`: 65, the latter documented as broker-verified/authoritative). Both are the same class of bug as the ORBITER dead-config finding and worth flagging together.

---

## 7. Atom (intraday engine) — architecture detail

### 7.1 One cron tick, end to end (`run_live_once.py`)
1. Pick index (NIFTY Fri/Mon/Tue, SENSEX Wed/Thu, or `--index` override).
2. Wire `PenguinReader` + `InstrumentMaster` (fresh broker contract master read every cycle).
3. **Config freeze (Module 16)**: seals the day's config once, idempotently, so it can't silently change mid-day across ticks — a real fix for a documented prior bug. Freeze/rollback failure → the tick aborts, no trade attempted.
4. Open per-index `AtomState`/`AuditTrail` SQLite files.
5. Dispatch to `runner.run_once_morph()` — the actual live FSM (see 7.2). The older single-position `run_once()` legacy branch is dead code on the live cron path.
6. Every branch logs one JSON line to `logs/atom_decision_ledger.jsonl`.

### 7.2 Phase machine (`phase1.py`)
- FLAT (0 open spreads) → ORBITER `orbiter_decide` (Gate1→Gate2→Gate3, §6.1) → OPEN / OPEN_IRON_FLY / STAND_DOWN.
- 1 open spread → consolidation check → MORPH_ADD (upgrade to Iron Fly) or HOLD.
- 2 open spreads (Iron Fly) → always HOLD; no further dynamic-legging logic is invoked on the live path (documented Phase-3 concepts like `FREE_RUNNER`/`KILL` actions exist as declared enum values but have no live caller).
- Exit check always runs **before** any new-entry decision, every cycle — "a stuck position must close before we ever ask 'should we open'."
- **The classic 7-family-vote `decide()`/`check_exit()` functions are dead code on the live path** (`run_live_once.py` always passes `use_orbiter=True`) — `classify_regime()` still runs every cycle for the printed narration/logging, but the actual OPEN/STAND_DOWN decision ignores it entirely (§5).

### 7.3 ATOM-Lights (`lights.py`) — a documented-but-unused second signal layer
A 6-timeframe candle-color (GREEN/RED/AMBER) shadow-entry layer, explicitly framed as "a second layer on top of the 7-family regime." **Never called on the live cron path** — only the dead legacy `run_once()` branch calls it. `AtomState` has a dedicated `lights_shadow` table that the live path never writes to, despite the module's docs framing it as an always-on shadow signal for research.

### 7.4 MCX — a structurally separate pipeline, not a variant config
- Different instrument master (CSV-based `MCXInstrumentMaster` vs. DuckDB `scrip_master`), futures-only.
- Own selector (`mcx_selector`), own FSM (`mcx_phase.py`, FLAT→POSITION→FLAT only, no morph/legging), own SL/TP/TSL logic — does **not** use `orbiter.py` at all. Only shares `classify_regime()` for a regime tag.
- Real entry gate is **not** a wall-clock window — it's `nifty_sensex_is_flat(atom_state)`, reading the shared NIFTY/SENSEX `AtomState` (read-only) for capital availability. The only hard clock bound is the late side (23:20, ten minutes before MCX close). The wide crontab window (15:00–23:59) is deliberately looser than the real gate, which is the capital check.

### 7.5 Broker session — paper-only by deliberate design
- ATOM has no broker login of its own on the live cron path (Board decision: an independent Shoonya login risks kicking Penguin's live-feed WS session, which allows only one active session per app).
- `broker_session.load_live_api()` exists (REST-only, reuses Penguin's `cred.yml`, never opens a WS) but is **only ever called from manual canary/daemon scripts** (`live_canary_test.py`, `live_tsl_daemon.py`) — never from `run_live_once.py`/`run_mcx_once.py`, which never pass an `api=` object into the runner at all.
- **As of this review, the Atom/Atom-MCX crontab entries are commented out entirely** and their wrapper scripts renamed `.retired` — no scheduled tick is currently firing. The live-order-placement code path (`_open_live_leg`, `live_lifecycle.py`) is fully built and unit-tested, but reachable only manually today. (A stale comment inside `atom_state.py` claims "no live-order code exists here yet" — inaccurate; flagged as a doc-cleanup item.)

### 7.6 State + audit — the self-healing mechanism
`AtomState` (per-index SQLite: `atom_state` FSM cursor, `paper_trades` open-position rows, `lights_shadow`, `broker_limits`, `applied_fills`, `eod_finalizations`) is what lets a fully stateless one-shot cron tick "remember" an open position — every tick reloads everything fresh from these tables; nothing is held in process memory between ticks. FSM-cursor updates and position-row writes are wrapped in one transaction (fixing a documented prior crash-window bug that could leave the FSM state and the position table out of sync). `AuditTrail` is a hash-chained decision log (`decision_trace` table, SHA-256 chained, tamper-evident via `verify_integrity()`).

---

## 8. HALOGEN — the generic cron dispatcher (built 2026-08-08)

Built this session to eliminate duplicated shell-wrapper boilerplate across the ~10-15 near-identical `cron/*.sh` files each tier previously hand-rolled (flock/log/lock skeleton, repeated per tier).

**Components**:
- `antariksh/cron/tiers.json` — registry, one entry per tier variant, holding `repo` (antariksh/atom), `enabled` (on/off flag, replaces commenting out crontab lines), `entrypoint`, `args`, `env`, and explicit `log_name`/`lock_name`/`log_subdir` fields (kept explicit rather than derived, since existing log filenames are load-bearing — `validator_feed_sync.py` glob-matches one exactly, `LOG_FILE_REFERENCE.md` documents others).
- `antariksh/cron/run_tier.sh` — one generic dispatcher script, invoked as `run_tier.sh <tier_name>`: looks up the registry, checks `enabled`, resolves paths, applies the same `flock -n` skip-tick-not-queue guard every prior wrapper used, execs the tier's Python entrypoint with its configured args/env.
- Composes with, does not replace, the pre-existing `cron_notify_wrapper.sh` (throttled Telegram failure alerts, 1/30min per job).

**Design decisions made explicitly, not defaults**:
- Kept today's one-shot-per-cron-tick model — no persistent daemon per tier (considered and rejected).
- No coupling of tier logic into Penguin's process (considered and rejected — blast-radius risk).
- Cron remains the trigger (an OS-level primitive), not a Penguin-embedded spawn-timer (considered and rejected — would couple tier-dispatch reliability to Penguin's own uptime).
- Enable/disable lives in the registry JSON (git-blameable), not a separate touch-file — considered and rejected as a second, driftable source of truth. Deferred: an emergency `.PAUSE` touch-file specifically for the eventual live-money (Neutron+/Proton+) migration.

**Rollout status**: Cut 1 covers 7 paper-mode tier variants (`atom_paper`, `atom_mcx`, `hydrogen_ic_pilot_orbiter_{nifty,sensex}`, `weekly_ic_pilot`, `weekly_ic_pilot_orbiter`, `monthly_ic_pilot`) — statically and mechanically verified (flock contention, unknown-tier, disabled-tier all confirmed correct), crontab cutover applied 2026-08-08 (market closed, zero live-tick risk in the window). Old bespoke wrappers renamed `.retired`, not deleted — instant rollback via a saved pre-cutover crontab snapshot. **Neutron+ (live, real money) and Proton+ (recent live-money history) are deliberately excluded from cut 1** and remain on their original bespoke wrappers, to be migrated later, deliberately, after the paper-tier shadow-run proves clean.

---

## 9. WATCHER — cross-system validator (`/home/algo_validator/llm_validator.py`)

Not part of the 4 trading systems themselves, but the monitoring layer over all of them — relevant to any review of "what catches a bug across systems."

3 layers: deterministic checks (instrument whitelist, state-vs-ledger reconciliation for orphan/phantom positions, cross-system strike overlap), DeepSeek semantic analysis (broker-vs-log mismatch, crash detection, structural anomalies — deterministic findings are never fed to the LLM, so it can't soften a hard violation), and passive broker ground truth (reads `capture_orders.sqlite`'s `order_updates`).

**Adding a 5th system is a code change, not a config change**: a `SYSTEMS` dict entry is necessary but not sufficient — several of the most load-bearing checks (ATOM+'s log-format parsing, cross-overlap detection, orbiter-summary collection) are written as explicit per-system-named code blocks/loops, not a data-driven iteration over `SYSTEMS.keys()`.

---

## 10. Open items flagged during this review (candidates for enhancement)

1. **Broker selection hardcoded for Proton/Atom** — `ProtonTrader.BROKER`/`AtomTrader.BROKER` are class-level literals with no config override path, unlike Hydrogen/Neutron's env-var pattern. Would need the Trader classes to read broker from a constructor param instead. Flagged, not yet built (deliberately sequenced after HALOGEN this session).
2. **ORBITER thresholds are triplicated, not centrally configurable** — 3 independent hardcoded dicts (§6.5), with confirmed copy-drift already visible in comment text and at least 2 confirmed live-vs-documented value mismatches (`wing.strikes`, `lot.size`).
3. **Unused extension points, ready to use**: `HookRegistry`/`@hookable` (13+11 methods) and `@hookable_indicator` (7 vote functions) are fully wired end-to-end but have zero real hooks registered in production — a live candidate for actual use (e.g. a custom SL/TP override, an alternate regime vote) rather than new plumbing.
4. **Several "shadow"/"informational" subsystems are computed but don't gate anything on the live path**: `session_lifecycle.py`'s calendar-aware phase/deadline machinery (print-only), ATOM-Lights (never even evaluated on the live cron path despite framing as an always-on shadow signal), `classify_regime()`'s 7-family vote (logged but not decision-driving under ORBITER). Each represents either dead weight to remove or a real signal to wire in — worth an explicit decision either way rather than leaving them ambiguous.
5. **`proton_live.py`'s live SENSEX path may be using a 50-point strike grid** instead of SENSEX's real 100-point grid (§6.4) — worth a direct log check before assuming it's fine.
6. **Adding a 5th tier touches more than `TraderFactory`** — `feed.py`'s hardcoded per-tier branches and WATCHER's `SYSTEMS` dict are real coupling points a genuinely "just configure it" story would need to eliminate.
7. **A handful of stale docstrings/comments** contradict their own module's actual code (`atom_state.py`'s "no live-order path exists" comment; `session.eod.cutoff` default mismatch between classic-path and ORBITER-path functions, currently harmless but a latent 20-minute mismatch if ever triggered) — low-risk cleanup, listed for completeness since a reviewer reading comments-first would be misled by them.

---

*Compiled from direct source inspection (file:line citations verified against the working tree at commit `013e3ac`, 2026-08-08) plus this session's own design/build work on HALOGEN. Not a marketing summary — every "dead"/"unused"/"discrepancy" finding above was confirmed by tracing actual code paths, not inferred from comments alone.*
