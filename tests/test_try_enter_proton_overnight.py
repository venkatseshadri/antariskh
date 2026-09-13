"""Coverage for proton_live.py's _try_enter_proton_overnight — PROTON's actual live
entry path since the 2026-08-13 redesign (see proton_redesign_20260813 memory).
Replaces _try_enter_orbiter as the use_orbiter=True entry call site; that function and
its own test_try_enter_orbiter.py tests are left untouched (still defined, still valid,
just no longer wired into run_live_once for PROTON).

Strategy: same monkeypatch-every-dependency approach as test_try_enter_orbiter.py, but
targeting the real functions this path calls (_short_rv/_short_median_rv, not
trailing_rv/trailing_median_rv — the whole point of the redesign was moving off the
20d/126d monthly-calibrated window)."""
from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

import proton_live as pl
from test_proton_live_broker_path import FakeApi

FRIDAY = date(2026, 7, 24)      # a real Friday
MONDAY = date(2026, 7, 20)      # a real Monday, entry window inside
# Window is 15:15-15:45 (widened 2026-08-13 same day as the redesign shipped, after
# realizing the original 14:45-15:15 predated market close entirely — see NSE's CAS
# rollout note in proton_live.py's PROTON_ENTRY_WINDOW_START/END comment).
IN_WINDOW = datetime(2026, 7, 20, 15, 30)
BEFORE_WINDOW = datetime(2026, 7, 20, 15, 0)
FRIDAY_IN_WINDOW = datetime(2026, 7, 24, 15, 30)


def _closes():
    idx = pd.date_range("2026-06-01", periods=30, freq="D").date
    return pd.Series([24000.0 + i for i in range(30)], index=idx)


def _state():
    return {"open_position": None, "orbiter_position": None}


def _patch_common(monkeypatch, api=None, nifty_expiry=date(2026, 7, 21), sensex_expiry=date(2026, 7, 23),
                   nucleus_ceiling=10_000_000.0, quote=50.0):
    api = api or FakeApi()
    monkeypatch.setattr(pl, "combined_daily_closes", lambda index: _closes())
    monkeypatch.setattr(pl, "_short_rv", lambda closes, today: 0.15)
    monkeypatch.setattr(pl, "_short_median_rv", lambda closes, today: 0.10)
    monkeypatch.setattr(
        pl, "resolve_weekly_expiry",
        lambda index, now: nifty_expiry if index == "NIFTY" else sensex_expiry,
    )
    monkeypatch.setattr(
        pl, "_orbiter_resolve_two_legs",
        lambda expiry, s0, short_k, hedge_k, opt_type, index: {
            "short": {"exchange": "NFO", "token": "1", "tsym": f"{index}_S", "strike": short_k, "opt_type": opt_type},
            "hedge": {"exchange": "NFO", "token": "2", "tsym": f"{index}_H", "strike": hedge_k, "opt_type": opt_type},
        },
    )
    monkeypatch.setattr(pl, "_leg_ltp", lambda api, exchange, token: quote)
    monkeypatch.setattr(pl, "_nucleus_ceiling", lambda tier="T3_HYDROGEN": (nucleus_ceiling, None))
    monkeypatch.setattr(pl, "_shoonya_session", lambda: api)
    monkeypatch.setattr(pl, "broker_confirms_flat", lambda api, state: True)
    monkeypatch.setattr(pl, "_save_state", lambda state: None)
    monkeypatch.setattr(pl, "_log_ledger", lambda event: None)
    return api


