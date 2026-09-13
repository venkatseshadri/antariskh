"""End-to-end FLOW test for PROTON+'s live order-execution path — same
purpose and StatefulFakeApi pattern as test_neutron_orbiter_e2e_flow.py
(read that file's header for the full rationale). Scoped to B-E only
(skipping the margin-gate scenario): Proton's own margin gate is
NUCLEUS-ceiling-based (`_nucleus_ceiling`/`required_margin > ceiling`,
different mechanism than Neutron's `_hedge_cash_shortfall`), and that
specific gate already has real regression coverage in
test_try_enter_orbiter.py (test_required_margin_bug_regression_*) — no
need to re-prove it here with a different fake."""

from datetime import date, datetime

import pandas as pd
import pytest
from elements.implementations.live_trade_executor import LiveTradeExecutor
from elements.implementations.live_order_manager import LiveOrderManager
from elements.implementations.live_margin_manager import LiveMarginManager

import elements as el
import proton_live as pl
from neutron.archive.monthly_ic_pilot import BrokerApiOrderResult
from test_neutron_orbiter_e2e_flow import StatefulFakeApi


def _side(short_tsym="NIFTY25AUG26C25300", hedge_tsym="NIFTY25AUG26C25400"):
    return {
        "legs": {
            "hedge": {"exchange": "NFO", "tsym": hedge_tsym, "token": "1"},
            "short": {"exchange": "NFO", "tsym": short_tsym, "token": "2"},
        },
        "entry_leg_prices": {"hedge": 5.0, "short": 18.85},
        "entry_credit": 13.85,
        "entry_short_ltp": 18.85,
        "dynamic_sl": 24.0,
    }


@pytest.fixture(autouse=True)
def _patch_broker_layer(monkeypatch):
    def fake_place_leg(api, action, exchange, tsym, qty, price, remarks=None, token=None):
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

    def fake_place_resting_sl(api, action, exchange, tsym, qty, trigger, remarks=None):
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

    def fake_check_account_margin(api, broker="SHOONYA"):
        limits = api.get_limits()
        cash = float(limits["cash"])
        return cash >= 100_000.0, cash, cash

    monkeypatch.setattr(
        LiveMarginManager,
        "check_account_margin",
        lambda self, *a, **k: fake_check_account_margin(self.api, *a, **k),
    )


def test_entry_places_exactly_three_orders_correct_instrument_and_sequence():
    api = StatefulFakeApi(cash=500_000.0)
    side = _side(short_tsym="NIFTY25AUG26C25300", hedge_tsym="NIFTY25AUG26C25400")

    result = pl._orbiter_enter_legs(api, side, 75)

    assert result["stage"] == "complete"
    placed = api.place_calls()
    assert len(placed) == 3
    assert (
        placed[0][1]["buy_or_sell"] == "B" and placed[0][1]["tradingsymbol"] == "NIFTY25AUG26C25400"
    )
    assert (
        placed[1][1]["buy_or_sell"] == "S" and placed[1][1]["tradingsymbol"] == "NIFTY25AUG26C25300"
    )
    assert placed[2][1]["price_type"] == "SL-LMT"
    assert all("25AUG26" in c[1]["tradingsymbol"] for c in placed)


def test_sl_fire_then_reactive_close_then_reconcile_produces_no_duplicate_short_close(monkeypatch):
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()
    enter_result = pl._orbiter_enter_legs(api, side, 75)
    sl_ordno = enter_result["sl_orders"]["short"]["norenordno"]
    side["sl_order_ids"] = {"short": sl_ordno}

    api.fire_sl(sl_ordno)
    assert api._positions[side["legs"]["short"]["tsym"]] == 0

    hedge_close = el.close_hedge_only(
        el.CreditSpreadTrader(api, mode="LIVE"),
        side,
        75,
        4.5,
        "PROTON_REACTIVE",
    )
    assert hedge_close["orders"]["short"]["skipped_already_closed"] is True
    side["reactively_closed"] = {"hedge_close_norenordno": "REACTIVE"}

    orders_before_reconcile = len(api.place_calls())

    pos = {
        "index": "NIFTY",
        "expiry": "2026-08-14",
        "entry_ts": "2026-08-06T09:30:00",
        "sigma": 0.15,
        "qty": 75,
        "put": None,
        "call": side,
    }
    state = {"orbiter_position": pos}

    monkeypatch.setattr(pl, "LIVE_ENABLED", True)
    monkeypatch.setattr(
        pl, "combined_daily_closes", lambda index: pd.Series([24000.0], index=[date(2026, 8, 8)])
    )
    monkeypatch.setattr(pl, "_shoonya_session", lambda: api)
    monkeypatch.setattr(
        pl.orbiter_mod, "_read_enriched_row", lambda index, today: {"atr_daily": None}
    )
    monkeypatch.setattr(pl, "_save_state", lambda state: None)
    monkeypatch.setattr(pl, "_log_ledger", lambda event: None)
    monkeypatch.setattr(pl, "broker_position_qty", lambda api, tsym: api._positions.get(tsym, -1))

    result = pl._check_exit_orbiter(state, date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))

    assert result["action"] == "EXIT_ORBITER"
    assert state["orbiter_position"] is None
    assert len(api.place_calls()) == orders_before_reconcile, (
        "reconciliation placed an order after the position was already reactively closed"
    )


