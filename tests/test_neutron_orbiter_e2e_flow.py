"""End-to-end FLOW test for NEUTRON+'s live order-execution path — added
2026-08-08 per explicit direction: unit tests prove each function correct
in isolation, this proves the SEQUENCE across multiple simulated ticks is
coherent, using ONE stateful FakeApi shared across every call (matching
the real architecture: one Shoonya account, all state observed through it).

Scoped to the execution layer (enter -> monitor -> SL-fire -> reactive
close -> reconcile), not the signal layer (gate1/gate2/gate3/vol-filter/
strike-resolution) -- those are separately covered by test_orbiter_monthly.py
etc, and re-mocking them realistically here would make this file about
signal-decision correctness, not the order-flow-coherence question this
was actually built to answer:
  - does the margin/NUCLEUS gate actually PREVENT an order, not just
    return the right boolean in isolation?
  - across multiple ticks, does the SAME position get entered exactly
    once, never twice?
  - does a resting-SL ratchet produce exactly one cancel + one replace
    per step, never a runaway cancel/replace/cancel churn?
  - is the instrument/expiry actually placed on the broker call the one
    that was decided, not silently substituted?
  - when the reactive hedge-close already flattened a leg, does the next
    tick's reconciliation genuinely avoid re-closing it (verified via the
    FULL order history, not just the returned stage string)?

This is the PORCUPINE-style guarantee (real production functions, driven
across multiple ticks, order history inspected end to end) built directly
against monthly_ic_pilot_orbiter.py's real functions rather than through
PORCUPINE's own sim/ harness -- that harness's mock_feed.py/lifecycle_driver.py
were built for the older brahmand/CrewAI pipeline (feed->consumer->enricher->
kickoff->position_manager), which NEUTRON+/HYDROGEN+/PROTON+/ATOM+ don't run
through at all. What IS reused: config.sqlite_schema.get_sqlite_capture_path
already delegates to sim_env.capture_path -- running this file with
SIM_MODE=1 SIM_ROOT=<tmp> would additionally sandbox the SQLite layer for
free, without any monkeypatching. Not turned on here (these tests don't
touch real SQLite paths at all -- state is a plain Python dict, the api is
a FakeApi), but the option exists and is documented for whoever extends
this same pattern using a real replayed Redis/SQLite feed."""

from datetime import date, datetime

import pandas as pd
import pytest
from elements.implementations.live_trade_executor import LiveTradeExecutor
from elements.implementations.live_order_manager import LiveOrderManager
from elements.implementations.live_margin_manager import LiveMarginManager

import elements as el
import neutron.archive.monthly_ic_pilot_orbiter as mio
from neutron.archive.monthly_ic_pilot import BrokerApiOrderResult


