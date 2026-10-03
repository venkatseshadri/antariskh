"""Backtest for the 2026-09-17 SL/ratchet changes (widened bands + spot
structural-confirmation gate), requested after live SL hits on NEUTRON's
monthly hold today. Compares OLD vs NEW short-leg SL mechanics over
NEUTRON's ~11yr NIFTY daily history AND runs the same comparison for
HYDROGEN's next-week cadence, to check whether the gate would help HYDROGEN
too (it currently doesn't have it -- see conversation this was built from).

Uses trading-knowledge-base/nifty_minute_2015_2026.csv (real spot prices),
resampled to daily OHLC. Same trend/vol-filter/strike-selection methodology
as antariksh/monthly_asymmetric_hybrid_backtest.py (Black-Scholes-synthesized
premiums off a single sigma per cycle = trailing realized vol at entry, no
real historical option-chain/IV-tick data exists this far back -- same
documented limitation as that script).

Daily granularity (not intraday) -- matches the existing trusted backtest
methodology in this repo rather than inventing a new intraday model.
IMPORTANT: this means the backtest cannot reproduce pure INTRADAY IV/gamma
noise (the exact scenario reported live today) since it only checks once
per day. What it DOES reproduce organically, without any synthetic noise
injection: THETA decay -- premium drifts down day over day purely from time
decay even while spot chops sideways with no real directional move, since
sigma is held fixed per cycle at entry. That is a real, non-synthetic analog
of "premium moved without spot confirming it" and is exactly what the
structural-confirmation gate is meant to filter. Purely intraday IV/gamma
noise (today's actual reported symptom) is NOT modeled here and would need
real historical intraday option premium data to test properly -- flagged as
a limitation, not silently assumed away.

Short-leg-only SL mechanics tested here (dynamic_sl/ratchet/catastrophe),
NOT the separate combo-value PT/SL check (PT_FRAC/SL_MULT) -- that one is
unchanged by the 2026-09-17 work and is applied identically to every variant
below so it doesn't bias the comparison.

CLI: python3 sl_widening_backtest_20260917.py
"""

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np
import pandas as pd

from backtester import black_scholes_call, black_scholes_put
from neutron.archive.monthly_ic_pilot import (
    trailing_rv,
    trailing_median_rv,
    RISK_FREE_RATE,
    STRIKE_GAP,
    LOT_SIZE,
    WING,
    PT_FRAC,
    SL_MULT,
)

NIFTY_MINUTE_CSV = "/home/trading_ceo/projects/trading-knowledge-base/nifty_minute_2015_2026.csv"

TREND_SMA_DAYS = 20

# OLD = pre-2026-09-17 shared weekly/legacy defaults (what HYDROGEN still
# uses, and what NEUTRON used before today).
# NEW = NEUTRON's widened bands, with/without the structural-confirmation
# gate on top (tested separately so the gate's own marginal effect is
# visible independent of the widening).
OLD_INITIAL_SL_PCT = 35.0
OLD_RATCHET_PCT = 25.0
NEW_INITIAL_SL_PCT = 50.0
NEW_RATCHET_PCT = 40.0
CATASTROPHE_ABOVE_PCT = 50.0  # unchanged by the 2026-09-17 work, same both sides


def _bs(opt_type: str, S: float, K: float, T: float, sigma: float) -> float:
    if T <= 0:
        return max((K - S) if opt_type == "PE" else (S - K), 0.0)
    fn = black_scholes_put if opt_type == "PE" else black_scholes_call
    return fn(S, K, T, RISK_FREE_RATE, sigma)


def _load_daily_ohlc() -> pd.DataFrame:
    df = pd.read_csv(NIFTY_MINUTE_CSV, usecols=["date", "high", "low", "close"], parse_dates=["date"])
    df["day"] = df["date"].dt.date
    daily = df.groupby("day").agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
    return daily.sort_index()


def _daily_pivots(daily: pd.DataFrame) -> pd.DataFrame:
    """Classic daily pivots off the PRIOR day's OHLC -- same formula as
    antariksh/enrichers/lib/pivots.py (confirmed real daily-cadence pivots,
    not the wrong-timeframe intraday-buffer bug class this codebase has hit
    for VWAP/BB elsewhere)."""
    prev = daily.shift(1)
    pp = (prev["high"] + prev["low"] + prev["close"]) / 3
    s1 = 2 * pp - prev["high"]
    r1 = 2 * pp - prev["low"]
    return pd.DataFrame({"pivot_pp": pp, "pivot_s1": s1, "pivot_r1": r1}, index=daily.index)


