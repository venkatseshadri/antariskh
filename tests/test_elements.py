"""Coverage for elements.py's shared OOP trader hierarchy (GenericTrader ->
DerivativesTrader -> OptionsTrader/FuturesTrader -> OvernightOptionsTrader/
IntradayOptionsTrader -> HydrogenTrader/ProtonTrader/NeutronTrader, plus
TraderFactory) — added 2026-08-07 alongside the Neutron migration. Before
this file, nothing tested the shared hierarchy directly: coverage only
existed indirectly, per-tier, through each tier's own orchestration tests
(test_proton_live_broker_path.py, test_try_enter_orbiter.py,
test_orbiter_monthly.py) — and those don't reach every branch (see the
"regression guard" section at the bottom, which caught real staleness).

Monkeypatches elements.py's own module-level broker-call references
(_place_leg, _place_resting_sl, _cancel_order, _cancel_resting_sl,
_check_account_margin, confirm_shoonya_fill, fill_rejected) directly rather
than building a FakeApi — these tests are about the shared class hierarchy's
OWN sequencing/gating logic, not any tier's specific broker wire format
(that's what test_proton_live_broker_path.py's FakeApi-based tests are for).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import elements as el  # noqa: E402
from monthly_ic_pilot import LiveOrderResult  # noqa: E402

BUY, SELL = el.BUY, el.SELL


def _ok(ordno="ORD1", raw=None):
    return LiveOrderResult(True, ordno, raw or {"stat": "Ok", "norenordno": ordno})


def _fail(raw=None):
    return LiveOrderResult(False, None, raw or {"stat": "Not_Ok"})


def _legs():
    return {
        "short": {"exchange": "NFO", "token": "1", "tsym": "SHORT_TSYM", "strike": 24000, "opt_type": "PE"},
        "hedge": {"exchange": "NFO", "token": "2", "tsym": "HEDGE_TSYM", "strike": 23900, "opt_type": "PE"},
    }


def _side(**overrides):
    side = {
        "legs": _legs(),
        "entry_credit": 10.0,
        "entry_short_ltp": 60.0,
        "entry_leg_prices": {},
        "dynamic_sl": 80.0,
    }
    side.update(overrides)
    return side


class FakePositionsApi:
    """Only implements get_positions() — the one broker call GenericTrader's
    verify_positions still makes directly (place/cancel/confirm/margin are
    monkeypatched at the elements module level, not called through api)."""

    def __init__(self, positions=None, raises=False):
        self._positions = positions if positions is not None else []
        self._raises = raises
        self.calls = 0

    def get_positions(self):
        self.calls += 1
        if self._raises:
            raise ConnectionError("broker down")
        return self._positions


def _patch_broker_calls(monkeypatch, place_leg=None, place_resting_sl=None, cancel_order=None,
                         cancel_resting_sl=None, check_account_margin=None, confirm_fill=None,
                         fill_rejected_fn=None):
    monkeypatch.setattr(el, "_place_leg", place_leg or (lambda *a, **k: _ok()))
    monkeypatch.setattr(el, "_place_resting_sl", place_resting_sl or (lambda *a, **k: _ok("SLORD1")))
    monkeypatch.setattr(el, "_cancel_order", cancel_order or (lambda *a, **k: _ok()))
    monkeypatch.setattr(el, "_cancel_resting_sl", cancel_resting_sl or (lambda *a, **k: {}))
    monkeypatch.setattr(el, "_check_account_margin", check_account_margin or (lambda *a, **k: (True, 500000.0, 500000.0)))
    monkeypatch.setattr(el, "confirm_shoonya_fill", confirm_fill or (lambda ordno, broker: {"norenordno": ordno, "reporttype": "Fill", "status": "COMPLETE"}))
    monkeypatch.setattr(el, "fill_rejected", fill_rejected_fn or (lambda fc: False))
    # verify_positions' own retry loop sleeps 1s between attempts — fine
    # normally, but a test that deliberately drives it into a mismatch would
    # otherwise cost ~2s each. No test here needs the real delay.
    monkeypatch.setattr(el._time_module, "sleep", lambda *_: None)


# ── Level 1: GenericTrader (broker-agnostic primitives) ─────────────────────


def test_paper_place_leg_records_and_returns_synthetic_ok():
    t = el.MockGenericTrader(api=None)
    r = t.place_leg(BUY, "NFO", "X", 75, 100.0, remarks="TEST")
    assert r.ok is True
    assert r.norenordno.startswith("PAPER_place_leg_")
    assert t.paper_orders[0]["call"] == "place_leg"


def test_paper_confirm_fill_returns_synthetic_complete_fill():
    t = el.MockGenericTrader(api=None)
    fc = t.confirm_fill("ANY")
    assert fc["reporttype"] == "Fill"


def test_paper_check_account_margin_returns_fixed_tuple():
    t = el.MockGenericTrader(api=None)
    assert t.check_account_margin() == (True, 500000.0, 500000.0)


def test_paper_verify_positions_shortcuts_true_without_touching_api():
    t = el.MockGenericTrader(api=None)
    result = t.verify_positions({"X": 75})
    assert result == {"position_ok": True, "qtys": {"X": 75}, "readable": True}


def test_live_verify_positions_match_on_first_attempt():
    api = FakePositionsApi(positions=[{"tsym": "X", "netqty": "75"}, {"tsym": "Y", "netqty": "-75"}])
    t = el.GenericTrader(api, mode="LIVE")
    result = t.verify_positions({"X": 75, "Y": -75})
    assert result == {"position_ok": True, "qtys": {"X": 75, "Y": -75}, "readable": True}
    assert api.calls == 1


def test_live_verify_positions_mismatch_after_3_retries(monkeypatch):
    monkeypatch.setattr(el._time_module, "sleep", lambda *_: None)
    api = FakePositionsApi(positions=[])  # never matches
    t = el.GenericTrader(api, mode="LIVE")
    result = t.verify_positions({"X": 75})
    assert result["position_ok"] is False
    assert api.calls == 3  # exhausts all 3 attempts before giving up


def test_live_verify_positions_recovers_on_a_later_attempt(monkeypatch):
    """The exact real-incident shape (2026-08-06 10:15): the short leg is
    still settling on attempt 1, genuinely filled by attempt 2. Must not
    report a mismatch just because the FIRST read was too early."""
    monkeypatch.setattr(el._time_module, "sleep", lambda *_: None)
    calls = {"n": 0}

    class SlowApi:
        def get_positions(self):
            calls["n"] += 1
            return [] if calls["n"] == 1 else [{"tsym": "X", "netqty": "75"}]

    t = el.GenericTrader(SlowApi(), mode="LIVE")
    result = t.verify_positions({"X": 75})
    assert result["position_ok"] is True
    assert calls["n"] == 2


def test_live_verify_positions_unreadable_on_broker_exception(monkeypatch):
    monkeypatch.setattr(el._time_module, "sleep", lambda *_: None)
    api = FakePositionsApi(raises=True)
    t = el.GenericTrader(api, mode="LIVE")
    result = t.verify_positions({"X": 75})
    assert result == {"position_ok": False, "qtys": {"X": 0}, "readable": False}


def test_replace_resting_sl_order_no_old_ordno_just_places(monkeypatch):
    placed = []
    _patch_broker_calls(monkeypatch, place_resting_sl=lambda *a, **k: placed.append(1) or _ok("NEW1"))
    t = el.GenericTrader(None, mode="LIVE")
    result = t.replace_resting_sl_order(None, BUY, "NFO", "X", 75, 90.0, "TEST")
    assert result["stage"] == "complete"
    assert result["new_ordno"] == "NEW1"
    assert result["cancel"] is None


def test_replace_resting_sl_order_cancel_fails_stops_before_placing(monkeypatch):
    """2026-08-07 fix: a failed cancel must NOT be followed by a new
    placement — that would leave two live resting SL orders on one leg
    (no OCO on Shoonya options)."""
    placed = []
    _patch_broker_calls(
        monkeypatch,
        cancel_order=lambda *a, **k: _fail(),
        place_resting_sl=lambda *a, **k: placed.append(1) or _ok("NEW1"),
    )
    t = el.GenericTrader(None, mode="LIVE")
    result = t.replace_resting_sl_order("OLD1", BUY, "NFO", "X", 75, 90.0, "TEST")
    assert result["stage"] == "failed_cancel_old_sl"
    assert placed == []  # never reached the placement call


def test_replace_resting_sl_order_place_fails_then_retries_and_succeeds(monkeypatch):
    attempts = {"n": 0}

    def scripted_place(*a, **k):
        attempts["n"] += 1
        return _fail() if attempts["n"] == 1 else _ok("RETRY1")

    _patch_broker_calls(monkeypatch, cancel_order=lambda *a, **k: _ok(), place_resting_sl=scripted_place)
    t = el.GenericTrader(None, mode="LIVE")
    result = t.replace_resting_sl_order("OLD1", BUY, "NFO", "X", 75, 90.0, "TEST")
    assert result["stage"] == "complete"
    assert result["new_ordno"] == "RETRY1"
    assert attempts["n"] == 2


def test_replace_resting_sl_order_place_fails_twice_reports_failed(monkeypatch):
    _patch_broker_calls(monkeypatch, cancel_order=lambda *a, **k: _ok(), place_resting_sl=lambda *a, **k: _fail())
    t = el.GenericTrader(None, mode="LIVE")
    result = t.replace_resting_sl_order("OLD1", BUY, "NFO", "X", 75, 90.0, "TEST")
    assert result["stage"] == "failed_replace"
    assert result["new_ordno"] is None


# ── Level 3: OptionsTrader (2-leg spread sequencing, shared by all tiers) ───


def test_verify_real_entry_paper_shortcut_pins_margin_after_to_margin_before():
    t = el.MockOptionsTrader(api=None)
    result = t.verify_real_entry(_legs(), 75, margin_before=12345.0)
    assert result["position_ok"] is True
    assert result["margin_after"] == 12345.0


def test_verify_real_entry_live_relabels_hedge_and_short_qtys(monkeypatch):
    _patch_broker_calls(monkeypatch)
    api = FakePositionsApi(positions=[
        {"tsym": "HEDGE_TSYM", "netqty": "75"}, {"tsym": "SHORT_TSYM", "netqty": "-75"},
    ])
    t = el.OptionsTrader(api, mode="LIVE")
    result = t.verify_real_entry(_legs(), 75, margin_before=100000.0)
    assert result["position_ok"] is True
    assert result["hedge_qty"] == 75
    assert result["short_qty"] == -75


def test_enter_side_stops_immediately_if_hedge_fails(monkeypatch):
    """Never sell the naked short if the protective hedge didn't go through."""
    _patch_broker_calls(monkeypatch, place_leg=lambda *a, **k: _fail())
    t = el.OptionsTrader(None, mode="LIVE")
    result = t.enter_side(_side(), 75, "TEST")
    assert result["stage"] == "failed_hedge"
    assert "short" not in result["orders"]


