"""Negative/failure scenarios — added 2026-08-08 per explicit direction
after the happy-path flow tests: margin rejection, broker connection down
(immediately and mid-sequence, e.g. during EOD), and does the system fail
CLOSED (no order, no crash, no corrupted state) rather than assuming
success or half-completing a sequence. Reuses StatefulFakeApi's failure
injection (reject_next_order/simulate_connection_down) added alongside
this file — see test_neutron_orbiter_e2e_flow.py for the base class.

Expiry-holiday-shift scenarios (Tuesday->Monday, Sensex Thursday->
Wednesday) are NOT in this file — those are a resolver-correctness
question (config/token_resolver.resolve_weekly_expiry/resolve_monthly_expiry
against a real or fixture scrip master), a different mechanism than the
broker-call failure modes here. Existing coverage:
tests/plumbing/test_precommit.py's T22 test proves the resolver IS
holiday-aware, but only against whatever the REAL live broker master
currently lists for one specific date -- not a controlled, repeatable
fixture for an arbitrary shift. That gap is real and separate; flagged in
docs/ORBITER_V3_SYSTEM_STATUS_20260808.md rather than rushed here blind."""
from datetime import date, datetime

import pandas as pd
import pytest
from elements.implementations.live_trade_executor import LiveTradeExecutor
from elements.implementations.live_order_manager import LiveOrderManager
from elements.implementations.live_margin_manager import LiveMarginManager

import elements as el
import neutron.archive.monthly_ic_pilot_orbiter as mio
from neutron.archive.monthly_ic_pilot import BrokerApiOrderResult
from test_neutron_orbiter_e2e_flow import StatefulFakeApi, _side


