"""Shared live-order execution classes for ORBITER v3.0 tiers (NEUTRON+,
HYDROGEN+, PROTON+). Previously each tier kept its own copy of these
functions (monthly_ic_pilot_orbiter.py, hydrogen_ic_pilot_orbiter.py,
proton_live.py) — identical logic, duplicated, meaning a bug fix in one
never reached the others (found live 2026-08-07: NEUTRON+'s SL-replace race
and phantom-entry fixes had no way to reach HYDROGEN+/PROTON+ without a
second manual pass).

OOP hierarchy (2026-08-07, replacing an earlier flat-function version of
this file after user direction — the flat version worked for the current
2-leg-spread tiers but doesn't scale as more instrument types (futures)
and tiers arrive):

    GenericTrader   — broker-agnostic order primitives: place/cancel a leg,
                       place/cancel a resting SL, confirm a fill, check
                       account margin. No spread-shape assumptions.
    OptionsTrader   — adds 2-leg spread (short+hedge) execution: entry,
                       exit, SL-replace, leg-roll, position verify. All
                       current tiers are options tiers.
    FuturesTrader   — sibling of OptionsTrader. Placeholder — no futures
                       tier exists yet, nothing to migrate into it.
    HydrogenTrader / ProtonTrader — per-tier leaves. Override BROKER where
                       it's static (Proton always trades via Shoonya);
                       Hydrogen's broker is env-selected per run, so it's
                       passed explicitly at construction instead.
    NeutronTrader   — migrated 2026-08-07 after Hydrogen/Proton proved the
                       hierarchy solid on real live money for both. Monthly
                       cadence, same WING_COUNT strike method as Hydrogen;
                       broker is env-selected per run (NEUTRON_BROKER,
                       default FLATTRADE), same reasoning as Hydrogen — so
                       it's passed explicitly at construction, no static
                       BROKER default either.

Mode (LIVE/PAPER) is a constructor arg, not hardcoded in the base class —
`GenericTrader.DEFAULT_MODE = "LIVE"` is only the fallback when a caller
passes neither `mode=` nor uses a subclass that overrides it. Every order-
placing primitive checks `self.mode` and short-circuits to a canned
successful result in PAPER mode, never touching `self.api` — this makes
`OptionsTrader`'s own sequencing/fill-check logic (enter_side/exit_side/
replace_resting_sl/verify_real_entry) testable with `api=None`, no broker
connection or hand-rolled fake API needed. `Mock*Trader` subclasses
(`MockOptionsTrader`, `MockHydrogenTrader`, `MockProtonTrader`) just set
`DEFAULT_MODE = "PAPER"` — thin, self-documenting test fixtures; a real
tier class also works identically if constructed with `mode="PAPER"`
explicitly, the Mock classes exist for readability at call sites, not
because they behave differently.

Fixes baked in (2026-08-06/07 incidents, carried over from the flat
version, unchanged):
  - verify_real_entry: retries the position check up to 3x (1s apart)
    before concluding a mismatch — single instant reads caught genuinely
    in-flight fills as false "naked leg" halts.
  - replace_resting_sl: checks the cancel's own result before placing the
    new order (a failed cancel used to still be followed by a new
    placement, risking two live resting SL orders on the same leg at once
    — no OCO on Shoonya options, so both are independently capable of
    firing); retries the placement once immediately if it fails right
    after a successful cancel, instead of leaving the leg unprotected
    until the next tick's separate detection path notices.
"""
import functools
import inspect
import time as _time_module

from monthly_ic_pilot import (
    BUY,
    SELL,
    LiveOrderResult,
    cancel_order as _cancel_order,
    cancel_resting_sl as _cancel_resting_sl,
    check_account_margin as _check_account_margin,
    confirm_shoonya_fill,
    fill_rejected,
    place_leg as _place_leg,
    place_resting_sl as _place_resting_sl,
)


class HookRegistry:
    """No-op by default — externally attachable "around"-style hooks, one
    per method name. Added 2026-08-07 as an extension point for a future
    AI/optimization layer: instrumentation (log every call), diagnosis
    (compare actual vs expected behavior), and full override (skip the real
    implementation, substitute something else) all use the same mechanism —
    a hook is just a callable that receives the real implementation and
    decides whether/how/when to call it.

    A hook for method X is called as
    hook(trader_instance, method_name, args, kwargs, call_original) and
    must return that method's result. call_original(*args, **kwargs) invokes
    the real implementation — a hook that never calls it has fully replaced
    that method's behavior for this one call.

    Per-instance by design (passed to a Trader's constructor), not a global/
    class-level registry — but a HookRegistry is just an object, so nothing
    stops constructing ONE and passing the same instance into every tier's
    Trader if shared/global-like behavior is wanted. That choice is left to
    the caller rather than baked in as a separate global-registry mechanism,
    which would be a bigger blast-radius footgun on a live trading system —
    one misconfigured global hook silently changing every tier at once."""

    def __init__(self):
        self._hooks: dict[str, "callable"] = {}

    def set(self, method_name: str, hook) -> None:
        self._hooks[method_name] = hook

    def clear(self, method_name: str) -> None:
        self._hooks.pop(method_name, None)

    def get(self, method_name: str):
        return self._hooks.get(method_name)


