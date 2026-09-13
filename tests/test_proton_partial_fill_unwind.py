"""Coverage for the 2026-08-19 auto-unwind fix in proton_live.py (see chat):
"either both spreads go or none" -- a partial entry failure (one leg filled,
its pair rejected, or one full side live while the other side fails) must
unwind back to flat automatically instead of halting one-sided. This closes
the gap behind both the 2026-08-13 and 2026-08-19 real incidents (put/short
filled live, hedge/short REJECTED, left stranded for human reconciliation
with no automated attempt to fix it).

Two layers, same split as test_proton_live_broker_path.py vs
test_try_enter_proton_overnight.py:
  1. Direct unit tests of the new helpers (_leg_actually_filled,
     _unwind_partial_side, _full_close_side, _unwind_ok) against a FakeApi --
     these are where all the new logic actually lives.
  2. A wiring test of _try_enter_proton_overnight's two failure branches,
     monkeypatching the helpers themselves (not the whole entry gauntlet) to
     confirm the branch logic calls the right helper with the right args and
     returns the right action/state based on the result -- same layering
     nucleus_rotation.py's tests used for orchestration vs mechanics.
"""
from datetime import date, datetime

import pandas as pd
import pytest

import proton_live as pl
from test_proton_live_broker_path import FakeApi
from test_try_enter_proton_overnight import _closes, _state, _patch_common, IN_WINDOW


def _legs_raw():
    return {
        "hedge": {"exchange": "NFO", "tsym": "NIFTY28JUL26P24150", "token": "63946"},
        "short": {"exchange": "NFO", "tsym": "NIFTY28JUL26P24250", "token": "63950"},
    }


def _side(**overrides):
    side = {
        "legs": _legs_raw(),
        "entry_leg_prices": {"hedge": 40.0, "short": 60.0},
        "entry_credit": 20.0,
        "entry_short_ltp": 60.0,
        "dynamic_sl": 60.0,
        "sl_order_ids": {},
    }
    side.update(overrides)
    return side


# ── _leg_actually_filled ──────────────────────────────────────────────────


def test_leg_actually_filled_true_on_plain_ok():
    assert pl._leg_actually_filled({"is_api_accepted": True, "fill_confirmation": None}) is True


def test_leg_actually_filled_false_on_not_ok():
    assert pl._leg_actually_filled({"is_api_accepted": False, "fill_confirmation": None}) is False


def test_leg_actually_filled_false_when_confirmed_rejected():
    assert pl._leg_actually_filled({"is_api_accepted": True, "fill_confirmation": {"status": "REJECTED"}}) is False


def test_leg_actually_filled_false_on_missing_order_info():
    assert pl._leg_actually_filled(None) is False
    assert pl._leg_actually_filled({}) is False


# ── _unwind_partial_side ──────────────────────────────────────────────────


def test_unwind_partial_side_none_when_nothing_filled():
    api = FakeApi()
    side = _side()
    result = pl._unwind_partial_side(api, side, 75, {
        "hedge": {"is_api_accepted": False}, "short": {}
    })
    assert result is None
    assert api.calls == []  # no broker calls at all -- nothing to unwind


def test_unwind_partial_side_closes_only_the_hedge_when_short_never_filled(monkeypatch):
    """Tonight's actual failure mode: hedge (long) filled, short (sell)
    REJECTED. Must close ONLY the hedge -- never place a buy-to-close on a
    short that was never real, and never re-attempt the rejected short."""
    monkeypatch.setattr(pl, "_leg_ltp", lambda api, exchange, token: 45.0)
    api = FakeApi()
    side = _side()
    enter_orders = {
        "hedge": {"is_api_accepted": True, "fill_confirmation": None},
        "short": {"is_api_accepted": True, "fill_confirmation": {"status": "REJECTED"}},
    }
    result = pl._unwind_partial_side(api, side, 75, enter_orders)

    assert result["stage"] == "complete"
    place_calls = [c for c in api.calls if c[0] == "place_order"]
    assert len(place_calls) == 1
    assert place_calls[0][1]["buy_or_sell"] == pl.SELL  # closing a long hedge = SELL
    assert side["legs_closed"]["short"] == "NEVER_FILLED"


