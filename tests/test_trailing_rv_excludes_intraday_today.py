"""trailing_rv/trailing_median_rv must not react to today's still-forming
intraday price. Bug: _log_returns included closes.index <= asof, and asof
(today) can be a live in-progress tick (from _live_daily_closes' groupby
"last"), so entry_rv drifted every 15-min cron tick within the same day
instead of being fixed once/day off a settled close. Found live 2026-08-14:
NEUTRON+ entry_rv moved 0.08422 -> 0.08005 -> 0.07975 across three same-day
cron runs. See memory: neutron_volume_filter (or similar)."""

from datetime import date, timedelta

import numpy as np
import pandas as pd

from neutron.archive.monthly_ic_pilot import trailing_rv, trailing_median_rv


def _closes_with_today(today_price: float) -> pd.Series:
    today = date.today()
    n = 150
    dates = [today - timedelta(days=n - i) for i in range(n)]
    rng = np.random.default_rng(42)
    prices = 24000 + np.cumsum(rng.normal(0, 30, n))
    s = pd.Series(prices, index=dates)
    s.loc[today] = today_price
    return s.sort_index()


def test_trailing_rv_unaffected_by_todays_intraday_price():
    closes_a = _closes_with_today(24000.0)
    closes_b = _closes_with_today(25500.0)  # wildly different intraday tick

    rv_a = trailing_rv(closes_a, date.today())
    rv_b = trailing_rv(closes_b, date.today())

    assert rv_a == rv_b, (
        f"trailing_rv changed ({rv_a} vs {rv_b}) purely from today's still-open "
        "intraday tick — today's partial price must be excluded from the RV window"
    )


def test_trailing_median_rv_unaffected_by_todays_intraday_price():
    closes_a = _closes_with_today(24000.0)
    closes_b = _closes_with_today(25500.0)

    med_a = trailing_median_rv(closes_a, date.today())
    med_b = trailing_median_rv(closes_b, date.today())

    assert med_a == med_b, (
        f"trailing_median_rv changed ({med_a} vs {med_b}) purely from today's "
        "still-open intraday tick"
    )
