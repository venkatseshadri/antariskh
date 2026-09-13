"""ewma_rv/ewma_median_rv — NEUTRON+'s vol-filter, swapped from a flat 20d
rolling window to an EWMA (RiskMetrics lambda=0.94) 2026-08-14 after A/B
backtest showed equal-or-better edge on 11yr NIFTY history with no window-
cliff artifact (see tests/scratch/neutron_vol_filter_ab_backtest.py, and
monthly_ic_pilot.py's EWMA_LAMBDA comment). HYDROGEN+ intentionally still on
the old trailing_rv/trailing_median_rv — not validated against its legging
structure yet."""

from datetime import date, timedelta

import numpy as np
import pandas as pd

from neutron.archive.monthly_ic_pilot import ewma_rv, ewma_median_rv, trailing_rv


def _closes(n=200, seed=1):
    rng = np.random.default_rng(seed)
    today = date.today()
    dates = [today - timedelta(days=n - i) for i in range(n)]
    prices = 24000 + np.cumsum(rng.normal(0, 30, n))
    return pd.Series(prices, index=dates).sort_index()


def test_ewma_rv_unaffected_by_todays_intraday_price():
    base = _closes()
    today = date.today()
    a = base.copy()
    a.loc[today] = 24000.0
    b = base.copy()
    b.loc[today] = 25500.0

    assert ewma_rv(a, today) == ewma_rv(b, today)
    assert ewma_median_rv(a, today) == ewma_median_rv(b, today)


def test_ewma_rv_nan_with_insufficient_history():
    short = _closes(n=10)
    assert np.isnan(ewma_rv(short, date.today()))
    assert np.isnan(ewma_median_rv(short, date.today()))


def test_ewma_rv_reacts_to_a_real_vol_spike():
    closes = _closes()
    today = date.today()
    calm_rv = ewma_rv(closes, today)

    spiky = closes.copy()
    # inject a real shock into the last 5 sessions (not today — keep the
    # "excludes today" behaviour isolated to the test above)
    for i, d in enumerate(spiky.index[-6:-1]):
        spiky.loc[d] = spiky.loc[d] * (1 + (0.05 if i % 2 == 0 else -0.05))
    spiky_rv = ewma_rv(spiky, today)

    assert spiky_rv > calm_rv


def test_ewma_rv_same_ballpark_as_rolling_window():
    closes = _closes(n=300)
    today = date.today() - timedelta(days=1)  # avoid the today-exclusion path
    ewma = ewma_rv(closes, today)
    rolling = trailing_rv(closes, today)
    assert not np.isnan(ewma) and not np.isnan(rolling)
    assert abs(ewma - rolling) / rolling < 0.5  # same order of magnitude
