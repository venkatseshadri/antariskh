"""A/B backtest of NEUTRON's entry filter: CURRENT (RV) vs IV_RANK, requested
2026-08-26 after low_vol_regime blocked both NEUTRON and HYDROGEN on a live
trading day with real intraday movement (see memory 2026-08-26 permission +
vol-gate investigation).

CAVEAT — small sample, directional only, not a validation:
India VIX history (data/live/INDIAVIX_1min.log) only goes back to
2026-06-11, so this only covers ~2.5 months / 2 completed NEUTRON monthly
cycles, vs the 11yr history neutron_vol_filter_ab_backtest.py runs the RV
filter against. Do not treat this as confirmation either way — it's a
first look while more VIX history accumulates.

Reuses the same single-cycle entry model as neutron_vol_filter_ab_backtest.py
(real WING/PT_FRAC/SL_MULT constants, 1SD strikes) — only the entry filter
is varied, strike sizing still uses RV20 in both variants so the comparison
isolates the gate, not the strike math.

IV_RANK mirrors compute_iv_rank's live formula (enrichers/lib/advanced.py):
rank = (current - trailing_min) / (trailing_max - trailing_min) * 100,
regime = low/mid/high at 33/67 cutoffs; gate passes when regime != "low".
Trailing window here is expanding-from-window-start (all we have), not the
1440-row / 252-day window the live code uses — another reason this is
directional only.
"""

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

from backtester import black_scholes_call, black_scholes_put
from neutron.archive.monthly_ic_pilot import (
    combined_daily_closes,
    RISK_FREE_RATE,
    STRIKE_GAP,
    LOT_SIZE,
    WING,
    PT_FRAC,
    SL_MULT,
    RV_WINDOW,
    RV_MEDIAN_LOOKBACK,
)

VIX_LOG = "data/live/INDIAVIX_1min.log"


def _spread_value(S, short_k, long_k, opt_type, T, sigma):
    bs = black_scholes_put if opt_type == "PE" else black_scholes_call
    if T <= 0:
        return (max(short_k - S, 0) - max(long_k - S, 0)) if opt_type == "PE" else (max(S - short_k, 0) - max(S - long_k, 0))
    return bs(S, short_k, T, RISK_FREE_RATE, sigma) - bs(S, long_k, T, RISK_FREE_RATE, sigma)


def _month_end_expiries(closes: pd.Series) -> list[date]:
    df = pd.DataFrame({"day": closes.index})
    df["ym"] = [(d.year, d.month) for d in df["day"]]
    return sorted(df.groupby("ym")["day"].max().tolist())


def _load_vix_daily() -> pd.Series:
    rows = []
    with open(VIX_LOG) as f:
        for line in f:
            parts = line.strip().split("|")
            rows.append((parts[0][:10], float(parts[4])))
    df = pd.DataFrame(rows, columns=["date", "close"])
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df.groupby("date")["close"].last()


def build_filters(closes: pd.Series, vix: pd.Series):
    logret_all = np.log(closes / closes.shift(1)).dropna()
    rv20 = logret_all.rolling(RV_WINDOW).std() * math.sqrt(252)
    rv20 = rv20.reindex(closes.index)
    med126 = rv20.rolling(RV_MEDIAN_LOOKBACK).median()

    def current(d):
        rv, med = rv20.get(d), med126.get(d)
        return (rv is not None and med is not None and not pd.isna(rv) and not pd.isna(med) and rv > med), rv

    def iv_rank(d):
        rv = rv20.get(d)
        hist = vix[vix.index <= d]
        if len(hist) < 10 or d not in vix.index:
            return False, rv
        cur = vix[d]
        lo, hi = hist.min(), hist.max()
        rank = 50.0 if hi == lo else max(0, min(100, (cur - lo) / (hi - lo) * 100))
        passed = rank >= 33
        return (passed and rv is not None and not pd.isna(rv)), rv

    def vrp(d):
        rv = rv20.get(d)
        if rv is None or pd.isna(rv) or d not in vix.index:
            return False, rv
        iv = vix[d] / 100  # india_vix is quoted in vol points (e.g. 10.8 == 10.8%), rv is a decimal fraction
        return iv > rv * 1.1, rv

    def none_filter(d):
        rv = rv20.get(d)
        return True, (rv if rv is not None and not pd.isna(rv) else 0.15)

    return {"CURRENT": current, "IV_RANK": iv_rank, "VRP": vrp, "NONE": none_filter}


