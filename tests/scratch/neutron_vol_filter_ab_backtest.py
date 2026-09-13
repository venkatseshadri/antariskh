"""A/B backtest of NEUTRON's entry vol-filter, requested 2026-08-14 after two
days of low_vol_regime blocks prompted "is this filter even good."

Reuses NEUTRON's real 11yr NIFTY daily-close history, real WING/PT_FRAC/
SL_MULT constants, and the exact single-cycle (both sides same day, 1SD
strikes) entry the locked strategy's own docstring describes — NOT the
legging/morph phase machine (that's monthly_asymmetric_hybrid_backtest.py's
Variant A, a different question). Only the entry filter is varied; strike
sizing, PT/SL, expiry proxy all held constant, isolating the filter's effect
in isolation — same discipline monthly_asymmetric_hybrid_backtest.py used.

Filters compared:
  CURRENT   entry_rv (20d rolling) > median_rv (126d median of 20d rolling)
  EWMA      EWMA vol (RiskMetrics lambda=0.94) > its own 126d trailing median
            — same idea, smoothed window instead of a flat 20d box that steps
            when an old shock rolls out (see live 08-10 cliff, memory).
  LOOSE10   CURRENT but threshold *0.90 (allow entry up to 10% below median)
  NONE      always enter — control, to see if the filter carries any edge at all
"""

import math
from datetime import date, timedelta

import numpy as np
import pandas as pd

from backtester import black_scholes_call, black_scholes_put
from neutron.archive.monthly_ic_pilot import (
    _historical_daily_closes,
    _log_returns,
    RISK_FREE_RATE,
    STRIKE_GAP,
    LOT_SIZE,
    WING,
    PT_FRAC,
    SL_MULT,
    RV_WINDOW,
    RV_MEDIAN_LOOKBACK,
)

EWMA_LAMBDA = 0.94


def _spread_value(S, short_k, long_k, opt_type, T, sigma):
    bs = black_scholes_put if opt_type == "PE" else black_scholes_call
    if T <= 0:
        return (max(short_k - S, 0) - max(long_k - S, 0)) if opt_type == "PE" else (max(S - short_k, 0) - max(S - long_k, 0))
    return bs(S, short_k, T, RISK_FREE_RATE, sigma) - bs(S, long_k, T, RISK_FREE_RATE, sigma)


def _month_end_expiries(closes: pd.Series) -> list[date]:
    df = pd.DataFrame({"day": closes.index})
    df["ym"] = [(d.year, d.month) for d in df["day"]]
    return sorted(df.groupby("ym")["day"].max().tolist())


def ewma_vol_series(closes: pd.Series) -> pd.Series:
    """Annualized EWMA (RiskMetrics) vol, one value per session — no fixed
    window, so no old-shock-exits-the-box cliff; each day's return decays in
    smoothly instead of dropping out all at once RV_WINDOW days later."""
    logret = np.log(closes / closes.shift(1)).dropna()
    var = logret.pow(2).ewm(alpha=1 - EWMA_LAMBDA, adjust=False).mean()
    return (var.pow(0.5) * math.sqrt(252)).reindex(closes.index)


def ewma_median_series(ewma: pd.Series) -> pd.Series:
    return ewma.rolling(RV_MEDIAN_LOOKBACK).median()


def build_filters(closes: pd.Series):
    logret_all = np.log(closes / closes.shift(1)).dropna()
    rv20 = logret_all.rolling(RV_WINDOW).std() * math.sqrt(252)
    rv20 = rv20.reindex(closes.index)
    med126 = rv20.rolling(RV_MEDIAN_LOOKBACK).median()

    ewma = ewma_vol_series(closes)
    ewma_med = ewma_median_series(ewma)

    def current(d):
        rv, med = rv20.get(d), med126.get(d)
        return (rv is not None and med is not None and not pd.isna(rv) and not pd.isna(med) and rv > med), rv

    def loose10(d):
        rv, med = rv20.get(d), med126.get(d)
        if rv is None or med is None or pd.isna(rv) or pd.isna(med):
            return False, rv
        return rv > med * 0.90, rv

    def ewma_filter(d):
        rv, med = ewma.get(d), ewma_med.get(d)
        return (rv is not None and med is not None and not pd.isna(rv) and not pd.isna(med) and rv > med), rv

    def none_filter(d):
        rv = rv20.get(d)
        return True, (rv if rv is not None and not pd.isna(rv) else 0.15)

    return {"CURRENT": current, "LOOSE10": loose10, "EWMA": ewma_filter, "NONE": none_filter}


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
    closes = _historical_daily_closes()
    print(f"NIFTY daily closes: {len(closes)} days, {closes.index.min()} to {closes.index.max()}\n")
    expiries = _month_end_expiries(closes)
    filters = build_filters(closes)

    results = {}
    for name, fn in filters.items():
        trades, streaks = run(closes, expiries, fn)
        results[name] = (trades, streaks)
        summarize(trades, streaks, name)

    mid = len(expiries) // 2
    mid_date = expiries[mid] if expiries else None
    if mid_date:
        print("\nChronological split (H1 vs H2):")
        for name, (trades, _) in results.items():
            h1 = [t for t in trades if t["entry_date"] <= mid_date]
            h2 = [t for t in trades if t["entry_date"] > mid_date]
            summarize(h1, [], f"{name} H1")
            summarize(h2, [], f"{name} H2")


if __name__ == "__main__":
    main()
