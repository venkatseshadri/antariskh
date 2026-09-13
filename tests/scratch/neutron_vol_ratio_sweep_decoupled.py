"""Same ratio sweep as neutron_vol_ratio_sweep.py, but tests the hypothesis
raised in conversation: does low-vol entry look bad only because strike width
is coupled to entry-day RV (tight strikes when vol is low)? Here strike
sizing/pricing sigma is decoupled from the entry filter — always uses the
126d median RV, regardless of which ratio gate is being tested. If low-vol
ratios (0.5-0.7) perform much better here than in the coupled sweep, that
confirms the strike-sizing-coupling theory. If they still perform badly,
something else explains it (e.g. vol persistence/clustering itself, not
just strike width). Research only, not wired into any live path.
"""
import math
from datetime import timedelta

import numpy as np
import pandas as pd

from backtester import black_scholes_call, black_scholes_put
from neutron.archive.monthly_ic_pilot import (
    RISK_FREE_RATE, STRIKE_GAP, LOT_SIZE, WING, PT_FRAC, SL_MULT,
    RV_WINDOW, RV_MEDIAN_LOOKBACK,
)
from tests.scratch.neutron_vol_filter_ab_backtest import (
    _historical_daily_closes, _month_end_expiries, _spread_value, summarize,
)


def build_rv_med(closes):
    logret_all = np.log(closes / closes.shift(1)).dropna()
    rv20 = (logret_all.rolling(RV_WINDOW).std() * math.sqrt(252)).reindex(closes.index)
    med126 = rv20.rolling(RV_MEDIAN_LOOKBACK).median()
    return rv20, med126


def run_decoupled(closes, expiries, rv20, med126, ratio):
    trades = []
    blocked_streak = 0
    streaks = []
    for i, expiry in enumerate(expiries):
        entry = expiries[i - 1] + timedelta(days=1) if i > 0 else expiries[0] - timedelta(days=30)
        entry_row = closes[closes.index >= entry]
        if entry_row.empty:
            continue
        entry_date = entry_row.index[0]

        rv, med = rv20.get(entry_date), med126.get(entry_date)
        if rv is None or med is None or pd.isna(rv) or pd.isna(med):
            blocked_streak += 1
            continue
        ok = rv > med * ratio
        if not ok:
            blocked_streak += 1
            continue
        if blocked_streak > 0:
            streaks.append(blocked_streak)
        blocked_streak = 0
        if med <= 0:
            continue

        sigma = med  # <-- decoupled: strike width/pricing always off the median, not entry rv
        S0 = float(closes[closes.index <= entry_date].iloc[-1])
        T0 = max((expiry - entry_date).days / 365, 1 / 365)
        put_k = round((S0 * (1 - sigma * math.sqrt(T0))) / STRIKE_GAP) * STRIKE_GAP
        call_k = round((S0 * (1 + sigma * math.sqrt(T0))) / STRIKE_GAP) * STRIKE_GAP

        sides = {}
        for opt_type, short_k, wing_dir in (("PE", put_k, -1), ("CE", call_k, 1)):
            long_k = short_k + wing_dir * WING
            credit = _spread_value(S0, short_k, long_k, opt_type, T0, sigma)
            sides[opt_type] = {"short_k": short_k, "long_k": long_k, "credit": credit, "closed": False, "pnl": None}

        window = closes[(closes.index >= entry_date) & (closes.index <= expiry)]
        for d in window.index:
            for opt_type, side in sides.items():
                if side["closed"]:
                    continue
                T = max((expiry - d).days / 365, 0)
                S = float(closes[d])
                val = _spread_value(S, side["short_k"], side["long_k"], opt_type, T, sigma)
                pt_level = side["credit"] * (1 - PT_FRAC)
                sl_level = side["credit"] * (1 + SL_MULT)
                if val <= pt_level or val >= sl_level or d >= expiry:
                    side["pnl"] = (side["credit"] - val) * LOT_SIZE
                    side["closed"] = True
        for opt_type, side in sides.items():
            if not side["closed"]:
                S = float(closes[closes.index <= expiry].iloc[-1])
                val = _spread_value(S, side["short_k"], side["long_k"], opt_type, 0, sigma)
                side["pnl"] = (side["credit"] - val) * LOT_SIZE
            trades.append({"entry_date": entry_date, "expiry": expiry, "pnl": side["pnl"]})
    if blocked_streak > 0:
        streaks.append(blocked_streak)
    return trades, streaks


def main():
    closes = _historical_daily_closes()
    expiries = _month_end_expiries(closes)
    rv20, med126 = build_rv_med(closes)
    mid = len(expiries) // 2
    mid_date = expiries[mid]

    for ratio in [1.0, 0.9, 0.8, 0.7, 0.6, 0.5]:
        trades, streaks = run_decoupled(closes, expiries, rv20, med126, ratio)
        summarize(trades, streaks, f"ratio={ratio}")
        h1 = [t for t in trades if t["entry_date"] <= mid_date]
        h2 = [t for t in trades if t["entry_date"] > mid_date]
        summarize(h1, [], "  H1")
        summarize(h2, [], "  H2")


if __name__ == "__main__":
    main()