def run(closes, expiries, filter_fn):
    trades = []
    blocked_streak = 0
    streaks = []
    for i, expiry in enumerate(expiries):
        entry = expiries[i - 1] + timedelta(days=1) if i > 0 else expiries[0] - timedelta(days=30)
        entry_row = closes[closes.index >= entry]
        if entry_row.empty:
            continue
        entry_date = entry_row.index[0]

        ok, rv = filter_fn(entry_date)
        if not ok:
            blocked_streak += 1
            continue
        if blocked_streak > 0:
            streaks.append(blocked_streak)
        blocked_streak = 0
        if rv is None or pd.isna(rv) or rv <= 0:
            continue

        S0 = float(closes[closes.index <= entry_date].iloc[-1])
        T0 = max((expiry - entry_date).days / 365, 1 / 365)
        put_k = round((S0 * (1 - rv * math.sqrt(T0))) / STRIKE_GAP) * STRIKE_GAP
        call_k = round((S0 * (1 + rv * math.sqrt(T0))) / STRIKE_GAP) * STRIKE_GAP

        sides = {}
        for opt_type, short_k, wing_dir in (("PE", put_k, -1), ("CE", call_k, 1)):
            long_k = short_k + wing_dir * WING
            credit = _spread_value(S0, short_k, long_k, opt_type, T0, rv)
            sides[opt_type] = {"short_k": short_k, "long_k": long_k, "credit": credit, "closed": False, "pnl": None}

        window = closes[(closes.index >= entry_date) & (closes.index <= expiry)]
        for d in window.index:
            for opt_type, side in sides.items():
                if side["closed"]:
                    continue
                T = max((expiry - d).days / 365, 0)
                S = float(closes[d])
                val = _spread_value(S, side["short_k"], side["long_k"], opt_type, T, rv)
                pt_level = side["credit"] * (1 - PT_FRAC)
                sl_level = side["credit"] * (1 + SL_MULT)
                if val <= pt_level or val >= sl_level or d >= expiry:
                    side["pnl"] = (side["credit"] - val) * LOT_SIZE
                    side["closed"] = True
        for opt_type, side in sides.items():
            if not side["closed"]:
                S = float(closes[closes.index <= expiry].iloc[-1])
                val = _spread_value(S, side["short_k"], side["long_k"], opt_type, 0, rv)
                side["pnl"] = (side["credit"] - val) * LOT_SIZE
            trades.append({"entry_date": entry_date, "expiry": expiry, "pnl": side["pnl"]})
    if blocked_streak > 0:
        streaks.append(blocked_streak)
    return trades, streaks


def summarize(trades, streaks, label):
    if not trades:
        print(f"{label}: no trades")
        return
    pnls = [t["pnl"] for t in trades]
    wins = sum(1 for p in pnls if p > 0)
    n_cycles = len(trades) // 2
    print(
        f"{label:10s} cycles={n_cycles:3d}  legs={len(pnls):3d}  win%={100*wins/len(pnls):5.1f}  "
        f"total/lot=Rs{sum(pnls):9.1f}  avg/lot=Rs{sum(pnls)/len(pnls):7.1f}  "
        f"worst=Rs{min(pnls):8.1f}  best=Rs{max(pnls):8.1f}  "
        f"avg_blocked_cycles_in_a_row={np.mean(streaks) if streaks else 0:.1f}"
    )


def main():
    vix = _load_vix_daily()
    print(f"India VIX daily: {len(vix)} days, {vix.index.min()} to {vix.index.max()} (CAVEAT: thin sample)\n")

    closes = combined_daily_closes()
    window_start = vix.index.min() - timedelta(days=35)  # one entry cycle of lead-in
    closes = closes[closes.index >= window_start]
    print(f"NIFTY daily closes (windowed to VIX overlap): {len(closes)} days, {closes.index.min()} to {closes.index.max()}\n")

    expiries = [e for e in _month_end_expiries(closes) if e >= vix.index.min()]
    filters = build_filters(closes, vix)

    for name, fn in filters.items():
        trades, streaks = run(closes, expiries, fn)
        summarize(trades, streaks, name)


if __name__ == "__main__":
    main()