def hookable(method):
    """Decorator marking a Trader method as available for HookRegistry to
    intercept. Zero behavior change when no hook is set for this method
    name (the overwhelmingly common case today — nothing attaches hooks
    yet) — falls straight through to the real implementation.

    Tags the wrapper with `_hookable = True` so `describe_hooks()` below can
    find every hook point by introspection rather than a hand-maintained
    list — a method's hookability can never silently drift out of sync with
    what's actually decorated."""
    name = method.__name__

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        hook = self.hooks.get(name)
        if hook is None:
            return method(self, *args, **kwargs)
        call_original = functools.partial(method, self)
        return hook(self, name, args, kwargs, call_original)

    wrapper._hookable = True
    return wrapper


def describe_hooks() -> list[dict]:
    """The live, always-accurate contract for every hook point in this
    file — introspected from the actual @hookable-decorated methods, not a
    hand-written list that can drift (exactly the kind of drift
    docs/ELEMENTS_OOP_ARCHITECTURE.md had for NeutronTrader before it was
    caught and fixed 2026-08-07). Meant to be called by an agent/LLM before
    attaching a hook, to see current method names/signatures/one-line
    purpose without reading this whole file. Curated why-to-use-this-one
    guidance and worked examples (instrumentation/diagnosis/override, plus
    the read-only-on-risk governance line for order-placing methods) live
    in docs/HOOK_POINTS.md — that doc is prose-only by design and points
    back here for the current method list, rather than duplicating it.

    Each entry: method, owner_class (where it's actually defined — a tier
    subclass inherits it, doesn't redefine it), params (positional args a
    hook function receives via `args`, self/method_name/kwargs/
    call_original excluded since those are the same for every hook), doc
    (first line of the real method's docstring)."""
    out = []
    for cls in (GenericTrader, OptionsTrader, FuturesTrader):
        for name, member in vars(cls).items():
            if not (callable(member) and getattr(member, "_hookable", False)):
                continue
            sig = inspect.signature(member)
            params = [p for p in sig.parameters if p != "self"]
            doc = (inspect.getdoc(member) or "").strip().split("\n")[0]
            out.append({
                "method": name, "owner_class": cls.__name__,
                "params": params, "doc": doc,
            })
    return out