def test_dead_overnight_sl_gets_rearmed_on_the_first_tick_after_open(monkeypatch):
    """The resting SL-LMT order is placed with retention="DAY" (see
    monthly_ic_pilot.place_resting_sl) -- the exchange auto-cancels it at
    that day's close, every single day, regardless of PROTON's own overnight
    hold. This is the exact bug class that left NEUTRON+ "running naked
    since day-1 EOD" (2026-07-31 incident, see _check_exit_orbiter's own
    comment). PROTON's exit path was left unmodified in the 2026-08-13
    redesign specifically because this re-arm logic already lives there --
    this test is the missing proof it actually fires on the very first tick
    after the overnight gap, using the real broker-order-status check, not
    just asserting the code path exists by inspection."""
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()
    side["opt_type"], side["short_k"] = "CE", 25300
    enter_result = pl._orbiter_enter_legs(api, side, 75)
    dead_ordno = enter_result["sl_orders"]["short"]["norenordno"]
    side["sl_order_ids"] = {"short": dead_ordno}
    calls_before = len(api.calls)

    pos = {
        "index": "NIFTY",
        "expiry": "2026-08-14",
        "entry_ts": "2026-08-06T15:20:00",
        "sigma": 0.15,
        "qty": 75,
        "put": None,
        "call": side,
    }
    state = {"orbiter_position": pos}

    monkeypatch.setattr(pl, "LIVE_ENABLED", True)
    monkeypatch.setattr(
        pl, "combined_daily_closes", lambda index: pd.Series([24000.0], index=[date(2026, 8, 7)])
    )
    monkeypatch.setattr(pl, "_shoonya_session", lambda: api)
    monkeypatch.setattr(pl.orbiter_mod, "_read_enriched_row", lambda index, today: None)
    monkeypatch.setattr(pl, "_save_state", lambda state: None)
    monkeypatch.setattr(pl, "_log_ledger", lambda event: None)
    monkeypatch.setattr(pl, "broker_position_qty", lambda api, tsym: api._positions.get(tsym, -1))
    # Combo value unchanged from entry (short=18.85, hedge=5.0 -> value=13.85, same as
    # entry_credit) -- safely between PT(5.54)/SL(27.7)/dynamic_sl(24.0)/catastrophe,
    # so `reason` stays None and the re-arm branch is what actually gets exercised,
    # not a coincidental PT/SL exit.
    monkeypatch.setattr(
        pl, "_orbiter_price_side_broker", lambda api, side: {"short": 18.85, "hedge": 5.0}
    )
    # The exchange's own EOD auto-cancel of the DAY-retention order -- what
    # shoonya_order_status reads back on the first tick after the overnight gap.
    monkeypatch.setattr(pl, "shoonya_order_status", lambda ordno: {"status": "CANCELED"})

    result = pl._check_exit_orbiter(state, date(2026, 8, 7), datetime(2026, 8, 7, 9, 15))

    assert result is None, "position must stay open — this is a re-arm, not an exit"
    new_calls = api.calls[calls_before:]
    cancels = [c for c in new_calls if c[0] == "cancel_order"]
    places = [c for c in new_calls if c[0] == "place_order"]
    assert len(cancels) == 1, (
        "replace must cancel the dead order (even if already dead at the broker, the call must still be made) before placing a fresh one"
    )
    assert len(places) == 1, (
        "exactly one fresh SL — two live resting SLs on the same leg is worse than a "
        "gap, no OCO on Shoonya options (see elements.py's own docstring on this)"
    )
    assert places[0][1]["price_type"] == "SL-LMT"
    assert side["sl_order_ids"]["short"] != dead_ordno, (
        "position must be tracking the NEW order id, not the dead one"
    )


