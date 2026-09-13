"""Regression tests for 2026-08-01 changes:
- consolidation_trigger() no longer gates on the wrong-timeframe (1-minute
  bar) ADX field — dropped for the same reason Gate1's ADX/CPR use was
  already removed in this file.
- monthly_ic_pilot_orbiter._leg_decay_pct(), the pure decay-percentage math
  behind the new per-leg roll-in feature.
"""

import orbiter_monthly as om
import neutron.archive.monthly_ic_pilot_orbiter as mio


def test_consolidation_trigger_fires_without_adx_on_flat_pcr_unbreached():
    row = {"adx": None, "pcr_total": 1.0}
    assert om.consolidation_trigger(row, "bull_put_spread", short_strike=24100, spot=24222) is True


def test_consolidation_trigger_ignores_extreme_adx():
    """Previously this would have been blocked by ADX>=20 alone — now only
    PCR-flat + unbreached matter."""
    row = {"adx": 75.0, "pcr_total": 1.0}
    assert om.consolidation_trigger(row, "bull_put_spread", short_strike=24100, spot=24222) is True


def test_consolidation_trigger_blocks_on_breach():
    row = {"adx": None, "pcr_total": 1.0}
    assert om.consolidation_trigger(row, "bull_put_spread", short_strike=24100, spot=24000) is False


def test_consolidation_trigger_blocks_on_pcr_outside_flat_band():
    row = {"adx": None, "pcr_total": 1.5}
    assert om.consolidation_trigger(row, "bull_put_spread", short_strike=24100, spot=24222) is False


def test_leg_decay_pct_basic():
    assert mio._leg_decay_pct(216.35, 86.54) == round((216.35 - 86.54) / 216.35, 10)


def test_leg_decay_pct_zero_entry_price_safe():
    assert mio._leg_decay_pct(0.0, 10.0) == 0.0


def test_short_roll_threshold_is_60pct():
    assert mio.SHORT_LEG_ROLL_DECAY_PCT == 0.60


def test_hedge_roll_threshold_is_50pct():
    assert mio.HEDGE_LEG_ROLL_DECAY_PCT == 0.50