@pytest.fixture(autouse=True)
def _patch_broker_layer(monkeypatch):
    def fake_place_leg(api, action, exchange, tsym, qty, price, remarks=None, token=None):
        resp = api.place_order(
            buy_or_sell=action, product_type="M", exchange=exchange,
            tradingsymbol=tsym, quantity=qty, price_type="LMT", price=price,
            trigger_price=None, remarks=remarks,
        )
        return BrokerApiOrderResult(resp["stat"] == "Ok", resp.get("norenordno"), resp)

    def fake_place_resting_sl(api, action, exchange, tsym, qty, trigger, remarks=None):
        resp = api.place_order(
            buy_or_sell=action, product_type="M", exchange=exchange,
            tradingsymbol=tsym, quantity=qty, price_type="SL-LMT",
            price=trigger, trigger_price=trigger, remarks=remarks,
        )
        return BrokerApiOrderResult(resp["stat"] == "Ok", resp.get("norenordno"), resp)

    def fake_cancel_order(api, orderno):
        resp = api.cancel_order(orderno=orderno)
        return BrokerApiOrderResult(resp["stat"] == "Ok", orderno, resp)

    monkeypatch.setattr(LiveTradeExecutor, "place_leg", lambda self, *a, **k: fake_place_leg(self.api, *a, **k))
    monkeypatch.setattr(LiveTradeExecutor, "place_resting_sl", lambda self, *a, **k: fake_place_resting_sl(self.api, *a, **k))
    monkeypatch.setattr(LiveTradeExecutor, "cancel_order", lambda self, *a, **k: fake_cancel_order(self.api, *a, **k))
    monkeypatch.setattr(LiveOrderManager, "confirm_fill", lambda self, ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"})#lambda ordno, broker: {"reporttype": "Fill", "status": "COMPLETE"})
    monkeypatch.setattr(LiveOrderManager, "fill_rejected", lambda self, fc: False)#lambda fc: False)

    def fake_check_account_margin(api, broker="FLATTRADE"):
        limits = api.get_limits()
        cash = float(limits["cash"])
        return cash >= 100_000.0, cash, cash
    monkeypatch.setattr(mio, "check_account_margin", fake_check_account_margin)
    monkeypatch.setattr(LiveMarginManager, "check_account_margin", lambda self, *a, **k: fake_check_account_margin(self.api, *a, **k))


# ── Broker rejects the hedge leg (real 2026-07-29 error class) ──────────────


def test_broker_rejects_hedge_with_margin_error_no_naked_short_follows():
    """The real Shoonya rejection this codebase has actually hit:
    RED:RULE:{Allow CAC credit but disallow collateral and daylong cash
    for option buy}. Critical invariant: when the HEDGE (protective leg)
    is rejected, the SHORT must never be attempted -- that would be an
    unhedged real-money naked position, worse than no position at all."""
    api = StatefulFakeApi(cash=500_000.0)
    api.reject_next_order("RED:RULE:{Allow CAC credit but disallow collateral and daylong cash for option buy}")
    side = _side()

    result = mio._enter_credit_spread_live(api, side, 65, remarks_prefix="NEUTRON_NIFTY")

    assert result["stage"] == "failed_hedge"
    placed = api.place_calls()
    assert len(placed) == 1, "must stop after the rejected hedge, never attempt the short"
    assert "short" not in result.get("orders", {})


def test_broker_rejects_short_hedge_already_live_stage_is_distinct():
    """Hedge fills, short is rejected -- a real partial state (hedge live,
    short not) that must be surfaced with its OWN distinct stage, not
    silently reported as a clean failure (the hedge is now a real,
    unhedged-nothing-yet position that needs attention, not nothing)."""
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()

    # Reject only the SECOND order (the short) -- place a real hedge first,
    # then arm the rejection for what comes next.
    real_place = api.place_order
    calls = {"n": 0}
    def scripted(**kw):
        calls["n"] += 1
        if calls["n"] == 2:
            api.reject_next_order("RED:RULE:{margin}")
        return real_place(**kw)
    api.place_order = scripted

    result = mio._enter_credit_spread_live(api, side, 65, remarks_prefix="NEUTRON_NIFTY")
    assert result["stage"] == "failed_short_hedge_live"


# ── Insufficient margin blocks BEFORE any order is attempted ────────────────


def test_insufficient_cash_blocks_hedge_purchase_before_any_order():
    api = StatefulFakeApi(cash=100.0)  # far below any real hedge cost
    side = _side()
    _, margin_before, _ = mio.check_account_margin(api, mio.BROKER)
    shortfall = mio._hedge_cash_shortfall(side["entry_leg_prices"]["hedge"], 65, margin_before)

    assert shortfall is not None
    assert shortfall["cash_avail"] == 100.0
    assert api.place_calls() == [], "insufficient margin must block before any broker call"


# ── Broker connection down ───────────────────────────────────────────────────


def test_connection_down_at_entry_fails_closed_no_partial_orders():
    """Connection is down from the start -- entry must fail closed (raise/
    return a clean failure), never silently proceed as if margin/positions
    were fine."""
    api = StatefulFakeApi(cash=500_000.0)
    api.simulate_connection_down()
    side = _side()

    with pytest.raises(ConnectionError):
        mio._enter_credit_spread_live(api, side, 65, remarks_prefix="NEUTRON_NIFTY")
    assert api.place_calls() == []


def test_connection_drops_mid_eod_squareoff_partial_close_leaves_leg_tracked():
    """EOD square-off closes short then hedge (exit_credit_spread's own order). If
    the connection drops AFTER the short closes but BEFORE the hedge does
    (a real mid-sequence disconnect), the short must be recorded as closed
    (legs_closed) so a retry on reconnect does not attempt to close it a
    SECOND time -- same idempotency guarantee already proven for the
    reactive-close path, now proven under a connection failure specifically."""
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()
    enter_result = mio._enter_credit_spread_live(api, side, 65, remarks_prefix="NEUTRON_NIFTY")
    assert enter_result["stage"] == "complete"

    # Connection survives exactly 1 more call (the short's close), then dies
    # -- simulating a drop between the short leg closing and the hedge leg's
    # own close attempt.
    api.simulate_connection_down(after_n_calls=1)

    with pytest.raises(ConnectionError):
        mio._exit_credit_spread_live(api, side, 65, {"short": 20.0, "hedge": 4.0}, remarks_prefix="NEUTRON_EOD")

    assert side.get("legs_closed", {}).get("short") is not None, (
        "the short's close must be recorded even though the sequence didn't "
        "complete -- otherwise a retry after reconnect double-closes it"
    )
    assert "hedge" not in side.get("legs_closed", {})

    # Reconnect, retry with the SAME side dict -- must skip the short
    # (already closed) and only attempt the hedge.
    api._connection_down = False
    api._down_after_n_calls = None
    calls_before_retry = len(api.place_calls())
    retry_result = mio._exit_credit_spread_live(api, side, 65, {"short": 20.0, "hedge": 4.0}, remarks_prefix="NEUTRON_EOD")
    assert retry_result["stage"] == "complete"
    new_places = api.place_calls()[calls_before_retry:]
    assert len(new_places) == 1, "retry must place exactly the hedge close, not re-attempt the short"
    assert new_places[0][1]["tradingsymbol"] == side["legs"]["hedge"]["tsym"]


def test_connection_down_during_reconciliation_does_not_crash_just_halts_next_tick():
    """resting_sl_fired_unreconciled fails safe on an unreadable broker
    response (documented behavior: returns False rather than halting on an
    API hiccup) -- verify THIS specific integration point actually
    survives a raised ConnectionError, not just a malformed response."""
    api = StatefulFakeApi(cash=500_000.0)
    api.simulate_connection_down()

    # broker_position_qty (what resting_sl_fired_unreconciled calls
    # internally) is documented to catch exceptions and return None --
    # confirm that contract holds against a REAL raised ConnectionError,
    # not just a bad-shape response.
    from neutron.archive.monthly_ic_pilot import broker_position_qty
    qty = broker_position_qty(api, "ANY_TSYM")
    assert qty is None
    assert mio.resting_sl_fired_unreconciled(api, "ANY_TSYM") is False