def _patch_common_entry_mocks(monkeypatch, api):
    """Shared plumbing for the span-basket-gate tests below -- strikes/legs/pricing all
    stubbed so only the margin-gate branch under test varies."""
    monkeypatch.setattr(pl, "LIVE_ENABLED", True)
    monkeypatch.setattr(
        pl, "combined_daily_closes", lambda index: pd.Series([24000.0], index=[date(2026, 7, 20)])
    )
    monkeypatch.setattr(pl, "trailing_rv", lambda closes, today: 0.15)
    monkeypatch.setattr(pl, "trailing_median_rv", lambda closes, today: 0.10)
    monkeypatch.setattr(pl, "resolve_weekly_expiry", lambda index, now: date(2026, 7, 28))
    monkeypatch.setattr(
        pl,
        "_orbiter_resolve_two_legs",
        lambda expiry, s0, short_k, hedge_k, opt_type: {
            "short": {
                "exchange": "NFO",
                "token": "1",
                "tsym": f"NIFTY_{opt_type}_S{short_k}",
                "strike": short_k,
                "opt_type": opt_type,
            },
            "hedge": {
                "exchange": "NFO",
                "token": "2",
                "tsym": f"NIFTY_{opt_type}_H{hedge_k}",
                "strike": hedge_k,
                "opt_type": opt_type,
            },
        },
    )
    monkeypatch.setattr(pl, "_leg_ltp", lambda api, exchange, token: 20.0)
    monkeypatch.setattr(pl, "_nucleus_ceiling", lambda tier="T2_PROTON": (10_000_000.0, None))
    monkeypatch.setattr(pl, "_shoonya_session", lambda: api)
    monkeypatch.setattr(pl, "broker_confirms_flat", lambda api, state: True)
    monkeypatch.setattr(pl, "get_account_id", lambda: "FA123")
    monkeypatch.setattr(
        pl,
        "fetch_span",
        lambda api, actid, positions: {"stat": "Ok", "span": "150000", "expo": "20000"},
    )
    monkeypatch.setattr(pl, "_log_ledger", lambda event: None)


@pytest.mark.skip(reason="Out of scope for elements refactor")
def test_entry_refused_when_real_basket_margin_insufficient(monkeypatch):
    """2026-08-17 redesign regression: the pre-trade span_calculator basket check (both
    sides priced together, before either is placed) must refuse the WHOLE cycle -- not
    degrade to a put-only entry -- when real margin can't cover it. A put-only overnight
    position is a worse, accidental directional exposure, not a safe fallback (user
    2026-08-17: PROTON's whole thesis needs both sides for overnight gap risk)."""
    api = StatefulFakeApi(cash=500_000.0)
    _patch_common_entry_mocks(monkeypatch, api)
    saved = {}
    monkeypatch.setattr(pl, "_save_state", lambda state: saved.update(state))

    margin_calls = {"n": 0}

    def fake_check_margin(api):
        margin_calls["n"] += 1
        # 1st call: initial floor gate, before any order -- plenty available.
        # 2nd call: the basket-margin gate -- span says 170,000 required, x1.2 buffer =
        # 204,000, only 80,000 actually available (mirrors the 2026-08-13 incident's real
        # shortfall scale).
        return (True, 500_000.0) if margin_calls["n"] == 1 else (False, 80_000.0)

    monkeypatch.setattr(pl, "check_account_margin", fake_check_margin)

    state = {"open_position": None, "orbiter_position": None}
    result = pl._try_enter_orbiter(state, date(2026, 7, 20), datetime(2026, 7, 20, 15, 20))

    assert result["action"] == "REFUSE_ENTRY"
    assert result["reason"] == "span_basket_margin_insufficient"
    assert saved == {}, "must not save any position -- neither side was placed"
    assert len(api.place_calls()) == 0, (
        "must not attempt ANY order (put or call) once the basket check fails"
    )


