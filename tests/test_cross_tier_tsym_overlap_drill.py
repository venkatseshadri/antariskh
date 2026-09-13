"""Drill (2026-08-11): NEUTRON+ and HYDROGEN+ now both trade live on the same
Shoonya account. Their expiries differ this cycle (confirmed against real
scrip-master data same session — Hydrogen 2026-08-18, Neutron 2026-08-25), but
nothing in the code stops a FUTURE week where Hydrogen's next-week expiry and
strike land on Neutron's monthly contract. Rather than wait for that calendar
coincidence (or force it with real money), this drills the actual functions
(broker_confirms_flat, GenericTrader.verify_positions, broker_position_qty)
against a stateful fake broker to prove — not assume — what happens.

Uses the real functions from monthly_ic_pilot.py/elements.py, not
reimplementations, so a real code change to any of these is caught here too.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from neutron.archive.monthly_ic_pilot import broker_confirms_flat, broker_position_qty  # noqa: E402
import elements as el  # noqa: E402

SHARED_TSYM = "NIFTY18AUG26C25000"
OTHER_HEDGE_TSYM_A = "NIFTY18AUG26C25200"
OTHER_HEDGE_TSYM_B = "NIFTY18AUG26C25100"


class StatefulFakeApi:
    """Models the broker's actual position aggregation: netqty per tsym is
    shared account-wide, mutated by whichever order lands, regardless of
    which script placed it — exactly what real Shoonya does."""

    def __init__(self):
        self.net = {}

    def get_positions(self):
        return [{"tsym": t, "netqty": q} for t, q in self.net.items() if q != 0]

    def fill(self, tsym: str, delta_qty: int):
        """Simulates an order landing at the broker (SELL=negative delta)."""
        self.net[tsym] = self.net.get(tsym, 0) + delta_qty


def test_existing_position_blocks_second_tier_entry():
    """Scenario A — already-solved case: Neutron already holds the contract,
    Hydrogen's pre-entry gate checks it afterward. Proves broker_confirms_flat
    is a real, current, live broker-state check, not a cached/local one."""
    api = StatefulFakeApi()
    api.fill(SHARED_TSYM, -65)  # Neutron's short leg already live

    assert broker_confirms_flat(api, [SHARED_TSYM, OTHER_HEDGE_TSYM_A]) is False


def test_toctou_race_both_pass_gate_before_either_fills():
    """Scenario B — the real unmitigated case: two independent cron processes
    both call broker_confirms_flat in the same tick window, BEFORE either's
    order has landed. Both gates read a flat broker and both pass — this is
    the actual race, not "wait for a calendar overlap"."""
    api = StatefulFakeApi()

    # Both tiers check "is it flat?" before either has placed anything.
    neutron_gate = broker_confirms_flat(api, [SHARED_TSYM, OTHER_HEDGE_TSYM_A])
    hydrogen_gate = broker_confirms_flat(api, [SHARED_TSYM, OTHER_HEDGE_TSYM_B])
    assert neutron_gate is True
    assert hydrogen_gate is True  # <-- the race: both cleared to enter

    # Both proceed to place their own 1-lot short on the same contract.
    api.fill(SHARED_TSYM, -65)  # Neutron's fill
    api.fill(SHARED_TSYM, -65)  # Hydrogen's fill, same contract

    # Broker-side reality: combined, not 2x independent -65 positions.
    assert api.net[SHARED_TSYM] == -130

    # Each tier's own reconciliation, checking ITS OWN expected -65:
    trader = el.GenericTrader(api, broker="SHOONYA", mode="LIVE")
    neutron_check = trader.verify_positions({SHARED_TSYM: -65})
    hydrogen_check = trader.verify_positions({SHARED_TSYM: -65})

    # Confirmed: fails safe. Neither silently accepts -130 as "my -65 is fine".
    assert neutron_check["position_ok"] is False
    assert hydrogen_check["position_ok"] is False
    assert neutron_check["qtys"][SHARED_TSYM] == -130
    assert hydrogen_check["qtys"][SHARED_TSYM] == -130


def test_one_tier_closing_leaves_correct_remainder_no_lot_lost():
    """Scenario C — after an overlap exists, one tier's SL fires and its
    close order executes. Confirms the underlying qty math nets correctly
    (broker execution is delta-based, not intent-based) even though the
    watching tier's own reconciliation can't yet tell 'closed' from
    'someone else still holds this contract'."""
    api = StatefulFakeApi()
    api.fill(SHARED_TSYM, -65)  # Neutron's short
    api.fill(SHARED_TSYM, -65)  # Hydrogen's short (the overlap)
    assert api.net[SHARED_TSYM] == -130

    # Hydrogen's SL fires: BUY 65 to close its own leg.
    api.fill(SHARED_TSYM, +65)
    assert api.net[SHARED_TSYM] == -65  # exactly Neutron's remaining lot — not 0, not -130

    # Hydrogen's own "am I flat now?" check (resting_sl_fired_unreconciled's
    # underlying primitive) sees -65, not 0 — correctly can't distinguish
    # "still open" from "closed, but Neutron still holds this contract".
    # This is the actual false-halt/ambiguous-state risk: no money is lost
    # (the qty math above proves that), but Hydrogen's poll-based
    # reconciliation cannot confirm closure from broker state alone here.
    assert broker_position_qty(api, SHARED_TSYM) == -65


def test_ownership_registry_closes_the_race_end_to_end(monkeypatch):
    """2026-08-11 fix, driven through the REAL elements.py enter_credit_spread/
    exit_credit_spread end-to-end (not just the raw registry functions tested in
    config/test_tsym_ownership_registry-level checks) — proves the wiring
    itself closes Scenario B above, not just the registry in isolation."""
    from neutron.archive.monthly_ic_pilot import BrokerApiOrderResult

    def _ok(ordno):
        return BrokerApiOrderResult(True, ordno, {"stat": "Ok", "norenordno": ordno})

    monkeypatch.setattr(el, "_place_leg", lambda *a, **k: _ok("ORD"))
    monkeypatch.setattr(el, "_place_resting_sl", lambda *a, **k: _ok("SLORD"))
    monkeypatch.setattr(el, "_check_account_margin", lambda *a, **k: (True, 500000.0, 500000.0))
    monkeypatch.setattr(el, "confirm_shoonya_fill", lambda ordno, broker: {"norenordno": ordno, "reporttype": "Fill", "status": "COMPLETE"})
    monkeypatch.setattr(el, "fill_rejected", lambda fc: False)

    def _side(short_tsym, hedge_tsym):
        return {
            "legs": {
                "short": {"exchange": "NFO", "token": "1", "tsym": short_tsym, "strike": 25000, "opt_type": "CE"},
                "hedge": {"exchange": "NFO", "token": "2", "tsym": hedge_tsym, "strike": 25200, "opt_type": "CE"},
            },
            "entry_credit": 10.0, "entry_short_ltp": 60.0, "entry_leg_prices": {}, "dynamic_sl": 80.0,
        }

    api = StatefulFakeApi()
    neutron = el.NeutronTrader(api, broker="SHOONYA", mode="LIVE")
    hydrogen = el.HydrogenTrader(api, broker="SHOONYA", mode="LIVE")

    # Both target the SAME short tsym (the overlap), different hedges.
    r1 = neutron.enter_credit_spread(_side(SHARED_TSYM, OTHER_HEDGE_TSYM_A), 65, "NEUTRON")
    assert r1["stage"] == "complete"

    r2 = hydrogen.enter_credit_spread(_side(SHARED_TSYM, OTHER_HEDGE_TSYM_B), 65, "HYDROGEN")
    assert r2["stage"] == "failed_tsym_already_claimed"
    assert r2["orders"] == {}  # never reached place_leg at all — refused before any order

    # Neutron exits fully — releases its claim as each leg goes flat.
    side_for_exit = _side(SHARED_TSYM, OTHER_HEDGE_TSYM_A)
    exit_result = neutron.exit_credit_spread(side_for_exit, 65, {"short": 10.0, "hedge": 5.0}, "NEUTRON_EXIT")
    assert exit_result["stage"] == "complete"

    # NOW Hydrogen can legitimately claim the same strike — registry
    # doesn't permanently lock out a strike after the real position closes.
    r3 = hydrogen.enter_credit_spread(_side(SHARED_TSYM, OTHER_HEDGE_TSYM_B), 65, "HYDROGEN")
    assert r3["stage"] == "complete"