def _cluster_levels(pivots: pd.DataFrame, asof: date, spot: float, lookback_days: int = 4):
    """Nearest support/resistance to spot, pooled from the last
    `lookback_days` trading days' daily pivot levels -- simplified version
    of enrichers/lib/advanced.py's compute_pivot_clusters (same pooled-daily-
    pivots-over-a-few-days idea, without the ATR-distance clustering step)."""
    window = pivots[pivots.index <= asof].tail(lookback_days)
    levels = pd.concat([window["pivot_pp"], window["pivot_s1"], window["pivot_r1"]]).dropna()
    below = levels[levels <= spot]
    above = levels[levels >= spot]
    support = float(below.max()) if not below.empty else None
    resistance = float(above.min()) if not above.empty else None
    return support, resistance


def _trend(closes: pd.Series, asof: date) -> str:
    s = closes[closes.index <= asof]
    if len(s) < TREND_SMA_DAYS:
        return "neutral"
    sma = s.tail(TREND_SMA_DAYS).mean()
    spot = float(s.iloc[-1])
    if spot > sma * 1.005:
        return "bullish"
    if spot < sma * 0.995:
        return "bearish"
    return "neutral"


@dataclass
class SLVariant:
    name: str
    initial_pct: float
    ratchet_pct: float
    structural_gate: bool
    dynamic_sl: float = 0.0
    entry_short_ltp: float = 0.0
    closed: bool = False
    pnl: float = None
    exit_reason: str = None
    exit_day: date = None
    n_ratchets: int = 0
    n_ratchets_suppressed: int = 0


def _run_cycle(
    closes: pd.Series,
    pivots: pd.DataFrame,
    entry_date: date,
    expiry: date,
    opt_type: str,
    short_k: int,
    hedge_k: int,
    sigma: float,
) -> dict:
    S0 = float(closes[closes.index <= entry_date].iloc[-1])
    entry_credit = _bs(opt_type, S0, short_k, (expiry - entry_date).days / 365, sigma) - _bs(
        opt_type, S0, hedge_k, (expiry - entry_date).days / 365, sigma
    )
    entry_short = _bs(opt_type, S0, short_k, (expiry - entry_date).days / 365, sigma)

    variants = [
        SLVariant("OLD", OLD_INITIAL_SL_PCT, OLD_RATCHET_PCT, structural_gate=False),
        SLVariant("NEW_no_gate", NEW_INITIAL_SL_PCT, NEW_RATCHET_PCT, structural_gate=False),
        SLVariant("NEW_with_gate", NEW_INITIAL_SL_PCT, NEW_RATCHET_PCT, structural_gate=True),
    ]
    for v in variants:
        v.entry_short_ltp = entry_short
        v.dynamic_sl = round(entry_short * (1 + v.initial_pct / 100.0), 2)

    pt_level = entry_credit * (1 - PT_FRAC)
    sl_level = entry_credit * (1 + SL_MULT)

    window = closes[(closes.index >= entry_date) & (closes.index <= expiry)]
    for d in window.index:
        if all(v.closed for v in variants):
            break
        T = max((expiry - d).days / 365, 0.0)
        S = float(closes[d])
        short_ltp = _bs(opt_type, S, short_k, T, sigma)
        hedge_ltp = _bs(opt_type, S, hedge_k, T, sigma)
        combo_value = short_ltp - hedge_ltp

        entry_distance = abs(S0 - short_k)
        current_distance = abs(S - short_k)
        support, resistance = _cluster_levels(pivots, d, S)
        cluster_level = support if opt_type == "PE" else resistance

        for v in variants:
            if v.closed:
                continue
            drop_pct = (v.entry_short_ltp - short_ltp) / v.entry_short_ltp if v.entry_short_ltp else 0.0
            threshold = v.ratchet_pct / 100.0
            if drop_pct >= threshold:
                trailing_candidate = short_ltp * (1 + threshold)
                candidate = min(v.dynamic_sl, v.entry_short_ltp, trailing_candidate)
                if candidate < v.dynamic_sl:
                    confirmed = True
                    if v.structural_gate:
                        if cluster_level is not None:
                            confirmed = S > cluster_level if opt_type == "PE" else S < cluster_level
                        else:
                            confirmed = current_distance >= entry_distance
                    if confirmed:
                        v.dynamic_sl = candidate
                        v.n_ratchets += 1
                    else:
                        v.n_ratchets_suppressed += 1

            catastrophe = v.dynamic_sl * (1 + CATASTROPHE_ABOVE_PCT / 100.0)
            reason = None
            if short_ltp >= catastrophe:
                reason = "CATASTROPHE_STOP"
            elif short_ltp >= v.dynamic_sl:
                reason = "TSL_ATR"
            elif combo_value <= pt_level:
                reason = "PT"
            elif combo_value >= sl_level:
                reason = "SL"
            elif d >= expiry:
                reason = "EXPIRY"
            if reason is not None:
                v.pnl = (entry_credit - combo_value) * LOT_SIZE
                v.exit_reason = reason
                v.exit_day = d
                v.closed = True

    S_exp = float(closes[closes.index <= expiry].iloc[-1])
    for v in variants:
        if not v.closed:
            final_val = _bs(opt_type, S_exp, short_k, 0.0, sigma) - _bs(opt_type, S_exp, hedge_k, 0.0, sigma)
            v.pnl = (entry_credit - final_val) * LOT_SIZE
            v.exit_reason = "EXPIRY"
            v.exit_day = expiry

    return {
        "entry_date": entry_date,
        "expiry": expiry,
        "opt_type": opt_type,
        "short_k": short_k,
        "variants": {v.name: v for v in variants},
    }


