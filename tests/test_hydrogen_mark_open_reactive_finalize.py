"""Coverage for hydrogen_ic_pilot_orbiter.py's _mark_open reconciliation
block — same fix as monthly_ic_pilot_orbiter.py's (test_mark_open_reactive_
finalize.py), added 2026-08-08. HYDROGEN+ is cron-active but still
LIVE_ENABLED=False (paper only) as of this commit, so this is inert in
production today — built now so it's ready and tested the moment
HYDROGEN_LIVE_TRADING flips on, not patched in under pressure later."""
from datetime import date, datetime

import pandas as pd
import pytest

import hydrogen_ic_pilot_orbiter as hio


def _closes():
    idx = pd.date_range("2026-07-01", periods=40, freq="D").date
    return pd.Series([24000.0 + i for i in range(40)], index=idx)


def _side(sl_order_ids=None, reactively_closed=None):
    side = {
        "legs": {
            "short": {"exchange": "NFO", "tsym": "SHORT_TSYM", "strike": 25300, "opt_type": "CE"},
            "hedge": {"exchange": "NFO", "tsym": "HEDGE_TSYM", "strike": 25400, "opt_type": "CE"},
        },
        "short_k": 25300, "hedge_k": 25400, "opt_type": "CE",
        "entry_credit": 13.85, "sigma": 0.15,
        "sl_order_ids": sl_order_ids if sl_order_ids is not None else {"short": "SL1"},
    }
    if reactively_closed is not None:
        side["reactively_closed"] = reactively_closed
    return side


def _cycle(call=None, put=None):
    return {
        "expiry": "2026-08-14",
        "entry_ts": "2026-08-06T09:20:00",
        "lot_size": 65,
        "call": call,
        "put": put,
    }


@pytest.fixture(autouse=True)
def _patch_common(monkeypatch):
    monkeypatch.setattr(hio, "LIVE_ENABLED", True)
    monkeypatch.setattr(hio, "fo_market_is_open", lambda now: True)
    monkeypatch.setattr(hio, "get_broker_session", lambda broker: object())
    monkeypatch.setattr(hio, "_read_enriched_row", lambda instrument, today: None)
    monkeypatch.setattr(hio, "_price_side", lambda side, S, T: (10.0, "bs_fallback", None))


def test_non_reactive_side_still_halts_exactly_as_before(monkeypatch):
    monkeypatch.setattr(hio, "resting_sl_fired_unreconciled", lambda api, tsym: True)
    cycle = _cycle(call=_side())
    result = hio._mark_open("NIFTY", cycle, _closes(), date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))
    assert result["action"] == "HALT_STRANDED_LEGS"
    assert result["stranded_legs"]["reason"] == "resting_sl_fired_unreconciled"
    assert result["stranded_legs"]["side"] == "call"


def test_reactively_closed_side_finalizes_instead_of_halting(monkeypatch):
    monkeypatch.setattr(hio, "resting_sl_fired_unreconciled", lambda api, tsym: True)
    cycle = _cycle(call=_side(reactively_closed={"hedge_close_norenordno": "H_CLOSE1", "hedge_close_ok": True}))
    result = hio._mark_open("NIFTY", cycle, _closes(), date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))

    assert result["action"] == "EXIT"
    assert cycle["call"] is None
    exit_events = [e for e in result["exits"] if e.get("reason") == "REACTIVE_SL_FIRE_FINALIZED"]
    assert len(exit_events) == 1
    assert exit_events[0]["side"] == "call"


def test_mixed_one_reactive_one_not_finalizes_one_halts_on_other(monkeypatch):
    monkeypatch.setattr(hio, "resting_sl_fired_unreconciled", lambda api, tsym: True)
    cycle = _cycle(
        put=_side(sl_order_ids={"short": "SL_PUT"}),
        call=_side(sl_order_ids={"short": "SL_CALL"}, reactively_closed={"hedge_close_norenordno": "H2"}),
    )
    result = hio._mark_open("NIFTY", cycle, _closes(), date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))
    assert result["action"] == "HALT_STRANDED_LEGS"
    assert result["stranded_legs"]["side"] == "put"


def test_side_without_sl_order_ids_is_untouched_by_reconciliation(monkeypatch):
    calls = []
    monkeypatch.setattr(hio, "resting_sl_fired_unreconciled", lambda api, tsym: calls.append(tsym) or False)
    cycle = _cycle(call=_side(sl_order_ids={}))
    hio._mark_open("NIFTY", cycle, _closes(), date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))
    assert calls == []