def test_enter_side_stops_before_resting_sl_if_short_fails(monkeypatch):
    calls = {"n": 0}

    def scripted(*a, **k):
        calls["n"] += 1
        return _ok("H1") if calls["n"] == 1 else _fail()

    _patch_broker_calls(monkeypatch, place_leg=scripted)
    t = el.OptionsTrader(None, mode="LIVE")
    result = t.enter_side(_side(), 75, "TEST")
    assert result["stage"] == "failed_short_hedge_live"
    assert "short" not in result["sl_orders"]


def test_enter_side_ws_confirmed_skips_position_verify_and_completes(monkeypatch):
    _patch_broker_calls(monkeypatch)  # default confirm_fill returns Fill for both legs
    t = el.OptionsTrader(None, mode="LIVE")
    result = t.enter_side(_side(), 75, "TEST")
    assert result["stage"] == "complete"
    assert "position_verify" not in result
    assert result["sl_orders"]["short"]["ok"] is True


def test_enter_side_ws_not_confirmed_falls_back_to_position_verify_and_completes(monkeypatch):
    _patch_broker_calls(monkeypatch, confirm_fill=lambda ordno, broker: None)  # WS never confirms
    api = FakePositionsApi(positions=[
        {"tsym": "HEDGE_TSYM", "netqty": "75"}, {"tsym": "SHORT_TSYM", "netqty": "-75"},
    ])
    t = el.OptionsTrader(api, mode="LIVE")
    result = t.enter_side(_side(), 75, "TEST")
    assert result["stage"] == "complete"
    assert result["position_verify"]["position_ok"] is True