class GenericTrader:
    """Broker-agnostic order primitives. One instance per api session;
    state stays external (JSON dicts), matching the one-shot-cron-tick
    model each tier already runs on — instances are cheap, built fresh
    per call, never persisted across ticks."""

    BROKER: str | None = None  # subclasses may set a static default
    DEFAULT_MODE = "LIVE"  # subclasses (or a Mock* wrapper) may override to "PAPER"

    def __init__(
        self, api, broker: str | None = None, mode: str | None = None,
        hooks: "HookRegistry | None" = None,
    ):
        self.api = api
        self.broker = broker or self.BROKER
        self.mode = mode or self.DEFAULT_MODE
        self._paper_seq = 0
        # Recorded PAPER-mode calls, in order — this is the assertion surface
        # for tests: correct order parameters reached the placement call.
        # What the broker does with them (fills, WS updates, rejections) is
        # out of scope here, covered by Shoonya's/Flattrade's own test suites.
        self.paper_orders: list[dict] = []
        # No-op unless a caller passes one in — see HookRegistry's docstring.
        self.hooks = hooks or HookRegistry()

    def _paper_result(self, tag: str, **params) -> LiveOrderResult:
        self._paper_seq += 1
        self.paper_orders.append({"call": tag, **params})
        return LiveOrderResult(True, f"PAPER_{tag}_{self._paper_seq}", {"paper": True})

    @hookable
    def place_leg(self, action, exchange, tsym, qty, price, remarks, token=None):
        if self.mode == "PAPER":
            return self._paper_result(
                "place_leg", action=action, exchange=exchange, tsym=tsym,
                qty=qty, price=price, remarks=remarks, token=token,
            )
        return _place_leg(self.api, action, exchange, tsym, qty, price, remarks=remarks, token=token)

    @hookable
    def place_resting_sl(self, action, exchange, tsym, qty, trigger, remarks):
        if self.mode == "PAPER":
            return self._paper_result(
                "place_resting_sl", action=action, exchange=exchange, tsym=tsym,
                qty=qty, trigger=trigger, remarks=remarks,
            )
        return _place_resting_sl(self.api, action, exchange, tsym, qty, trigger, remarks=remarks)

    @hookable
    def cancel_order(self, orderno):
        if self.mode == "PAPER":
            return self._paper_result("cancel_order", orderno=orderno)
        return _cancel_order(self.api, orderno)

    @hookable
    def cancel_resting_sl(self, sl_order_ids: dict):
        if self.mode == "PAPER":
            self.paper_orders.append({"call": "cancel_resting_sl", "sl_order_ids": dict(sl_order_ids or {})})
            return {
                name: {"ok": True, "raw": {"paper": True}}
                for name, ordno in (sl_order_ids or {}).items() if ordno
            }
        return _cancel_resting_sl(self.api, sl_order_ids)

    @hookable
    def confirm_fill(self, norenordno):
        if self.mode == "PAPER":
            return {"norenordno": norenordno, "reporttype": "Fill", "status": "COMPLETE"}
        return confirm_shoonya_fill(norenordno, self.broker)

    @hookable
    def check_account_margin(self):
        if self.mode == "PAPER":
            return True, 500000.0, 500000.0
        return _check_account_margin(self.api, self.broker)

    @hookable
    def verify_positions(self, expected: dict) -> dict:
        """Cross-checks the broker's actual position against expected signed
        quantities for one or more tsyms — {tsym: expected_signed_qty},
        positive=long, negative=short. Generic across any instrument or leg
        count (pushed down from OptionsTrader's 2-leg-only verify_real_entry,
        2026-08-07 — the underlying check was never actually spread-specific,
        just implemented as if it were).

        One get_positions() read per attempt, checked against ALL tsyms in
        `expected` at once — not a separate retry loop per tsym, so calling
        this for a 2-leg spread costs exactly the same API calls and worst-case
        wait as the original hardcoded 2-leg version it replaces. Retries up
        to 3x (1s apart) before concluding a mismatch — a single instant read
        can catch a genuinely in-flight fill mid-settle and misreport a real,
        correctly-matched entry as a mismatch (real incident, NEUTRON+
        2026-08-06 10:15)."""
        if self.mode == "PAPER":
            return {"position_ok": True, "qtys": dict(expected), "readable": True}
        qtys = {tsym: 0 for tsym in expected}
        readable = False
        position_ok = False
        for attempt in range(3):
            try:
                positions = self.api.get_positions() or []
                readable = True
            except Exception:
                positions = []
                readable = False
            by_tsym = {p.get("tsym"): p for p in positions}
            qtys = {
                tsym: int(float(by_tsym.get(tsym, {}).get("netqty", 0) or 0))
                for tsym in expected
            }
            position_ok = readable and all(qtys[t] == expected[t] for t in expected)
            if position_ok or attempt == 2:
                break
            _time_module.sleep(1)
        return {"position_ok": position_ok, "qtys": qtys, "readable": readable}

    @hookable
    def replace_resting_sl_order(
        self, old_ordno: str | None, action: str, exchange: str, tsym: str,
        qty: int, new_trigger: float, remarks_prefix: str,
    ) -> dict:
        """Cancel an existing resting SL order (if any) and place a new one
        at `new_trigger`, on ONE order — no spread/side-dict shape assumed.
        Pushed down from OptionsTrader's replace_resting_sl, 2026-08-07 (was
        hardcoded to side["legs"]["short"]/side["sl_order_ids"]["short"], but
        "cancel old SL, place new SL, don't place before checking the
        cancel" has nothing spread-specific about it).

        Two failure modes fixed here (2026-08-07, carried over unchanged):
        (1) if the cancel fails, stop — don't place a new order on top of a
        still-live old one (no OCO on Shoonya options, so a stray fill on
        the stale one after a new one is placed could buy back qty that's
        already been closed by the new SL, opening an accidental naked
        long). (2) if cancel succeeds but placement fails, retry the
        placement once immediately rather than leaving the leg unprotected
        until the next tick's detection path notices."""
        result = {"cancel": None, "replace": None}
        if old_ordno:
            c = self.cancel_order(old_ordno)
            result["cancel"] = {"ok": c.is_api_accepted, "raw": c.raw_json_response}
            if not c.is_api_accepted:
                result["stage"] = "failed_cancel_old_sl"
                return result
        r = self.place_resting_sl(action, exchange, tsym, qty, new_trigger, remarks=f"{remarks_prefix}_SL_replace")
        result["replace"] = {"ok": r.is_api_accepted, "norenordno": r.broker_order_id, "raw": r.raw_json_response}
        if not r.is_api_accepted:
            r2 = self.place_resting_sl(
                action, exchange, tsym, qty, new_trigger, remarks=f"{remarks_prefix}_SL_replace_retry",
            )
            result["replace_retry"] = {"ok": r2.is_api_accepted, "norenordno": r2.broker_order_id, "raw": r2.raw_json_response}
            r = r2 if r2.is_api_accepted else r
        result["new_ordno"] = r.broker_order_id if r.is_api_accepted else None
        result["stage"] = "complete" if r.is_api_accepted else "failed_replace"
        return result


class MockGenericTrader(GenericTrader):
    """GenericTrader forced into PAPER mode — tests the order primitives
    themselves (place_leg/place_resting_sl/cancel_order/cancel_resting_sl/
    confirm_fill/check_account_margin/verify_positions/
    replace_resting_sl_order) in isolation, with no spread-shape or F&O
    assumptions layered on top. api may be None."""
    DEFAULT_MODE = "PAPER"