def _cycles(closes: pd.Series, pivots: pd.DataFrame, cadence_days: int, hold_days: int, min_entry_days: int) -> list:
    """`cadence_days` between entries, `hold_days` from entry to expiry
    (min_entry_days = the earliest calendar offset before day 1 of data, so
    the first cycle isn't degenerate)."""
    results = []
    start = closes.index[min(min_entry_days, len(closes) - 1)]
    end = closes.index[-1]
    d = start
    while d <= end:
        entry_row = closes[closes.index >= d]
        if entry_row.empty:
            break
        entry_date = entry_row.index[0]
        expiry_candidates = closes[closes.index >= entry_date + timedelta(days=hold_days)]
        if expiry_candidates.empty:
            break
        expiry = expiry_candidates.index[0]

        rv = trailing_rv(closes, entry_date)
        med = trailing_median_rv(closes, entry_date)
        if np.isnan(rv) or np.isnan(med) or rv <= med:
            d = entry_date + timedelta(days=cadence_days)
            continue

        S0 = float(closes[closes.index <= entry_date].iloc[-1])
        trend = _trend(closes, entry_date)
        opt_type = "PE" if trend != "bearish" else "CE"
        T0 = max((expiry - entry_date).days / 365, 1 / 365)
        if opt_type == "PE":
            short_k = round((S0 * (1 - rv * math.sqrt(T0))) / STRIKE_GAP) * STRIKE_GAP
            hedge_k = short_k - WING
        else:
            short_k = round((S0 * (1 + rv * math.sqrt(T0))) / STRIKE_GAP) * STRIKE_GAP
            hedge_k = short_k + WING

        results.append(
            _run_cycle(closes, pivots, entry_date, expiry, opt_type, short_k, hedge_k, rv)
        )
        d = entry_date + timedelta(days=cadence_days)
    return results


def _summarize(tier_name: str, cycles: list) -> None:
    print(f"\n=== {tier_name} ({len(cycles)} cycles) ===")
    names = ["OLD", "NEW_no_gate", "NEW_with_gate"]
    for name in names:
        pnls = [c["variants"][name].pnl for c in cycles]
        reasons = [c["variants"][name].exit_reason for c in cycles]
        n_ratchets = sum(c["variants"][name].n_ratchets for c in cycles)
        n_suppressed = sum(c["variants"][name].n_ratchets_suppressed for c in cycles)
        total = sum(pnls)
        wins = sum(1 for p in pnls if p > 0)
        stops = sum(1 for r in reasons if r in ("TSL_ATR", "CATASTROPHE_STOP"))
        print(
            f"{name:15s} total_pnl={total:12,.0f}  avg={total/len(pnls):8,.1f}  "
            f"win_rate={wins/len(pnls)*100:5.1f}%  sl_stops={stops:4d}  "
            f"ratchets={n_ratchets:4d}  suppressed={n_suppressed:4d}"
        )
        from collections import Counter
        print(f"                reasons={dict(Counter(reasons))}")


def main():
    daily = _load_daily_ohlc()
    closes = daily["close"]
    pivots = _daily_pivots(daily)

    neutron_cycles = _cycles(closes, pivots, cadence_days=28, hold_days=28, min_entry_days=150)
    _summarize("NEUTRON (monthly, ~28d cadence)", neutron_cycles)

    hydrogen_cycles = _cycles(closes, pivots, cadence_days=7, hold_days=13, min_entry_days=150)
    _summarize("HYDROGEN (next-week, ~13d hold)", hydrogen_cycles)


if __name__ == "__main__":
    main()