def test_enter_side_naked_leg_mismatch_when_only_one_side_real(monkeypatch):
    _patch_broker_calls(monkeypatch, confirm_fill=lambda ordno, broker: None)
    api = FakePositionsApi(positions=[{"tsym": "HEDGE_TSYM", "netqty": "75"}])  # short missing
    t = el.OptionsTrader(api, mode="LIVE")
    result = t.enter_side(_side(), 75, "TEST")
    assert result["stage"] == "failed_naked_leg_position_mismatch"


def test_enter_side_phantom_fill_when_neither_leg_real(monkeypatch):
    _patch_broker_calls(monkeypatch, confirm_fill=lambda ordno, broker: None)
    api = FakePositionsApi(positions=[])
    t = el.OptionsTrader(api, mode="LIVE")
    result = t.enter_side(_side(), 75, "TEST")
    assert result["stage"] == "failed_phantom_fill_no_real_position"


def test_enter_side_flags_sl_failure_after_position_is_already_live(monkeypatch):
    """The most dangerous gap: both legs filled for real, but the resting SL
    failed. Must be surfaced as a distinct stage, never silently 'complete'."""
    _patch_broker_calls(monkeypatch, place_resting_sl=lambda *a, **k: _fail())
    t = el.OptionsTrader(None, mode="LIVE")
    result = t.enter_side(_side(), 75, "TEST")
    assert result["stage"] == "complete_but_sl_failed"
    assert result["orders"]["hedge"]["ok"] and result["orders"]["short"]["ok"]