class DerivativesTrader(GenericTrader):
    """F&O tier of GenericTrader — expiry-bound, margin/leverage-based
    instruments (options AND futures), as opposed to cash/delivery trading
    (equity CNC, crypto spot, etc.), which would be a GenericTrader sibling
    of this class, not built yet.

    No methods of its own yet — it exists to name the real seam: the
    underlying place_leg/place_resting_sl (in monthly_ic_pilot.py, which
    this file imports) hardcode product_type=NRML, which is F&O
    carry-forward, not instrument-agnostic. So GenericTrader today is only
    "generic across F&O tiers," not "generic across asset classes." A real
    cash/crypto tier would need product_type as a parameter rather than
    baked into the primitives GenericTrader currently calls — that
    generalization isn't done, flagged here for when it's actually needed.

    OptionsTrader and FuturesTrader both derive from this rather than
    GenericTrader directly. Nothing shared between them lives here today
    (strike-roll vs contract-month-roll are different enough to need their
    own methods on each subclass) — this class is a placeholder for
    whatever does turn out to be common once FuturesTrader is real."""
    pass


class MockDerivativesTrader(DerivativesTrader):
    """DerivativesTrader forced into PAPER mode. Currently identical test
    surface to MockGenericTrader (DerivativesTrader has no methods of its
    own yet) — exists for structural symmetry and so it's already in place
    once DerivativesTrader gets real methods (e.g. an NRML-aware primitive
    that OptionsTrader/FuturesTrader would both use)."""
    DEFAULT_MODE = "PAPER"


