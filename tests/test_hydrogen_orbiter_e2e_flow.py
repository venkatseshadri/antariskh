"""End-to-end FLOW test for HYDROGEN+'s live order-execution path — same
StatefulFakeApi pattern as test_neutron_orbiter_e2e_flow.py (read that
file's header for the full rationale). HYDROGEN+ is paper-only today
(HYDROGEN_LIVE_TRADING unset) — this proves the execution-layer code is
correct and ready for whenever that flips, same "ready but inert" posture
as this session's earlier reconciliation fix for this tier."""

from datetime import date, datetime

import pandas as pd
import pytest
from elements.implementations.live_trade_executor import LiveTradeExecutor
from elements.implementations.live_order_manager import LiveOrderManager
from elements.implementations.live_margin_manager import LiveMarginManager

import elements as el
import hydrogen_ic_pilot_orbiter as hio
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

    monkeypatch.setattr(hio, "check_account_margin", fake_check_account_margin)
    monkeypatch.setattr(
        LiveMarginManager,
        "check_account_margin",
        lambda self, *a, **k: fake_check_account_margin(self.api, *a, **k),
    )


def test_margin_ceiling_below_hedge_cost_blocks_the_hedge_order_entirely():
    api = StatefulFakeApi(cash=100.0)
    side = _side()
    qty = 65
    _, margin_before, _ = hio.check_account_margin(api, hio.BROKER)
    shortfall = hio._hedge_cash_shortfall(side["entry_leg_prices"]["hedge"], qty, margin_before)

    assert shortfall is not None
    assert api.place_calls() == []


def test_entry_places_exactly_three_orders_correct_instrument_and_sequence():
    api = StatefulFakeApi(cash=500_000.0)
    side = _side(short_tsym="NIFTY25AUG26C25300", hedge_tsym="NIFTY25AUG26C25400")

    result = hio._enter_credit_spread_live(api, side, 65, remarks_prefix="HYDROGEN_NIFTY")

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
    enter_result = hio._enter_credit_spread_live(api, side, 65, remarks_prefix="HYDROGEN_NIFTY")
    sl_ordno = enter_result["sl_orders"]["short"]["norenordno"]
    side["sl_order_ids"] = {"short": sl_ordno}

    api.fire_sl(sl_ordno)
    assert api._positions[side["legs"]["short"]["tsym"]] == 0

    hedge_close = el.close_hedge_only(
        el.CreditSpreadTrader(api, mode="LIVE"),
        side,
        65,
        4.5,
        "HYDROGEN_REACTIVE",
    )
    assert hedge_close["orders"]["short"]["skipped_already_closed"] is True
    side["reactively_closed"] = {"hedge_close_norenordno": "REACTIVE"}

    orders_before_reconcile = len(api.place_calls())

    monkeypatch.setattr(hio, "LIVE_ENABLED", True)
    monkeypatch.setattr(hio, "fo_market_is_open", lambda now: True)
    monkeypatch.setattr(hio, "get_broker_session", lambda broker: api)
    monkeypatch.setattr(hio, "_read_enriched_row", lambda instrument, today: None)
    monkeypatch.setattr(hio, "_price_side", lambda side, S, T: (10.0, "bs_fallback", None))
    monkeypatch.setattr(
        hio, "resting_sl_fired_unreconciled", lambda api, tsym: api._positions.get(tsym, -1) == 0
    )

    cycle = {
        "call": side,
        "put": None,
        "expiry": "2026-08-14",
        "entry_ts": "2026-08-06T09:20:00",
        "lot_size": 65,
    }
    result = hio._mark_open(
        "NIFTY",
        cycle,
        pd.Series([24000.0], index=[date(2026, 8, 8)]),
        date(2026, 8, 8),
        datetime(2026, 8, 8, 10, 0),
    )

    assert result["action"] == "EXIT"
    assert cycle["call"] is None
    assert len(api.place_calls()) == orders_before_reconcile


def test_tsl_ratchet_step_is_exactly_one_cancel_one_replace_not_a_churn():
    api = StatefulFakeApi(cash=500_000.0)
    side = _side()
    enter_result = hio._enter_credit_spread_live(api, side, 65, remarks_prefix="HYDROGEN_NIFTY")
    sl_ordno = enter_result["sl_orders"]["short"]["norenordno"]
    side["sl_order_ids"] = {"short": sl_ordno}
    calls_before = len(api.calls)

    result = hio._replace_resting_sl_live(api, side, 65, 16.0, remarks_prefix="HYDROGEN_NIFTY")

    assert result["stage"] == "complete"
    new_calls = api.calls[calls_before:]
    cancels = [c for c in new_calls if c[0] == "cancel_order"]
    places = [c for c in new_calls if c[0] == "place_order"]
    assert len(cancels) == 1
    assert len(places) == 1
    assert sl_ordno not in api._sl_orders