def test_outside_entry_window_skips_before_any_broker_call(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("should not be called — entry-window gate must short-circuit first")
    monkeypatch.setattr(pl, "_shoonya_session", _boom)
    monkeypatch.setattr(pl, "combined_daily_closes", _boom)

    result = pl._try_enter_proton_overnight(_state(), MONDAY, BEFORE_WINDOW)
    assert result["action"] == "SKIP_NO_EVENT"
    assert result["reason"] == "outside_entry_window"


def test_friday_skips_before_any_broker_call(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("should not be called — Friday gate must short-circuit first")
    monkeypatch.setattr(pl, "_shoonya_session", _boom)
    monkeypatch.setattr(pl, "combined_daily_closes", _boom)

    result = pl._try_enter_proton_overnight(_state(), FRIDAY, FRIDAY_IN_WINDOW)
    assert result["action"] == "SKIP_NO_EVENT"
    assert result["reason"] == "friday_deferred"


def test_zero_dte_falls_through_to_the_other_index_not_a_blanket_skip(monkeypatch):
    """Real case: Thursday evening, SENSEX's own weekly contract expires THAT day (0DTE)
    — the naive 'nearest expiry' read would pick SENSEX every time since 0 < anything,
    permanently skipping Thursday nights. Confirmed behavior: fall through to NIFTY
    (whatever DTE it happens to be) instead of skipping the night entirely."""
    _patch_common(monkeypatch, nifty_expiry=date(2026, 7, 28), sensex_expiry=MONDAY)  # sensex 0DTE
    result = pl._try_enter_proton_overnight(_state(), MONDAY, IN_WINDOW)
    assert result["action"] == "ENTER_TRIGGER_PROTON"
    assert result["index"] == "NIFTY"


def test_both_indices_zero_dte_skips():
    """Degenerate case (e.g. holiday-shifted expiries colliding) — nothing left to
    fall through to, must skip cleanly rather than error."""
    import pytest as _pytest
    monkeypatch = _pytest.MonkeyPatch()
    try:
        _patch_common(monkeypatch, nifty_expiry=MONDAY, sensex_expiry=MONDAY)
        result = pl._try_enter_proton_overnight(_state(), MONDAY, IN_WINDOW)
        assert result["action"] == "SKIP_NO_EVENT"
        assert result["reason"] == "zero_dte_excluded"
    finally:
        monkeypatch.undo()


def test_low_vol_no_longer_blocks_entry(monkeypatch):
    """rv<=median gate removed 2026-08-13 -- backtested against PROTON's own ROI-tight
    wing, low-vol nights are still net POSITIVE (just smaller than elevated-vol nights),
    unlike NEUTRON+'s wider structure where low-vol is genuinely negative. A low rv
    relative to its median must no longer block entry."""
    _patch_common(monkeypatch)
    monkeypatch.setattr(pl, "_short_rv", lambda closes, today: 0.05)
    monkeypatch.setattr(pl, "_short_median_rv", lambda closes, today: 0.20)  # rv <= med
    result = pl._try_enter_proton_overnight(_state(), MONDAY, IN_WINDOW)
    assert result["action"] == "ENTER_TRIGGER_PROTON"


def test_missing_rv_data_still_skips(monkeypatch):
    """The only remaining vol-related gate: rv itself must be computable (it's a real
    pricing input to delta_strike), median is no longer required at all."""
    _patch_common(monkeypatch)
    monkeypatch.setattr(pl, "_short_rv", lambda closes, today: float("nan"))
    result = pl._try_enter_proton_overnight(_state(), MONDAY, IN_WINDOW)
    assert result is None


def test_lot_count_respects_ceiling_below_the_safety_cap(monkeypatch):
    # quote=50 both legs of both sides -> credit=0 each side -> required_margin_per_lot
    # = wing(50 for NIFTY) * lot_size(65) = 3250. PROTON_MAX_LOTS_SAFETY_CAP is 1 (2026-08-13,
    # capped after the real live-margin incident) -- exactly enough for 1 lot, no more.
    _patch_common(monkeypatch, nucleus_ceiling=3250.0, quote=50.0)
    result = pl._try_enter_proton_overnight(_state(), MONDAY, IN_WINDOW)
    assert result["action"] == "ENTER_TRIGGER_PROTON"
    assert result["lots"] == 1


def test_refuses_entry_when_ceiling_is_short_of_even_one_lot(monkeypatch):
    _patch_common(monkeypatch, nucleus_ceiling=3000.0, quote=50.0)  # < 3250 needed for 1 lot
    result = pl._try_enter_proton_overnight(_state(), MONDAY, IN_WINDOW)
    assert result["action"] == "REFUSE_ENTRY"
    assert result["reason"] == "nucleus_ceiling_check_failed"


def test_lot_count_capped_at_safety_cap(monkeypatch):
    _patch_common(monkeypatch, nucleus_ceiling=10_000_000.0, quote=50.0)
    result = pl._try_enter_proton_overnight(_state(), MONDAY, IN_WINDOW)
    assert result["action"] == "ENTER_TRIGGER_PROTON"
    assert result["lots"] == pl.PROTON_MAX_LOTS_SAFETY_CAP


def test_entry_retry_cap_skips_after_max_failures_same_day(monkeypatch):
    """2026-08-24 incident: 25 identical entry attempts in one day, all failing the
    same way, all self-unwound (correctly) but with no backoff -- pure slippage
    bleed for 20+ minutes. Once today's failure count hits the cap, further ticks
    must skip before touching the broker at all, same as the window/Friday gates."""
    def _boom(*a, **kw):
        raise AssertionError("should not be called -- retry-cap gate must short-circuit first")
    monkeypatch.setattr(pl, "_shoonya_session", _boom)
    monkeypatch.setattr(pl, "combined_daily_closes", _boom)

    state = _state()
    state["proton_entry_failures"] = {"date": MONDAY.isoformat(), "count": pl.PROTON_MAX_ENTRY_FAILURES_PER_DAY}
    result = pl._try_enter_proton_overnight(state, MONDAY, IN_WINDOW)
    assert result["action"] == "SKIP_NO_EVENT"
    assert result["reason"] == "entry_retry_limit_reached_today"


def test_entry_retry_cap_does_not_carry_over_to_a_new_day(monkeypatch):
    _patch_common(monkeypatch, nucleus_ceiling=10_000_000.0, quote=50.0)
    state = _state()
    state["proton_entry_failures"] = {"date": FRIDAY.isoformat(), "count": pl.PROTON_MAX_ENTRY_FAILURES_PER_DAY}
    result = pl._try_enter_proton_overnight(state, MONDAY, IN_WINDOW)
    assert result["action"] == "ENTER_TRIGGER_PROTON"


def test_dry_run_places_both_sides_together_no_directional_staging(monkeypatch):
    state = _state()
    _patch_common(monkeypatch, nucleus_ceiling=10_000_000.0, quote=50.0)
    result = pl._try_enter_proton_overnight(state, MONDAY, IN_WINDOW)

    assert result["action"] == "ENTER_TRIGGER_PROTON"
    assert result["dry_run"] is True
    pos = state["orbiter_position"]
    assert pos is not None
    assert pos["put"] is not None and pos["call"] is not None, (
        "both sides must be populated from entry — no DIRECTIONAL_ANCHOR/None-opposite-"
        "side staging, that staged-entry design was removed in the 2026-08-13 redesign"
    )
    assert pos["phase"] == "CONSOLIDATION"
    assert pos["index"] == "NIFTY"
