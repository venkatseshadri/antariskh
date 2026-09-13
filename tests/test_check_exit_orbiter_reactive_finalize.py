"""Coverage for _check_exit_orbiter's new broker-SL-fired reconciliation
check — added 2026-08-08. Proton+'s orbiter exit path had NO equivalent of
monthly_ic_pilot_orbiter.py's resting_sl_fired_unreconciled at all before
this: a broker-fired short leg fell straight through to the normal PT/SL
price-comparison logic, which would then try _orbiter_exit_credit_spread (buy back
a short that's already flat) -- a real order the broker would reject,
silently stranding the hedge with no halt, no alert, retried and failing
every subsequent tick forever. This file locks down both branches: halt
when NOT reactively closed (the new safety net), finalize cleanly when the
WS-reactive hedge-close (feed.py) already handled it."""
from datetime import date, datetime

import pandas as pd

import proton_live as pl
from test_proton_live_broker_path import FakeApi


def _pos(put=None, call=None):
    return {
        "index": "NIFTY",
        "expiry": "2026-08-04",
        "entry_ts": "2026-07-22T09:30:00",
        "sigma": 0.12,
        "qty": 75,
        "put": put,
        "call": call,
    }


def _side(sl_order_ids=None, reactively_closed=None):
    side = {
        "opt_type": "PE", "short_k": 100, "hedge_k": 90,
        "entry_credit": 30.0, "entry_short_ltp": 100.0, "dynamic_sl": 130.0,
        "sl_order_ids": sl_order_ids if sl_order_ids is not None else {"short": "SL1"},
        "legs": {
            "short": {"exchange": "NFO", "tsym": "PUT_SHORT", "token": "PSHORT"},
            "hedge": {"exchange": "NFO", "tsym": "PUT_HEDGE", "token": "PHEDGE"},
        },
    }
    if reactively_closed is not None:
        side["reactively_closed"] = reactively_closed
    return side


def _patch_common(monkeypatch, api):
    monkeypatch.setattr(pl, "LIVE_ENABLED", True)
    monkeypatch.setattr(pl, "combined_daily_closes", lambda index: pd.Series([24000.0], index=[date(2026, 7, 22)]))
    monkeypatch.setattr(pl, "_shoonya_session", lambda: api)
    monkeypatch.setattr(pl.orbiter_mod, "_read_enriched_row", lambda index, today: {"atr_daily": None})
    monkeypatch.setattr(pl, "_save_state", lambda state: None)
    monkeypatch.setattr(pl, "_log_ledger", lambda event: None)


def test_broker_fired_short_not_reactively_closed_halts(monkeypatch):
    """The new safety net -- Proton+ had nothing like this before."""
    api = FakeApi(positions_resp=[])  # PUT_SHORT netqty=0 -> flat at broker
    _patch_common(monkeypatch, api)
    state = {"orbiter_position": _pos(put=_side())}

    result = pl._check_exit_orbiter(state, date(2026, 7, 22), datetime(2026, 7, 22, 11, 0))

    assert result["action"] == "HALT_STRANDED_LEGS"
    assert result["side"] == "put"
    assert state["stranded_legs"]["reason"] == "resting_sl_fired_unreconciled"


def test_reactively_closed_short_finalizes_via_exit_credit_spread_idempotent_skip(monkeypatch):
    """No real order is placed -- _orbiter_exit_credit_spread is still called (every
    exited side goes through it), but both legs are pre-marked closed so
    its own already-tested idempotent skip logic makes it a no-op."""
    api = FakeApi(positions_resp=[])
    _patch_common(monkeypatch, api)
    state = {"orbiter_position": _pos(
        put=_side(reactively_closed={"hedge_close_norenordno": "H_CLOSE1"}),
    )}

    result = pl._check_exit_orbiter(state, date(2026, 7, 22), datetime(2026, 7, 22, 11, 0))

    assert result["action"] == "EXIT_ORBITER"
    exited_sides = {e["side"] for e in result["exits"]}
    assert exited_sides == {"put"}
    assert result["exits"][0]["reason"] == "REACTIVE_SL_FIRE_FINALIZED"
    assert result["close_results"][0]["close_result"]["stage"] == "complete"
    assert not any(c[0] == "place_order" for c in api.calls), "no real order should be placed"
    assert state["orbiter_position"] is None  # only side, fully closed


def test_non_zero_broker_qty_does_not_trigger_reconciliation(monkeypatch):
    """Short still genuinely open at the broker -- normal PT/SL logic
    proceeds untouched, same as before this change."""
    api = FakeApi(positions_resp=[{"tsym": "PUT_SHORT", "netqty": "-75"}])
    _patch_common(monkeypatch, api)
    monkeypatch.setattr(pl.orbiter_mod, "orbiter_tp_check",
                        lambda *a, **k: pl.orbiter_mod.OrbiterExit(False, None, None, ""))

    class QuoteApi(FakeApi):
        def get_quotes(self, exchange, token):
            self.calls.append(("get_quotes", {"exchange": exchange, "token": token}))
            prices = {"PSHORT": "50.0", "PHEDGE": "20.0"}  # value=30, no trigger (sl=39.0)
            return {"stat": "Ok", "lp": prices[token], "token": token, "exch": exchange}

    api2 = QuoteApi(positions_resp=[{"tsym": "PUT_SHORT", "netqty": "-75"}])
    monkeypatch.setattr(pl, "_shoonya_session", lambda: api2)
    state = {"orbiter_position": _pos(put=_side())}

    result = pl._check_exit_orbiter(state, date(2026, 7, 22), datetime(2026, 7, 22, 11, 0))

    assert result is None  # no exit condition, position untouched


def test_no_tracked_sl_order_skips_reconciliation_entirely(monkeypatch):
    """A side with no resting SL placed (sl_order_ids empty) must not be
    checked -- same as before this change, matches the pre-existing tests'
    own fixtures (sl_order_ids={})."""
    api = FakeApi(positions_resp=[])
    _patch_common(monkeypatch, api)
    monkeypatch.setattr(pl.orbiter_mod, "orbiter_tp_check",
                        lambda *a, **k: pl.orbiter_mod.OrbiterExit(False, None, None, ""))
    # Force the BS fallback path (no real quote) so the price is fully
    # controlled by this test, not FakeApi's default get_quotes response.
    # short_k=100 -> 45.0, hedge_k=90 -> 15.0: value=30 == entry_credit
    # exactly (no P&L), safely between the PT and SL thresholds either side.
    monkeypatch.setattr(pl, "_orbiter_price_side_broker", lambda api, side: None)
    monkeypatch.setattr(pl, "black_scholes_put", lambda S, K, T, r, sigma: 45.0 if K == 100 else 15.0)
    state = {"orbiter_position": _pos(put=_side(sl_order_ids={}))}

    result = pl._check_exit_orbiter(state, date(2026, 7, 22), datetime(2026, 7, 22, 11, 0))

    assert result is None