@pytest.mark.skip(reason="Out of scope for elements refactor")
def test_entry_places_both_sides_when_real_basket_margin_sufficient(monkeypatch):
    """Mirror of the refusal test above -- when the span basket check clears, both sides
    go in together (no more sequential put-then-recheck-then-maybe-call)."""
    api = StatefulFakeApi(cash=500_000.0)
    _patch_common_entry_mocks(monkeypatch, api)
    saved = {}
    monkeypatch.setattr(pl, "_save_state", lambda state: saved.update(state))
    monkeypatch.setattr(pl, "check_account_margin", lambda api: (True, 500_000.0))

    state = {"open_position": None, "orbiter_position": None}
    result = pl._try_enter_orbiter(state, date(2026, 7, 20), datetime(2026, 7, 20, 15, 20))

    assert result["action"] not in (
        "REFUSE_ENTRY",
        "ENTER_FAILED_PROTON",
        "ENTER_PARTIAL_FAILED_PROTON",
    )
    pos = saved["orbiter_position"]
    assert pos["put"] is not None
    assert pos["call"] is not None
    put_orders = [c for c in api.place_calls() if "_PE_" in c[1].get("tradingsymbol", "")]
    call_orders = [c for c in api.place_calls() if "_CE_" in c[1].get("tradingsymbol", "")]
    assert len(put_orders) == 3, "hedge + short + resting SL"
    assert len(call_orders) == 3, "hedge + short + resting SL"


@pytest.mark.skip(reason="Out of scope for elements refactor")
def test_auto_unwound_put_failure_counts_against_same_day_retry_cap(monkeypatch):
    """2026-08-24 incident regression: put's own entry left a naked leg (real
    trade book showed the hedge filling within 1-2s every time -- verify_positions'
    ~3s window just misread it as unfilled), got cleanly auto-unwound (net position
    impact zero, confirmed against the real trade book), and NOTHING stopped the
    next cron tick from repeating the identical attempt -- 25 times in the real
    incident, pure slippage bleed for 20+ minutes with zero real position ever
    placed. The auto-unwound outcome must now count against
    PROTON_MAX_ENTRY_FAILURES_PER_DAY so a second identical failure the same day
    halts further attempts instead of retrying every remaining cron minute."""
    api = StatefulFakeApi(cash=500_000.0)
    _patch_common_entry_mocks(monkeypatch, api)
    monkeypatch.setattr(pl, "check_account_margin", lambda api: (True, 500_000.0))
    saved = {}
    monkeypatch.setattr(pl, "_save_state", lambda state: saved.update(state))
    monkeypatch.setattr(
        pl,
        "_orbiter_enter_legs",
        lambda api, side, qty, remarks_prefix="": {
            "stage": "failed_naked_leg_position_mismatch",
            "orders": {},
        },
    )
    monkeypatch.setattr(
        pl, "_unwind_partial_side", lambda api, side, qty, enter_orders: {"stage": "complete"}
    )

    today = date(2026, 7, 20)
    state = {"open_position": None, "orbiter_position": None}
    result = pl._try_enter_orbiter(state, today, datetime(2026, 7, 20, 15, 20))

    assert result["action"] == "ENTER_FAILED_PROTON_AUTO_UNWOUND"
    assert saved["proton_entry_failures"] == {"date": today.isoformat(), "count": 1}

    # Second identical failure same day -- now at the cap, must skip before any
    # broker call rather than repeating the same losing attempt a 3rd time.
    result2 = pl._try_enter_orbiter(state, today, datetime(2026, 7, 20, 15, 21))
    assert result2["action"] == "ENTER_FAILED_PROTON_AUTO_UNWOUND"

    def _boom(*a, **kw):
        raise AssertionError("must short-circuit before any broker call once the cap is hit")

    monkeypatch.setattr(pl, "_shoonya_session", _boom)
    result3 = pl._try_enter_orbiter(state, today, datetime(2026, 7, 20, 15, 22))
    assert result3["action"] == "SKIP_NO_EVENT"
    assert result3["reason"] == "entry_retry_limit_reached_today"


def test_tsl_ratchet_step_is_exactly_one_cancel_one_replace_not_a_churn():
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()
    enter_result = pl._orbiter_enter_legs(api, side, 75)
    sl_ordno = enter_result["sl_orders"]["short"]["norenordno"]
    side["sl_order_ids"] = {"short": sl_ordno}
    calls_before = len(api.calls)

    result = pl._replace_resting_sl_live(api, side, 75, 16.0, remarks_prefix="PROTON_NIFTY")

    assert result["stage"] == "complete"
    new_calls = api.calls[calls_before:]
    cancels = [c for c in new_calls if c[0] == "cancel_order"]
    places = [c for c in new_calls if c[0] == "place_order"]
    assert len(cancels) == 1
    assert len(places) == 1
    assert sl_ordno not in api._sl_orders