class OptionsTrader(DerivativesTrader):
    """2-leg spread (short+hedge) execution — entry/exit/SL-replace/roll,
    shared across all options tiers (NEUTRON+/HYDROGEN+/PROTON+)."""

    @hookable
    def verify_real_entry(self, legs: dict, qty: int, margin_before: float | None) -> dict:
        """2-leg wrapper over GenericTrader.verify_positions — the actual
        position-matching logic (retry-3x, single get_positions() read per
        attempt) lives there now, generic across any tsym/qty count. This
        method only knows the 2-leg spread SHAPE: hedge is +qty, short is
        -qty, and the result gets relabeled hedge_qty/short_qty to keep this
        method's own external return shape unchanged.

        get_positions() is the account's actual current state — it can't be
        phantom the way a REST accept or a specific order's history lookup
        still can (Shoonya's get_orderbook/get_tradebook/single_order_history
        don't take a date, so this has to happen NOW, not reconstructed
        later). Position match is the hard gate; margin consumption is a
        softer corroborating signal only, logged not blocking.

        PAPER mode short-circuits to a synthetic match — enter_side never
        actually reaches this in PAPER mode anyway (confirm_fill's synthetic
        "Fill" makes ws_confirmed True for both legs), but a caller testing
        this method directly shouldn't need self.api set at all. Kept as an
        explicit early return here (rather than relying on
        verify_positions'/check_account_margin's own PAPER shortcuts) so
        margin_after stays pinned to margin_before exactly as before — those
        two primitives' own PAPER stubs return a fixed 500000.0 instead,
        which would silently change this method's PAPER-mode output."""
        if self.mode == "PAPER":
            return {
                "position_ok": True, "hedge_qty": qty, "short_qty": -qty,
                "expected_qty": qty, "margin_before": margin_before,
                "margin_after": margin_before, "margin_consumed": False,
            }
        hedge_tsym = legs["hedge"]["tsym"]
        short_tsym = legs["short"]["tsym"]
        result = self.verify_positions({hedge_tsym: qty, short_tsym: -qty})

        try:
            _, avail_margin, _ = self.check_account_margin()
        except Exception:
            avail_margin = None
        margin_consumed = (
            margin_before is not None and avail_margin is not None and avail_margin < margin_before
        )
        return {
            "position_ok": result["position_ok"],
            "hedge_qty": result["qtys"][hedge_tsym],
            "short_qty": result["qtys"][short_tsym],
            "expected_qty": qty,
            "margin_before": margin_before,
            "margin_after": avail_margin,
            "margin_consumed": margin_consumed,
        }

    @hookable
    def enter_side(self, side: dict, qty: int, remarks_prefix: str) -> dict:
        """Place one side's directional 2-leg spread for real: hedge BUY first,
        then short SELL, then a resting SL-LMT on the short — never leaves a
        naked short mid-sequence. Resting SL trigger = side['dynamic_sl']."""
        result = {"stage": None, "orders": {}, "sl_orders": {}}
        legs = side["legs"]
        entry_prices = side.get("entry_leg_prices") or {}
        _, margin_before, _ = self.check_account_margin()

        leg = legs["hedge"]
        r = self.place_leg(
            BUY, leg["exchange"], leg["tsym"], qty,
            entry_prices.get("hedge", side["entry_credit"]), remarks=f"{remarks_prefix}_hedge", token=leg["token"],
        )
        fc = self.confirm_fill(r.broker_order_id)
        result["orders"]["hedge"] = {"ok": r.is_api_accepted, "norenordno": r.broker_order_id, "raw": r.raw_json_response, "fill_confirmation": fc}
        if not r.is_api_accepted or fill_rejected(fc):
            result["stage"] = "failed_hedge"
            return result

        leg = legs["short"]
        r = self.place_leg(
            SELL, leg["exchange"], leg["tsym"], qty,
            entry_prices.get("short", side["entry_short_ltp"]), remarks=f"{remarks_prefix}_short", token=leg["token"],
        )
        fc_short = self.confirm_fill(r.broker_order_id)
        result["orders"]["short"] = {"ok": r.is_api_accepted, "norenordno": r.broker_order_id, "raw": r.raw_json_response, "fill_confirmation": fc_short}
        if not r.is_api_accepted or fill_rejected(fc_short):
            result["stage"] = "failed_short_hedge_live"
            return result

        fc_hedge = result["orders"]["hedge"]["fill_confirmation"]
        ws_confirmed = (
            bool(fc_hedge) and fc_hedge.get("reporttype") == "Fill"
            and bool(fc_short) and fc_short.get("reporttype") == "Fill"
        )
        if not ws_confirmed:
            verify = self.verify_real_entry(legs, qty, margin_before)
            result["position_verify"] = verify
            if not verify["position_ok"]:
                hedge_real = verify["hedge_qty"] == qty
                short_real = verify["short_qty"] == -qty
                result["stage"] = (
                    "failed_naked_leg_position_mismatch" if hedge_real != short_real
                    else "failed_phantom_fill_no_real_position"
                )
                return result

        r = self.place_resting_sl(
            BUY, leg["exchange"], leg["tsym"], qty, side["dynamic_sl"], remarks=f"{remarks_prefix}_SL_short",
        )
        result["sl_orders"]["short"] = {"ok": r.is_api_accepted, "norenordno": r.broker_order_id, "raw": r.raw_json_response}
        if not r.is_api_accepted:
            result["stage"] = "complete_but_sl_failed"
        if result["stage"] is None:
            result["stage"] = "complete"
        return result

    @hookable
    def exit_side(self, side: dict, qty: int, exit_prices: dict | None, remarks_prefix: str) -> dict:
        """Close one side's 2 legs for real: short buyback first, then hedge
        sell. Cancels the resting SL first. Tracks legs already closed in
        side['legs_closed'] (mutated in place, persists across retries) so a
        retry after a short-succeeds/hedge-fails partial close never re-places
        the short a second time."""
        result = {"stage": None, "orders": {}, "sl_cancel": {}}
        result["sl_cancel"] = self.cancel_resting_sl(side.get("sl_order_ids", {}))
        already_closed = side.setdefault("legs_closed", {})
        legs = side["legs"]
        for leg_name, action in (("short", BUY), ("hedge", SELL)):
            if leg_name in already_closed:
                result["orders"][leg_name] = {
                    "ok": True, "norenordno": already_closed[leg_name], "skipped_already_closed": True,
                }
                continue
            leg = legs[leg_name]
            price = (exit_prices or {}).get(leg_name)
            if price is None:
                result["stage"] = f"failed_close_{leg_name}_no_price"
                return result
            r = self.place_leg(action, leg["exchange"], leg["tsym"], qty, price, remarks=f"{remarks_prefix}_CLOSE_{leg_name}", token=leg["token"])
            fc = self.confirm_fill(r.broker_order_id)
            result["orders"][leg_name] = {"ok": r.is_api_accepted, "norenordno": r.broker_order_id, "raw": r.raw_json_response, "fill_confirmation": fc}
            if not r.is_api_accepted or fill_rejected(fc):
                result["stage"] = f"failed_close_{leg_name}"
                return result
            already_closed[leg_name] = r.broker_order_id or True
        result["stage"] = "complete"
        return result

    @hookable
    def replace_resting_sl(self, side: dict, qty: int, new_trigger: float, remarks_prefix: str) -> dict:
        """2-leg-spread wrapper over GenericTrader.replace_resting_sl_order —
        the actual cancel-then-place-with-retry logic (including the
        2026-08-07 cancel-before-place fix and the placement retry) lives
        there now, generic across any single order, not hardcoded to
        side["legs"]["short"]. This method only knows the spread SHAPE:
        which leg gets replaced (short) and where its order-id gets written
        back (side["sl_order_ids"]["short"]) — same external signature and
        return shape as before, so no call site needs to change."""
        old_ordno = side.get("sl_order_ids", {}).get("short")
        leg = side["legs"]["short"]
        result = self.replace_resting_sl_order(
            old_ordno, BUY, leg["exchange"], leg["tsym"], qty, new_trigger, remarks_prefix,
        )
        if result.get("new_ordno"):
            side.setdefault("sl_order_ids", {})["short"] = result["new_ordno"]
        return result

    @hookable
    def roll_leg(
        self, side: dict, leg_name: str, resolve_new_leg, instrument: str, S: float,
        qty: int, atr: float | None, orbiter_initial_tsl_fn, remarks_prefix: str,
    ) -> dict:
        """Close one leg (short or hedge) and open its replacement at a strike
        resolved by `resolve_new_leg(instrument, S, new_strike, opt_type)`.
        Rebases side['entry_leg_prices'][leg_name] and side['entry_credit'] to
        the fresh pair so PT/STATIC_SL/DECAY_80/IV_CRUSH measure from the new
        baseline going forward. If the SHORT leg rolled, also rebases
        entry_short_ltp and restarts the trailing stop (fresh dynamic_sl, fresh
        resting SL-LMT at the broker) off the new strike — same close-before-
        open discipline as enter/exit, never leaves a naked short mid-sequence.

        `resolve_new_leg` and `orbiter_initial_tsl_fn` are injected rather than
        imported directly — the strike-resolution and ATR-seed functions differ
        slightly per tier's own instrument params, this stays agnostic to
        that. No tier calls this yet (NEUTRON+ hasn't migrated); kept here
        unchanged from the flat-function version pending that migration."""
        result = {"stage": None, "close": {}, "open": {}}
        old_leg = side["legs"][leg_name]
        opt_type = old_leg["opt_type"]

        new_leg = resolve_new_leg(old_leg, opt_type)
        if new_leg is None:
            result["stage"] = "failed_no_new_strike_token"
            return result

        close_action = BUY if leg_name == "short" else SELL
        open_action = SELL if leg_name == "short" else BUY

        if leg_name == "short" and side.get("sl_order_ids", {}).get("short"):
            c = self.cancel_order(side["sl_order_ids"]["short"])
            result["sl_cancel"] = {"ok": c.is_api_accepted, "raw": c.raw_json_response}

        close_price = new_leg.get("_close_price")
        r = self.place_leg(
            close_action, old_leg["exchange"], old_leg["tsym"], qty, close_price,
            remarks=f"{remarks_prefix}_ROLL_CLOSE_{leg_name}", token=old_leg["token"],
        )
        fc = self.confirm_fill(r.broker_order_id)
        result["close"] = {"ok": r.is_api_accepted, "norenordno": r.broker_order_id, "fill_confirmation": fc}
        if not r.is_api_accepted or fill_rejected(fc):
            result["stage"] = f"failed_close_{leg_name}"
            return result

        open_price = new_leg.get("_open_price")
        r = self.place_leg(
            open_action, new_leg["exchange"], new_leg["tsym"], qty, open_price,
            remarks=f"{remarks_prefix}_ROLL_OPEN_{leg_name}", token=new_leg["token"],
        )
        fc = self.confirm_fill(r.broker_order_id)
        result["open"] = {"ok": r.is_api_accepted, "norenordno": r.broker_order_id, "fill_confirmation": fc}
        if not r.is_api_accepted or fill_rejected(fc):
            result["stage"] = f"failed_open_{leg_name}_stranded_leg"
            return result

        side["legs"][leg_name] = {k: v for k, v in new_leg.items() if not k.startswith("_")}
        if side.get("entry_leg_prices") is None:
            side["entry_leg_prices"] = {}
        side["entry_leg_prices"][leg_name] = open_price
        other_name = "hedge" if leg_name == "short" else "short"
        other_price = side["entry_leg_prices"].get(other_name)
        if other_price is not None:
            side["entry_credit"] = side["entry_leg_prices"]["short"] - side["entry_leg_prices"]["hedge"]

        if leg_name == "short":
            side["entry_short_ltp"] = open_price
            side["dynamic_sl"] = orbiter_initial_tsl_fn(open_price, atr)
            sl_r = self.place_resting_sl(
                BUY, side["legs"]["short"]["exchange"], side["legs"]["short"]["tsym"], qty, side["dynamic_sl"],
                remarks=f"{remarks_prefix}_ROLL_SL",
            )
            result["new_sl"] = {"ok": sl_r.is_api_accepted, "norenordno": sl_r.broker_order_id}
            side["sl_order_ids"] = {"short": sl_r.broker_order_id if sl_r.is_api_accepted else None}

        result["stage"] = "complete"
        return result