def test_unwind_partial_side_closes_only_short_when_hedge_never_filled(monkeypatch):
    """Inverse case: short filled somehow, hedge rejected -- must close the
    naked short (BUY to close), never touch the non-existent hedge."""
    monkeypatch.setattr(pl, "_leg_ltp", lambda api, exchange, token: 45.0)
    api = FakeApi()
    side = _side()
    enter_orders = {
        "hedge": {"is_api_accepted": True, "fill_confirmation": {"status": "REJECTED"}},
        "short": {"is_api_accepted": True, "fill_confirmation": None},
    }
    result = pl._unwind_partial_side(api, side, 75, enter_orders)

    assert result["stage"] == "complete"
    place_calls = [c for c in api.calls if c[0] == "place_order"]
    assert len(place_calls) == 1
    assert place_calls[0][1]["buy_or_sell"] == pl.BUY  # closing a naked short = BUY
    assert side["legs_closed"]["hedge"] == "NEVER_FILLED"


def test_unwind_partial_side_reports_failure_if_close_itself_rejected(monkeypatch):
    monkeypatch.setattr(pl, "_leg_ltp", lambda api, exchange, token: 45.0)
    api = FakeApi(place_order_resp={"stat": "Not_Ok"})
    side = _side()
    enter_orders = {
        "hedge": {"is_api_accepted": True, "fill_confirmation": None},
        "short": {"is_api_accepted": True, "fill_confirmation": {"status": "REJECTED"}},
    }
    result = pl._unwind_partial_side(api, side, 75, enter_orders)
    assert result["stage"] != "complete"


def test_unwind_partial_side_no_price_fails_closed(monkeypatch):
    """If quotes can't be fetched (NaN LTP, _leg_ltp's real failure contract),
    must report failed_unwind_no_price -- never silently skip the close or
    fabricate a price."""
    import numpy as np
    monkeypatch.setattr(pl, "_leg_ltp", lambda api, exchange, token: np.nan)
    api = FakeApi()
    side = _side()
    result = pl._unwind_partial_side(api, side, 75, {
        "hedge": {"is_api_accepted": True, "fill_confirmation": None},
        "short": {"is_api_accepted": True, "fill_confirmation": {"status": "REJECTED"}},
    })
    assert result["stage"] == "failed_unwind_no_price"
    assert api.calls == []  # never even attempted the close order without a real price


# ── _full_close_side ───────────────────────────────────────────────────────


def test_full_close_side_closes_both_legs(monkeypatch):
    monkeypatch.setattr(pl, "_leg_ltp", lambda api, exchange, token: 45.0)
    api = FakeApi()
    side = _side(sl_order_ids={"short": "SL1"})
    result = pl._full_close_side(api, side, 75)
    assert result["stage"] == "complete"
    call_names = [c[0] for c in api.calls]
    assert "cancel_order" in call_names  # resting SL canceled first
    place_calls = [c for c in api.calls if c[0] == "place_order"]
    assert len(place_calls) == 2
    assert place_calls[0][1]["buy_or_sell"] == pl.BUY   # short buyback first
    assert place_calls[1][1]["buy_or_sell"] == pl.SELL  # then hedge sell


# ── _unwind_ok ───────────────────────────────────────────────────────────


def test_unwind_ok_none_counts_as_ok():
    assert pl._unwind_ok(None) is True


def test_unwind_ok_complete_counts_as_ok():
    assert pl._unwind_ok({"stage": "complete"}) is True


def test_unwind_ok_false_on_any_failure_stage():
    assert pl._unwind_ok({"stage": "failed_close_short"}) is False


# ── wiring inside _try_enter_proton_overnight ──────────────────────────────


def _live_common(monkeypatch, **kw):
    api = _patch_common(monkeypatch, **kw)
    monkeypatch.setattr(pl, "LIVE_ENABLED", True)
    monkeypatch.setattr(pl, "check_account_margin", lambda api: (True, 10_000_000.0))
    monkeypatch.setattr(pl, "get_account_id", lambda: "ACC1")
    monkeypatch.setattr(pl, "fetch_span", lambda api, actid, positions: {"stat": "Ok"})
    monkeypatch.setattr(pl, "span_margin_required", lambda resp: 1000.0)
    return api


def test_put_entry_fails_and_auto_unwinds_returns_success_action(monkeypatch):
    _live_common(monkeypatch)
    monkeypatch.setattr(
        pl, "_orbiter_enter_legs",
        lambda api, side, qty, remarks_prefix: {"stage": "failed_hedge", "orders": {"hedge": {"is_api_accepted": False}}},
    )
    unwind_calls = []
    monkeypatch.setattr(
        pl, "_unwind_partial_side",
        lambda api, side, qty, orders: unwind_calls.append(side) or {"stage": "complete"},
    )
    result = pl._try_enter_proton_overnight(_state(), date(2026, 7, 20), IN_WINDOW)
    assert result["action"] == "ENTER_FAILED_PROTON_AUTO_UNWOUND"
    assert len(unwind_calls) == 1