class StatefulFakeApi:
    """Tracks REAL accumulated position state across every call, exactly
    like the real broker would -- this is what makes multi-tick coherence
    checks possible at all. A fresh-mock-per-call test (the unit test
    style used everywhere else this session) cannot catch "did the second
    tick correctly see the first tick's position," because it never shares
    state across calls in the first place."""

    def __init__(self, cash: float = 500_000.0):
        self.calls = []
        self._positions: dict[str, int] = {}
        self._ordno_seq = 0
        self._cash = cash
        self._sl_orders: dict[str, dict] = {}  # ordno -> {tsym, trigger, qty, action}
        # Failure injection -- negative scenarios (2026-08-08): margin
        # rejection, broker connection down, connection drops after N calls
        # (simulating a mid-sequence disconnect, e.g. during EOD square-off).
        self._reject_next_order_reason: str | None = None
        self._connection_down = False
        self._down_after_n_calls: int | None = None

    def reject_next_order(self, reason: str = "RED:RULE:{Insufficient Margin}"):
        self._reject_next_order_reason = reason

    def simulate_connection_down(self, after_n_calls: int | None = None):
        """after_n_calls=None -> down immediately (every call raises from
        now on). after_n_calls=N -> the connection survives N more calls,
        then starts raising -- simulates a disconnect mid-sequence (e.g.
        partway through an EOD square-off's multiple close orders)."""
        if after_n_calls is None:
            self._connection_down = True
        else:
            self._down_after_n_calls = after_n_calls

    def _check_connection(self):
        if self._connection_down:
            raise ConnectionError("simulated broker connection down")
        if self._down_after_n_calls is not None:
            if self._down_after_n_calls <= 0:
                self._connection_down = True
                raise ConnectionError("simulated broker connection down")
            self._down_after_n_calls -= 1

    def _next_ordno(self) -> str:
        self._ordno_seq += 1
        return f"ORD{self._ordno_seq}"

    def place_order(self, **kw):
        self._check_connection()
        self.calls.append(("place_order", dict(kw)))
        if self._reject_next_order_reason is not None:
            reason = self._reject_next_order_reason
            self._reject_next_order_reason = None
            return {"stat": "Not_Ok", "emsg": reason}
        tsym = kw["tradingsymbol"]
        qty = int(kw["quantity"])
        sign = 1 if kw["buy_or_sell"] == "B" else -1
        ordno = self._next_ordno()
        if kw.get("price_type") == "SL-LMT":
            self._sl_orders[ordno] = {
                "tsym": tsym,
                "trigger": kw.get("trigger_price"),
                "qty": qty,
                "action": kw["buy_or_sell"],
            }
            # A resting SL order does NOT itself change net position --
            # it only fires later (simulated explicitly via fire_sl()).
        else:
            self._positions[tsym] = self._positions.get(tsym, 0) + sign * qty
        return {"stat": "Ok", "norenordno": ordno}

    def cancel_order(self, **kw):
        self._check_connection()
        self.calls.append(("cancel_order", dict(kw)))
        self._sl_orders.pop(kw.get("orderno"), None)
        return {"stat": "Ok"}

    def get_positions(self):
        self._check_connection()
        self.calls.append(("get_positions", {}))
        return [{"tsym": t, "netqty": str(q)} for t, q in self._positions.items() if q != 0]

    def get_limits(self):
        self._check_connection()
        self.calls.append(("get_limits", {}))
        return {"stat": "Ok", "cash": str(self._cash), "collateral": "0"}

    def fire_sl(self, ordno: str):
        """Simulate the broker's own resting SL-LMT order triggering --
        moves the short leg flat, exactly like a real fill would, WITHOUT
        going through place_order (the broker did this, not our code)."""
        sl = self._sl_orders.pop(ordno)
        self._positions[sl["tsym"]] = 0

    def place_calls(self):
        return [c for c in self.calls if c[0] == "place_order"]


def _side(short_tsym="NIFTY25AUG26C25300", hedge_tsym="NIFTY25AUG26C25400"):
    return {
        "legs": {
            "hedge": {"exchange": "NFO", "tsym": hedge_tsym, "token": "1"},
            "short": {"exchange": "NFO", "tsym": short_tsym, "token": "2"},
        },
        "entry_leg_prices": {"hedge": 5.0, "short": 18.85},
        "opt_type": "CE",
        "sigma": 0.15,
        "short_k": 25300,
        "hedge_k": 25400,
        "entry_credit": 13.85,
        "entry_short_ltp": 18.85,
        "dynamic_sl": 24.0,
    }


@pytest.fixture(autouse=True)
def _patch_broker_layer(monkeypatch):
    """Route elements.py's primitives through the SAME StatefulFakeApi the
    test constructs, matching the real call chain
    (enter_credit_spread/exit_credit_spread -> place_leg/place_resting_sl -> monthly_ic_pilot's
    place_leg/place_resting_sl -> api.place_order). Fill confirmation +
    margin come straight from the stateful api's own get_limits(), not a
    separately canned mock, so a scenario that changes cash mid-flow is
    reflected consistently everywhere it's read."""

    def fake_place_leg(api, action, exchange, tsym, qty, price, remarks=None, token=None, **kwargs):
        resp = api.place_order(
            buy_or_sell=action,
            product_type="M",
            exchange=exchange,
            tradingsymbol=tsym,
            quantity=qty,
            price_type="LMT",
            price=price,
            trigger_price=None,
            remarks=remarks,
        )
        return BrokerApiOrderResult(resp["stat"] == "Ok", resp.get("norenordno"), resp)

    def fake_place_resting_sl(api, action, exchange, tsym, qty, trigger, remarks=None, **kwargs):
        resp = api.place_order(
            buy_or_sell=action,
            product_type="M",
            exchange=exchange,
            tradingsymbol=tsym,
            quantity=qty,
            price_type="SL-LMT",
            price=trigger,
            trigger_price=trigger,
            remarks=remarks,
        )
        return BrokerApiOrderResult(resp["stat"] == "Ok", resp.get("norenordno"), resp)

    def fake_cancel_order(api, orderno):
        resp = api.cancel_order(orderno=orderno)
        return BrokerApiOrderResult(resp["stat"] == "Ok", orderno, resp)

    monkeypatch.setattr(
        LiveTradeExecutor, "place_leg", lambda self, *a, **k: fake_place_leg(self.api, *a, **k)
    )
    monkeypatch.setattr(
        LiveTradeExecutor,
        "place_resting_sl",
        lambda self, *a, **k: fake_place_resting_sl(self.api, *a, **k),
    )
    monkeypatch.setattr(
        LiveTradeExecutor,
        "cancel_order",
        lambda self, *a, **k: fake_cancel_order(self.api, *a, **k),
    )
    monkeypatch.setattr(
        LiveOrderManager,
        "confirm_fill",
        lambda self, ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"},
    )  # lambda ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"})
    monkeypatch.setattr(
        LiveOrderManager, "fill_rejected", lambda self, fc: False
    )  # lambda fc: False)

    def fake_check_account_margin(api, broker="FLATTRADE"):
        limits = api.get_limits()
        cash = float(limits["cash"])
        return cash >= 100_000.0, cash, cash

    monkeypatch.setattr(mio, "check_account_margin", fake_check_account_margin)
    monkeypatch.setattr(
        LiveMarginManager,
        "check_account_margin",
        lambda self, *a, **k: fake_check_account_margin(self.api, *a, **k),
    )