def test_exit_side_cancels_sl_then_closes_short_before_hedge(monkeypatch):
    order_of_actions = []

    def scripted_place(api, action, *a, **k):
        order_of_actions.append(action)
        return _ok()

    _patch_broker_calls(
        monkeypatch,
        cancel_resting_sl=lambda *a, **k: order_of_actions.append("cancel_sl") or {},
        place_leg=scripted_place,
    )
    t = el.OptionsTrader(None, mode="LIVE")
    side = _side(sl_order_ids={"short": "SLORD1"})
    result = t.exit_side(side, 75, {"short": 55.0, "hedge": 35.0}, "TEST")
    assert result["stage"] == "complete"
    assert order_of_actions == ["cancel_sl", BUY, SELL]


def test_exit_side_stops_if_short_buyback_fails(monkeypatch):
    _patch_broker_calls(monkeypatch, place_leg=lambda *a, **k: _fail())
    t = el.OptionsTrader(None, mode="LIVE")
    result = t.exit_side(_side(), 75, {"short": 55.0, "hedge": 35.0}, "TEST")
    assert result["stage"] == "failed_close_short"


def test_exit_side_retry_does_not_double_close_already_closed_leg(monkeypatch):
    """short closes successfully, hedge fails (partial close). A retry with
    the same `side` dict must not re-place the short a second time."""
    calls = {"n": 0}

    def scripted(api, action, *a, **k):
        calls["n"] += 1
        return _ok("S1") if action == BUY else _fail()

    _patch_broker_calls(monkeypatch, place_leg=scripted)
    t = el.OptionsTrader(None, mode="LIVE")
    side = _side()
    first = t.exit_side(side, 75, {"short": 55.0, "hedge": 35.0}, "TEST")
    assert first["stage"] == "failed_close_hedge"
    assert side["legs_closed"]["short"] == "S1"

    second_calls = {"n": 0}

    def scripted2(api, action, *a, **k):
        second_calls["n"] += 1
        return _ok("H1")

    monkeypatch.setattr(el, "_place_leg", scripted2)
    second = t.exit_side(side, 75, {"short": 55.0, "hedge": 35.0}, "TEST")
    assert second["stage"] == "complete"
    assert second["orders"]["short"]["skipped_already_closed"] is True
    assert second_calls["n"] == 1  # only the hedge leg was placed, not short again