def test_put_entry_fails_unwind_fails_halts_with_stranded_legs(monkeypatch):
    _live_common(monkeypatch)
    saved_state = {}
    monkeypatch.setattr(pl, "_save_state", lambda state: saved_state.update(state))
    monkeypatch.setattr(
        pl, "_orbiter_enter_legs",
        lambda api, side, qty, remarks_prefix: {"stage": "failed_hedge", "orders": {"hedge": {"is_api_accepted": False}}},
    )
    monkeypatch.setattr(pl, "_unwind_partial_side", lambda api, side, qty, orders: {"stage": "failed_close_hedge"})
    result = pl._try_enter_proton_overnight(_state(), date(2026, 7, 20), IN_WINDOW)
    assert result["action"] == "ENTER_FAILED_PROTON"
    assert "stranded_legs" in saved_state


def test_call_entry_fails_auto_unwinds_both_sides(monkeypatch):
    """The actual 2026-08-19 incident shape: put side's own entry succeeds
    (stage complete), call side's fails partway -- both must get unwound."""
    _live_common(monkeypatch)
    call_count = {"n": 0}

    def scripted_enter(api, side, qty, remarks_prefix):
        call_count["n"] += 1
        if call_count["n"] == 1:  # put
            return {"stage": "complete", "orders": {"hedge": {"is_api_accepted": True}, "short": {"is_api_accepted": True}},
                    "sl_orders": {"short": {"is_api_accepted": True, "norenordno": "SL1"}}}
        return {"stage": "failed_short_hedge_live",  # call
                "orders": {"hedge": {"is_api_accepted": True, "fill_confirmation": None},
                           "short": {"is_api_accepted": True, "fill_confirmation": {"status": "REJECTED"}}}}

    monkeypatch.setattr(pl, "_orbiter_enter_legs", scripted_enter)
    monkeypatch.setattr(pl, "register_reactive_hedge_close", lambda *a, **k: None)

    full_close_calls = []
    partial_unwind_calls = []
    monkeypatch.setattr(pl, "_full_close_side", lambda api, side, qty: full_close_calls.append(side) or {"stage": "complete"})
    monkeypatch.setattr(pl, "_unwind_partial_side", lambda api, side, qty, orders: partial_unwind_calls.append(side) or {"stage": "complete"})

    result = pl._try_enter_proton_overnight(_state(), date(2026, 7, 20), IN_WINDOW)

    assert result["action"] == "ENTER_PARTIAL_FAILED_PROTON_AUTO_UNWOUND"
    assert len(full_close_calls) == 1      # PUT side fully closed
    assert len(partial_unwind_calls) == 1  # CALL side's lone hedge unwound


def test_call_entry_fails_unwind_fails_halts_with_both_attempts_recorded(monkeypatch):
    _live_common(monkeypatch)
    call_count = {"n": 0}

    def scripted_enter(api, side, qty, remarks_prefix):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return {"stage": "complete", "orders": {"hedge": {"is_api_accepted": True}, "short": {"is_api_accepted": True}},
                    "sl_orders": {"short": {"is_api_accepted": True, "norenordno": "SL1"}}}
        return {"stage": "failed_short_hedge_live", "orders": {"hedge": {"is_api_accepted": True}, "short": {"is_api_accepted": False}}}

    monkeypatch.setattr(pl, "_orbiter_enter_legs", scripted_enter)
    monkeypatch.setattr(pl, "register_reactive_hedge_close", lambda *a, **k: None)
    monkeypatch.setattr(pl, "_full_close_side", lambda api, side, qty: {"stage": "complete"})
    monkeypatch.setattr(pl, "_unwind_partial_side", lambda api, side, qty, orders: {"stage": "failed_close_hedge"})

    saved_state = {}
    monkeypatch.setattr(pl, "_save_state", lambda state: saved_state.update(state))

    result = pl._try_enter_proton_overnight(_state(), date(2026, 7, 20), IN_WINDOW)

    assert result["action"] == "ENTER_PARTIAL_FAILED_PROTON"
    assert "stranded_legs" in saved_state
    assert "put_unwind_attempt" in saved_state["stranded_legs"]
    assert "call_unwind_attempt" in saved_state["stranded_legs"]