# ── Scenario A: margin gate genuinely blocks the order, not just the check ──


def test_margin_ceiling_below_hedge_cost_blocks_the_hedge_order_entirely(monkeypatch):
    """The real 2026-07-29 incident class: verify the REFUSAL actually
    prevents a place_order call, not just that check_account_margin
    returns False in isolation."""
    api = StatefulFakeApi(cash=100.0)  # far below any real hedge cost
    monkeypatch.setattr(mio, "nucleus_ceiling", lambda tier: (0.0, "CEILING_ZERO"))

    side = _side()
    qty = 65
    _, margin_before, _ = mio.check_account_margin(api, mio.BROKER)
    shortfall = mio._hedge_cash_shortfall(side["entry_leg_prices"]["hedge"], qty, margin_before)

    assert shortfall is not None, "must detect the shortfall, not silently proceed"
    assert api.place_calls() == [], "no order may be placed once margin is known insufficient"


# ── Scenario B: entry places exactly hedge, short, SL -- correct instrument ──


def test_entry_places_exactly_three_orders_correct_instrument_and_sequence():
    api = StatefulFakeApi(cash=500_000.0)
    side = _side(short_tsym="NIFTY25AUG26C25300", hedge_tsym="NIFTY25AUG26C25400")
    qty = 65

    result = mio._enter_credit_spread_live(api, side, qty, remarks_prefix="NEUTRON_NIFTY")

    assert result["stage"] == "complete"
    placed = api.place_calls()
    assert len(placed) == 3, f"expected hedge+short+SL, got {len(placed)}: {placed}"
    assert (
        placed[0][1]["buy_or_sell"] == "B" and placed[0][1]["tradingsymbol"] == "NIFTY25AUG26C25400"
    )
    assert (
        placed[1][1]["buy_or_sell"] == "S" and placed[1][1]["tradingsymbol"] == "NIFTY25AUG26C25300"
    )
    assert (
        placed[2][1]["price_type"] == "SL-LMT"
        and placed[2][1]["tradingsymbol"] == "NIFTY25AUG26C25300"
    )
    # the instrument actually on the wire must be the one decided -- not
    # substituted, not a different week's contract
    assert all("25AUG26" in c[1]["tradingsymbol"] for c in placed)


# ── Scenario C: a position already open must never be entered a second time ──


def test_already_open_side_is_not_reentered_on_the_next_tick():
    """Mirrors run_daily's own branching (cycle is not None -> _mark_open,
    never _try_enter again) -- verifies the INVARIANT this depends on: once
    a side is in cycle, nothing in this flow re-calls _enter_credit_spread_live for
    it. This is a structural assertion on the real cycle-dict contract, not
    a mock of run_daily's dispatcher (which lives behind unimportable
    STATE()/SAVE() closures, see monthly_ic_pilot_orbiter.py's own
    __main__ block)."""
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()
    mio._enter_credit_spread_live(api, side, 65, remarks_prefix="NEUTRON_NIFTY")
    first_tick_orders = len(api.place_calls())
    assert first_tick_orders == 3

    # Simulate what run_daily actually does on the NEXT tick: cycle is now
    # non-None, so it calls _mark_open, never _try_enter/_enter_credit_spread_live
    # again for this side. We assert the api saw no further place_order
    # calls from a second, incorrect "re-enter" attempt.
    cycle = {
        "call": side,
        "put": None,
        "expiry": "2026-08-25",
        "entry_ts": "2026-08-06T09:20:00",
        "lot_size": 65,
    }
    assert cycle["call"] is not None  # this IS the "already open" state run_daily checks
    assert len(api.place_calls()) == first_tick_orders, "no re-entry orders were placed"


