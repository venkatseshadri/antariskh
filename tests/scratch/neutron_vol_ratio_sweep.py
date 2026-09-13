"""Sweep NEUTRON_VOL_GATE_RATIO across 0.6-1.0 — user asked why 0.9 specifically
and not 0.8/0.7/0.6, and whether PnL-vs-threshold was ever checked. It wasn't
(only 1.0 vs 0.9 was A/B'd, see neutron_vol_filter_ab_backtest.py). This fills
that gap with the same real 11yr NIFTY data / same entry+PT+SL mechanics.
Research only, not wired into any live path.
"""
import math
import numpy as np
import pandas as pd

from neutron.archive.monthly_ic_pilot import RV_WINDOW, RV_MEDIAN_LOOKBACK
from tests.scratch.neutron_vol_filter_ab_backtest import (
    _historical_daily_closes, _month_end_expiries, run, summarize,
)


def build_ratio_filter(closes, ratio):
    logret_all = np.log(closes / closes.shift(1)).dropna()
    rv20 = (logret_all.rolling(RV_WINDOW).std() * math.sqrt(252)).reindex(closes.index)
    med126 = rv20.rolling(RV_MEDIAN_LOOKBACK).median()

    def f(d):
        rv, med = rv20.get(d), med126.get(d)
        if rv is None or med is None or pd.isna(rv) or pd.isna(med):
            return False, rv
        return rv > med * ratio, rv
    return f


def main():
    closes = _historical_daily_closes()
    expiries = _month_end_expiries(closes)
    mid = len(expiries) // 2
    mid_date = expiries[mid]

    for ratio in [1.0, 0.9, 0.8, 0.7, 0.6, 0.5]:
        f = build_ratio_filter(closes, ratio)
        trades, streaks = run(closes, expiries, f)
        summarize(trades, streaks, f"ratio={ratio}")
        h1 = [t for t in trades if t["entry_date"] <= mid_date]
        h2 = [t for t in trades if t["entry_date"] > mid_date]
        summarize(h1, [], f"  H1")
        summarize(h2, [], f"  H2")


if __name__ == "__main__":
    main()