class MockOptionsTrader(OptionsTrader):
    """OptionsTrader forced into PAPER mode — exercises enter_side/exit_side/
    replace_resting_sl/verify_real_entry's own sequencing and fill-check
    logic with no real broker connection (api may be None). Use this
    directly to test the shared base logic in isolation from any tier;
    use MockHydrogenTrader/MockProtonTrader below to test a specific tier's
    own config (broker default) with the same PAPER safety."""
    DEFAULT_MODE = "PAPER"


class FuturesTrader(DerivativesTrader):
    """Sibling of OptionsTrader under DerivativesTrader — single-leg
    futures instruments (no spread, no strikes; would need its own
    contract-month-rollover method, not roll_leg). Placeholder — no
    futures tier exists yet, nothing to migrate here."""
    pass


class MockFuturesTrader(FuturesTrader):
    """FuturesTrader forced into PAPER mode. Placeholder like its parent —
    ready and waiting for whenever FuturesTrader gets real methods."""
    DEFAULT_MODE = "PAPER"


class OvernightOptionsTrader(OptionsTrader):
    """NEUTRON+/HYDROGEN+/PROTON+ all trade this way: NRML carry-forward,
    positions held across sessions/days, no forced same-day square-off.
    PRODUCT_TYPE is documentation only right now — the underlying
    place_leg/place_resting_sl (monthly_ic_pilot.py) hardcode NRML rather
    than reading this attribute, so it isn't wired into actual order
    placement yet. Recorded here so the seam is named before it's needed,
    not silently assumed."""
    PRODUCT_TYPE = "NRML"