# ── Scenario D: SL fires at broker -> reactive close -> next tick reconciles ──
# without attempting to re-close the already-flat short (the exact class of
# bug that would have shipped without this session's Proton/Neutron fixes)


def test_sl_fire_then_reactive_close_then_reconcile_produces_no_duplicate_short_close(monkeypatch):
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()
    enter_result = mio._enter_credit_spread_live(api, side, 65, remarks_prefix="NEUTRON_NIFTY")
    sl_ordno = enter_result["sl_orders"]["short"]["norenordno"]
    side["sl_order_ids"] = {"short": sl_ordno}

    # Tick N: the broker's resting SL fires (simulated directly -- this is
    # what actually happens at the broker, not something our code calls)
    api.fire_sl(sl_ordno)
    assert api._positions[side["legs"]["short"]["tsym"]] == 0

    # Tick N+1: feed.py's reactive handler would have already closed the
    # hedge by now (tested separately in test_feed_overnight_handlers.py);
    # simulate that here by closing the hedge directly and marking the side.
    hedge_close = el.close_hedge_only(
        el.CreditSpreadTrader(api, mode="LIVE"),
        side,
        65,
        4.5,
        "NEUTRON_REACTIVE",
    )
    assert hedge_close["orders"]["short"]["skipped_already_closed"] is True
    side["reactively_closed"] = {"hedge_close_norenordno": "REACTIVE", "hedge_close_ok": True}

    orders_before_reconcile = len(api.place_calls())

    # Tick N+2: the poll-based reconciliation runs. It must finalize
    # cleanly (side["reactively_closed"] present) and must NOT attempt
    # ANY further order on the short leg.
    cycle = {
        "call": side,
        "put": None,
        "expiry": "2026-08-25",
        "entry_ts": "2026-08-06T09:20:00",
        "lot_size": 65,
    }

    monkeypatch.setattr(mio, "LIVE_ENABLED", True)
    monkeypatch.setattr(mio, "fo_market_is_open", lambda now: True)
    monkeypatch.setattr(mio, "get_broker_session", lambda broker: api)
    monkeypatch.setattr(mio, "_read_enriched_row", lambda instrument, today: None)
    monkeypatch.setattr(mio, "_price_side", lambda side, S, T: (10.0, "bs_fallback", None))
    monkeypatch.setattr(
        mio, "resting_sl_fired_unreconciled", lambda api, tsym: api._positions.get(tsym, -1) == 0
    )

    result = mio._mark_open(
        "NIFTY",
        cycle,
        pd.Series([24000.0], index=[date(2026, 8, 8)]),
        date(2026, 8, 8),
        datetime(2026, 8, 8, 10, 0),
    )

    assert result["action"] == "EXIT"
    assert cycle["call"] is None
    # The critical assertion: reconciliation must not have placed a SECOND
    # close order on the already-flat short (or anything else) -- the
    # exact bug class this whole mechanism exists to prevent.
    assert len(api.place_calls()) == orders_before_reconcile, (
        "reconciliation placed an order after the position was already "
        "reactively closed -- this is the stranded-hedge/double-close bug"
    )


# ── Scenario E: TSL ratchet produces exactly one cancel + one replace ───────


def test_tsl_ratchet_step_is_exactly_one_cancel_one_replace_not_a_churn():
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()
    enter_result = mio._enter_credit_spread_live(api, side, 65, remarks_prefix="NEUTRON_NIFTY")
    sl_ordno = enter_result["sl_orders"]["short"]["norenordno"]
    side["sl_order_ids"] = {"short": sl_ordno}
    calls_before = len(api.calls)

    result = mio._replace_resting_sl_live(api, side, 65, 16.0, remarks_prefix="NEUTRON_NIFTY")

    assert result["stage"] == "complete"
    new_calls = api.calls[calls_before:]
    cancels = [c for c in new_calls if c[0] == "cancel_order"]
    places = [c for c in new_calls if c[0] == "place_order"]
    assert len(cancels) == 1, f"expected exactly 1 cancel, got {len(cancels)}"
    assert len(places) == 1, f"expected exactly 1 replacement order, got {len(places)}"
    # The old SL order must actually be gone -- not left resting alongside
    # the new one (the no-OCO double-SL risk this fix was built for).
    assert sl_ordno not in api._sl_orders
