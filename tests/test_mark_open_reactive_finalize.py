"""Coverage for _mark_open's reconciliation block — added 2026-08-08
alongside teaching it to recognize a side the WS-reactive hedge-close
already closed (side["reactively_closed"], written by feed.py) and
finalize it cleanly instead of halting for a human. The pre-existing
halt-for-human path (no reactively_closed marker) must be completely
unchanged -- this is the safety net for cases the reactive path didn't
catch (feed.py down, hedge close failed, etc), and NEUTRON+ has a real
open position depending on it working exactly as before."""
from datetime import date, datetime

import pandas as pd
import pytest

import neutron.archive.monthly_ic_pilot_orbiter as mio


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
        "expiry": "2026-08-25",
        "entry_ts": "2026-08-06T09:20:00",
        "lot_size": 65,
        "call": call,
        "put": put,
    }


@pytest.fixture(autouse=True)
def _patch_common(monkeypatch):
    monkeypatch.setattr(mio, "LIVE_ENABLED", True)
    monkeypatch.setattr(mio, "fo_market_is_open", lambda now: True)
    monkeypatch.setattr(mio, "get_broker_session", lambda broker: object())
    monkeypatch.setattr(mio, "_read_enriched_row", lambda instrument, today: None)
    # _price_side falls back to Black-Scholes when no broker quote path is
    # wired for this fake api -- keep it deterministic and simple.
    monkeypatch.setattr(mio, "_price_side", lambda side, S, T: (10.0, "bs_fallback", None))


def test_non_reactive_side_still_halts_exactly_as_before(monkeypatch):
    """Regression guard: the pre-existing safety net must be unchanged."""
    monkeypatch.setattr(mio, "resting_sl_fired_unreconciled", lambda api, tsym: True)
    cycle = _cycle(call=_side())
    result = mio._mark_open("NIFTY", cycle, _closes(), date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))
    assert result["action"] == "HALT_STRANDED_LEGS"
    assert result["stranded_legs"]["reason"] == "resting_sl_fired_unreconciled"
    assert result["stranded_legs"]["side"] == "call"


def test_reactively_closed_side_finalizes_instead_of_halting(monkeypatch):
    monkeypatch.setattr(mio, "resting_sl_fired_unreconciled", lambda api, tsym: True)
    cycle = _cycle(call=_side(reactively_closed={"hedge_close_norenordno": "H_CLOSE1", "hedge_close_ok": True}))
    result = mio._mark_open("NIFTY", cycle, _closes(), date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))

    assert result["action"] == "EXIT"
    assert cycle["call"] is None
    exit_events = [e for e in result["exits"] if e.get("reason") == "REACTIVE_SL_FIRE_FINALIZED"]
    assert len(exit_events) == 1
    assert exit_events[0]["side"] == "call"
    assert exit_events[0]["hedge_close"]["hedge_close_norenordno"] == "H_CLOSE1"


def test_mixed_one_reactive_one_not_finalizes_one_halts_on_other(monkeypatch):
    """Both sides' SLs fired; only 'call' was reactively closed. The
    reconciliation loop must halt on the FIRST non-reactive side it hits
    (put, checked first per the ('put','call') iteration order) rather than
    silently finalizing everything."""
    monkeypatch.setattr(mio, "resting_sl_fired_unreconciled", lambda api, tsym: True)
    cycle = _cycle(
        put=_side(sl_order_ids={"short": "SL_PUT"}),
        call=_side(sl_order_ids={"short": "SL_CALL"}, reactively_closed={"hedge_close_norenordno": "H2"}),
    )
    result = mio._mark_open("NIFTY", cycle, _closes(), date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))
    assert result["action"] == "HALT_STRANDED_LEGS"
    assert result["stranded_legs"]["side"] == "put"


def test_side_without_sl_order_ids_is_untouched_by_reconciliation(monkeypatch):
    """A side with no resting SL tracked at all (never armed) must not be
    checked for reconciliation -- same as before this change."""
    calls = []
    monkeypatch.setattr(mio, "resting_sl_fired_unreconciled", lambda api, tsym: calls.append(tsym) or False)
    cycle = _cycle(call=_side(sl_order_ids={}))
    mio._mark_open("NIFTY", cycle, _closes(), date(2026, 8, 8), datetime(2026, 8, 8, 10, 0))
    assert calls == []