def test_replace_resting_sl_writes_new_ordno_back_into_side(monkeypatch):
    _patch_broker_calls(monkeypatch, place_resting_sl=lambda *a, **k: _ok("NEWSL1"))
    t = el.OptionsTrader(None, mode="LIVE")
    side = _side(sl_order_ids={"short": "OLDSL1"})
    t.replace_resting_sl(side, 75, 95.0, "TEST")
    assert side["sl_order_ids"]["short"] == "NEWSL1"


# ── Level 4: tier leaves — class attributes each live orchestrator relies on ─


def test_hydrogen_trader_attributes_match_live_config():
    assert el.HydrogenTrader.PRODUCT_TYPE == "NRML"
    assert el.HydrogenTrader.EXPIRY_CADENCE == "WEEKLY"
    assert el.HydrogenTrader.STRIKE_METHOD == "WING_COUNT"
    assert el.HydrogenTrader.WING_STRIKES == 2
    assert el.HydrogenTrader.BROKER is None  # env-selected, must be passed explicitly


def test_proton_trader_attributes_match_live_config():
    assert el.ProtonTrader.BROKER == "SHOONYA"
    assert el.ProtonTrader.EXPIRY_CADENCE == "WEEKLY"
    assert el.ProtonTrader.STRIKE_METHOD == "DELTA_TARGET"
    assert el.ProtonTrader.TARGET_DELTA == {"NIFTY": 0.25, "SENSEX": 0.20}


def test_neutron_trader_attributes_match_live_config():
    assert el.NeutronTrader.PRODUCT_TYPE == "NRML"
    assert el.NeutronTrader.EXPIRY_CADENCE == "MONTHLY"
    assert el.NeutronTrader.STRIKE_METHOD == "WING_COUNT"
    assert el.NeutronTrader.WING_STRIKES == 4  # widened from 2, 2026-08-07 — see monthly_ic_pilot_orbiter.py
    assert el.NeutronTrader.BROKER is None  # env-selected (NEUTRON_BROKER), must be passed explicitly


def test_factory_resolves_all_three_live_tiers_uniquely():
    h = el.TraderFactory.create(None, product_type="NRML", cadence="WEEKLY", strike_method="WING_COUNT", broker="FLATTRADE", mode="PAPER")
    p = el.TraderFactory.create(None, product_type="NRML", cadence="WEEKLY", strike_method="DELTA_TARGET", mode="PAPER")
    n = el.TraderFactory.create(None, product_type="NRML", cadence="MONTHLY", strike_method="WING_COUNT", broker="FLATTRADE", mode="PAPER")
    assert type(h) is el.HydrogenTrader
    assert type(p) is el.ProtonTrader
    assert type(n) is el.NeutronTrader


def test_factory_unknown_key_raises_value_error():
    try:
        el.TraderFactory.create(None, product_type="MIS", cadence="DAILY", strike_method="DELTA_TARGET")
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_factory_mode_paper_returns_real_class_paper_safe():
    """mode='PAPER' on the factory must return the REAL tier class (not a
    Mock*), just paper-safe — Mock* classes exist for direct unit tests,
    not as what production code should ever ask the factory for."""
    t = el.TraderFactory.create(None, product_type="NRML", cadence="MONTHLY", strike_method="WING_COUNT", broker="FLATTRADE", mode="PAPER")
    assert type(t) is el.NeutronTrader
    assert t.mode == "PAPER"