class MockOvernightOptionsTrader(OvernightOptionsTrader):
    """OvernightOptionsTrader forced into PAPER mode."""
    DEFAULT_MODE = "PAPER"


class IntradayOptionsTrader(OptionsTrader):
    """ATOM's shape. PRODUCT_TYPE="MIS" confirmed 2026-08-08 against ATOM's
    real code (`broker_live.py`'s `product_type=INTRADAY` — Shoonya's "I",
    forced same-day square-off) — was an unverified assumption before that.
    Real subclass now exists: `AtomTrader` in ATOM's own repo
    (`/home/trading_ceo/projects/atom/src/atom/elements.py`), a genuine cross-repo
    child class (not a parallel reimplementation) — see that file's module
    docstring for exactly what's inherited unchanged (`enter_side`'s
    hedge→short→SL sequencing, `verify_real_entry`/`verify_positions`),
    what's overridden with the same signature (the primitives, routed to
    ATOM's `broker_live.py`), and what's new because it has no equivalent
    shape here (ATOM's exit is an async, broker-SL-fire-driven multi-step
    flow, not a synchronous `exit_side` call; TSL is one in-place
    `modify_sl`, not `replace_resting_sl`'s cancel-then-place-new)."""
    PRODUCT_TYPE = "MIS"


class MockIntradayOptionsTrader(IntradayOptionsTrader):
    """IntradayOptionsTrader forced into PAPER mode. Placeholder like its
    parent."""
    DEFAULT_MODE = "PAPER"


class HydrogenTrader(OvernightOptionsTrader):
    """HYDROGEN+ — weekly expiry, wing-count strike selection (same method
    as NEUTRON+, WING_STRIKES=2 — see monthly_ic_pilot_orbiter.py's/this
    file's gate2_strikes callers), NOT Proton's delta-targeted method.
    Broker is env-selected per run (HYDROGEN_BROKER, default FLATTRADE),
    so unlike ProtonTrader it has no static BROKER default; callers must
    pass broker explicitly at construction. Runs as two separate cron
    processes, one per instrument (run_hydrogen_ic_pilot_orbiter_nifty.sh /
    _sensex.sh) — instrument is a runtime CLI arg to that outer script, not
    a fixed attribute here, so no INSTRUMENT constant is set on this class.
    These attributes are documentation only, matching OvernightOptionsTrader's
    PRODUCT_TYPE — not read by any method in this file yet; the real
    strike-selection/expiry logic still lives in
    hydrogen_ic_pilot_orbiter.py, outside this class hierarchy."""
    EXPIRY_CADENCE = "WEEKLY"
    STRIKE_METHOD = "WING_COUNT"
    WING_STRIKES = 2


class MockHydrogenTrader(HydrogenTrader):
    """HydrogenTrader forced into PAPER mode — same broker-passing contract
    as HydrogenTrader, just never places a real order."""
    DEFAULT_MODE = "PAPER"


class ProtonTrader(OvernightOptionsTrader):
    """PROTON+ — weekly expiry, delta-targeted strike selection (NIFTY
    target_delta=0.25, SENSEX target_delta=0.20, wing = 0.75% of spot —
    exact values from proton_live.py's INDEX_CONFIG/WING_PCT), NOT
    Hydrogen's/Neutron's wing-count method. Always trades via Shoonya
    (file hardcodes it throughout, no per-run broker selection). Unlike
    Hydrogen, both instruments run inside ONE process (NIFTY/SENSEX
    alternation logic, triggered off each other's expiry) rather than two
    separate cron invocations — hence INSTRUMENTS is a tuple here, not a
    single runtime arg. Documentation only, same caveat as HydrogenTrader:
    not read by any method in this file yet; real logic stays in
    proton_live.py."""
    BROKER = "SHOONYA"
    EXPIRY_CADENCE = "WEEKLY"
    STRIKE_METHOD = "DELTA_TARGET"
    INSTRUMENTS = ("NIFTY", "SENSEX")
    TARGET_DELTA = {"NIFTY": 0.25, "SENSEX": 0.20}
    WING_PCT = 0.0075


class MockProtonTrader(ProtonTrader):
    """ProtonTrader forced into PAPER mode — keeps BROKER="SHOONYA", just
    never places a real order."""
    DEFAULT_MODE = "PAPER"


class NeutronTrader(OvernightOptionsTrader):
    """NEUTRON+ — monthly expiry, wing-count strike selection (same method
    as HYDROGEN+, WING_STRIKES=4 — widened from 2 on 2026-08-07, see
    monthly_ic_pilot_orbiter.py's own WING_STRIKES comment for the
    backtested reasoning), NOT Proton's delta-targeted method. Broker is
    env-selected per run (NEUTRON_BROKER, default FLATTRADE — a separate,
    isolated Flattrade session from ATOM's), so like HydrogenTrader it has
    no static BROKER default; callers must pass broker explicitly at
    construction. Migrated last of the three (2026-08-07) — real live
    money, deliberately done only after Hydrogen and Proton had proven this
    hierarchy solid. roll_leg is NOT used by this class (or by Hydrogen/
    Proton) — NEUTRON+'s own _roll_leg_live in monthly_ic_pilot_orbiter.py
    has strike-illiquidity and hedge-cash-shortfall checks this class's
    inherited roll_leg doesn't (that method is an unmigrated placeholder,
    see its own docstring); roll stays local, unmigrated, on purpose."""
    EXPIRY_CADENCE = "MONTHLY"
    STRIKE_METHOD = "WING_COUNT"
    WING_STRIKES = 4


class MockNeutronTrader(NeutronTrader):
    """NeutronTrader forced into PAPER mode — same broker-passing contract
    as NeutronTrader, just never places a real order."""
    DEFAULT_MODE = "PAPER"


class TraderFactory:
    """Processes ask for a trader by parameters (PRODUCT_TYPE, CADENCE,
    STRIKE_METHOD), not by importing a tier's class name directly — a tier
    getting renamed/restructured/replaced only touches the registry below,
    not every process that constructs one. 2 dimensions aren't enough to
    disambiguate: HydrogenTrader and (planned) NeutronTrader are both
    (NRML, WING_COUNT), only CADENCE tells them apart (WEEKLY vs MONTHLY).

    Registry keys are read off each registered class's own
    PRODUCT_TYPE/EXPIRY_CADENCE/STRIKE_METHOD attributes, not hardcoded as
    a separate literal dict — so the registry can't silently drift out of
    sync with the classes it's registering (change a class's STRIKE_METHOD,
    the registry key changes with it automatically).

    mode="PAPER" already gets you paper-safe behavior on the REAL class
    (see Mock* classes' docstrings) — this factory only returns real
    classes, no separate mock lookup path needed."""

    _REGISTERED = [HydrogenTrader, ProtonTrader, NeutronTrader]

    @classmethod
    def _registry(cls) -> dict[tuple, type]:
        return {
            (t.PRODUCT_TYPE, t.EXPIRY_CADENCE, t.STRIKE_METHOD): t
            for t in cls._REGISTERED
        }

    @classmethod
    def create(
        cls, api, *, product_type: str, cadence: str, strike_method: str,
        broker: str | None = None, mode: str | None = None,
        hooks: "HookRegistry | None" = None,
    ):
        key = (product_type, cadence, strike_method)
        trader_cls = cls._registry().get(key)
        if trader_cls is None:
            raise ValueError(f"No trader registered for {key}")
        return trader_cls(api, broker=broker, mode=mode, hooks=hooks)


def close_hedge_only(trader: "OptionsTrader", side: dict, qty: int, hedge_price: float, remarks_prefix: str) -> dict:
    """Close just the hedge leg of a spread whose short is ALREADY closed
    at the broker (the resting SL fired) — no new close-hedge primitive
    needed on OptionsTrader: pre-marking the short as closed in
    side['legs_closed'] makes exit_side's own idempotent retry-skip logic
    (already verified — see test_elements.py's
    test_exit_side_retry_does_not_double_close_already_closed_leg) skip it
    and place only the hedge's close order.

    Built 2026-08-08 for the WS-driven reactive hedge-close direction: when
    Penguin's order_update_callback (feed.py) sees a tracked resting SL fire,
    the short is already flat — reconciling that AND closing the hedge used
    to mean HALT_STRANDED_LEGS and a human (the exact 2026-08-06/07 NEUTRON+
    incident this whole migration traces back to). This is the generic half
    of the fix: given a Trader instance and the current side, do the hedge
    close. Wiring it against each tier's own state file (Neutron/Hydrogen/
    Proton each persist position state differently — see monthly_ic_pilot_
    orbiter.py's plain-JSON cycle file, proton_live.py's state dict) is the
    deliberately NOT-yet-done half — a live, currently-open NEUTRON+
    position exists as of this commit; guessing at a reactive write-back
    against its real state file wasn't worth rushing. feed.py's ATOM handler
    (_atom_sl_fired_handler) is the worked example of what each tier's own
    handler needs to do once that per-tier state read/write is built."""
    side.setdefault("legs_closed", {})["short"] = "SL_FIRED_EXTERNALLY"
    return trader.exit_side(side, qty, {"hedge": hedge_price}, remarks_prefix)