# ── describe_hooks() — the introspected hook-point contract, consumed by ────
# docs/HOOK_POINTS.md and meant for an agent/LLM to query before attaching
# a hook. Guards against a method silently losing its @hookable tag, or the
# 13-count drifting without anyone noticing.


def test_describe_hooks_returns_all_13_hook_points_with_correct_owners():
    hooks = el.describe_hooks()
    assert len(hooks) == 13
    by_method = {h["method"]: h for h in hooks}
    assert by_method["enter_side"]["owner_class"] == "OptionsTrader"
    assert by_method["enter_side"]["params"] == ["side", "qty", "remarks_prefix"]
    assert by_method["check_account_margin"]["owner_class"] == "GenericTrader"
    assert by_method["check_account_margin"]["params"] == []
    assert by_method["roll_leg"]["owner_class"] == "OptionsTrader"


def test_describe_hooks_omits_non_hookable_methods():
    methods = {h["method"] for h in el.describe_hooks()}
    assert "__init__" not in methods
    assert "_paper_result" not in methods  # GenericTrader helper, not @hookable


# ── close_hedge_only — WS-reactive hedge-close, no new close primitive ──────


def test_close_hedge_only_skips_short_places_only_hedge(monkeypatch):
    _patch_broker_calls(monkeypatch)
    t = el.OptionsTrader(None, mode="LIVE")
    side = _side()
    result = el.close_hedge_only(t, side, 75, 42.5, "REACTIVE_TEST")
    assert result["stage"] == "complete"
    assert result["orders"]["short"]["skipped_already_closed"] is True
    assert result["orders"]["hedge"]["ok"] is True
    assert side["legs_closed"]["short"] == "SL_FIRED_EXTERNALLY"


def test_close_hedge_only_places_exactly_one_real_order(monkeypatch):
    placed = []

    def track_place_leg(*a, **k):
        placed.append(a)
        return _ok()

    _patch_broker_calls(monkeypatch, place_leg=track_place_leg)
    t = el.OptionsTrader(None, mode="LIVE")
    result = el.close_hedge_only(t, _side(), 75, 42.5, "REACTIVE_TEST")
    assert result["stage"] == "complete"
    assert len(placed) == 1  # only the hedge leg, never a second attempt at the short


def test_close_hedge_only_hedge_close_price_is_the_one_passed_in(monkeypatch):
    seen_prices = []

    def track_place_leg(api, action, exchange, tsym, qty, price, remarks, token=None):
        seen_prices.append(price)
        return _ok()

    _patch_broker_calls(monkeypatch, place_leg=track_place_leg)
    t = el.OptionsTrader(None, mode="LIVE")
    el.close_hedge_only(t, _side(), 75, 99.9, "REACTIVE_TEST")
    assert seen_prices == [99.9]


# ── Regression guard: each live orchestrator file's own _get_trader() ───────
# wiring actually resolves — catches a typo'd product_type/cadence/
# strike_method string in any of the three production files before it ever
# reaches a live cron tick. Constructing with api=None touches nothing at
# the broker (GenericTrader.__init__ never calls api).


def test_hydrogen_ic_pilot_orbiter_wiring_resolves_hydrogen_trader():
    import hydrogen_ic_pilot_orbiter as hy
    t = hy._get_trader(None)
    assert type(t) is el.HydrogenTrader


def test_proton_live_wiring_resolves_proton_trader():
    import proton_live as pl
    t = pl._get_trader(None)
    assert type(t) is el.ProtonTrader


def test_monthly_ic_pilot_orbiter_wiring_resolves_neutron_trader():
    import monthly_ic_pilot_orbiter as mo
    t = mo._get_trader(None)
    assert type(t) is el.NeutronTrader
