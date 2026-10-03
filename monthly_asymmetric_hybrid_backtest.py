"""Compares NEUTRON+/HYDROGEN+'s actual current design (legging in — one side
day 1 via phase_machine_direction, morph to add the other side later, see
orbiter_monthly.py's consolidation_trigger) against a Gemini-chat-suggested
hybrid ("Static Entry, Asymmetrical Delta Hedging": open both spreads day 1
with asymmetric deltas built in, manage each side independently via its own
stop-loss, let the untested side ride to expiry — never leg or push/pull
widths). Requested 2026-07-28 before committing real money to either design.

Uses NEUTRON's own 11yr NIFTY daily-close history (same file, same RV
vol-filter gate, same PT_FRAC/SL_MULT as monthly_ic_pilot.py) so the two
variants are compared on identical entry dates and identical data — isolating
the effect of entry-sequencing + strike-asymmetry, not conflating it with a
different vol-filter or a different backtest period.

Caveat: the live ORBITER gates (ADX/PCR/VWAP-driven gate1/gate3, real-time
consolidation trigger) depend on multitf-enriched data that doesn't exist
11 years back — those can't be backtested this far. Both variants here use a
simplified trend proxy (20d SMA vs spot) for direction, and a fixed half-cycle
day-count for Variant A's second-leg trigger (matching the timing the source
chat itself suggested: "15 days have passed"). This isolates exactly the two
design choices in question — everything else held constant.
"""

import math
from datetime import date, timedelta
from statistics import NormalDist

import numpy as np
import pandas as pd

from backtester import black_scholes_call, black_scholes_put
from neutron.archive.monthly_ic_pilot import (
    _historical_daily_closes,
    trailing_rv,
    trailing_median_rv,
    RISK_FREE_RATE,
    STRIKE_GAP,
    LOT_SIZE,
    WING,
    PT_FRAC,
    SL_MULT,
)

_N = NormalDist()
TREND_SMA_DAYS = 20
HALF_CYCLE_DAYS = 15  # Variant A's second-leg trigger — matches the source
# chat's own suggested "15 days have passed" time-based trigger.
STOP_LOSS_MULT = 1.75  # midpoint of the doc's suggested 1.5x-2x credit range


def delta_strike(S: float, T: float, sigma: float, target_delta: float, option_type: str) -> int:
    if T <= 1e-6 or sigma <= 0:
        return round(S / STRIKE_GAP) * STRIKE_GAP
    d1 = _N.inv_cdf(target_delta if option_type == "call" else 1 - target_delta)
    k = S * math.exp((RISK_FREE_RATE + 0.5 * sigma**2) * T - d1 * sigma * math.sqrt(T))
    return round(k / STRIKE_GAP) * STRIKE_GAP


def _spread_value(S: float, short_k: float, long_k: float, opt_type: str, T: float, sigma: float) -> float:
    bs = black_scholes_put if opt_type == "PE" else black_scholes_call
    if T <= 0:
        if opt_type == "PE":
            return max(short_k - S, 0) - max(long_k - S, 0)
        return max(S - short_k, 0) - max(S - long_k, 0)
    return bs(S, short_k, T, RISK_FREE_RATE, sigma) - bs(S, long_k, T, RISK_FREE_RATE, sigma)


def _month_end_expiries(closes: pd.Series) -> list[date]:
    """Last trading day present in the historical index for each calendar
    month — proxy for NSE's real 'last Thursday of month' monthly expiry,
    same style of approximation sensex_weekly_ic_backtest.py already uses
    for its own weekly-expiry proxy."""
    df = pd.DataFrame({"day": closes.index})
    df["ym"] = [(d.year, d.month) for d in df["day"]]
    return sorted(df.groupby("ym")["day"].max().tolist())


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


def run_variant_a(closes: pd.Series, expiries: list[date]) -> list[dict]:
    """Legging in — replicates NEUTRON+/HYDROGEN+'s actual phase machine:
    one side (put or call) opens on entry day per trend proxy, the other
    side opens HALF_CYCLE_DAYS later (fixed proxy for consolidation_trigger,
    since ADX/PCR aren't available this far back). Each side closed
    independently at its own PT/SL/expiry — same constants live code uses."""
    trades = []
    for i, expiry in enumerate(expiries):
        entry = expiries[i - 1] + timedelta(days=1) if i > 0 else expiries[0] - timedelta(days=30)
        entry_row = closes[closes.index >= entry]
        if entry_row.empty:
            continue
        entry_date = entry_row.index[0]
        rv = trailing_rv(closes, entry_date)
        med = trailing_median_rv(closes, entry_date)
        if np.isnan(rv) or np.isnan(med) or rv <= med:
            continue

        S0 = float(closes[closes.index <= entry_date].iloc[-1])
        trend = _trend(closes, entry_date)
        first_side = "PE" if trend != "bearish" else "CE"

        window = closes[(closes.index >= entry_date) & (closes.index <= expiry)]
        second_leg_date = None
        for d in window.index:
            if (d - entry_date).days >= HALF_CYCLE_DAYS:
                second_leg_date = d
                break

        sides = {}
        for side_name, opt_type, open_date in (
            ("first", first_side, entry_date),
            ("second", "CE" if first_side == "PE" else "PE", second_leg_date),
        ):
            if open_date is None:
                continue
            T0 = max((expiry - open_date).days / 365, 1 / 365)
            spot_at_open = float(closes[closes.index <= open_date].iloc[-1])
            if opt_type == "PE":
                short_k = round((spot_at_open * (1 - rv * math.sqrt(T0))) / STRIKE_GAP) * STRIKE_GAP
                long_k = short_k - WING
            else:
                short_k = round((spot_at_open * (1 + rv * math.sqrt(T0))) / STRIKE_GAP) * STRIKE_GAP
                long_k = short_k + WING
            credit = _spread_value(spot_at_open, short_k, long_k, opt_type, T0, rv)
            sides[side_name] = {
                "opt_type": opt_type, "short_k": short_k, "long_k": long_k,
                "credit": credit, "open_date": open_date, "closed": False, "pnl": None,
            }

        for d in window.index:
            for side in sides.values():
                if side["closed"] or d < side["open_date"]:
                    continue
                T = max((expiry - d).days / 365, 0)
                S = float(closes[d])
                val = _spread_value(S, side["short_k"], side["long_k"], side["opt_type"], T, rv)
                pt_level = side["credit"] * (1 - PT_FRAC)
                sl_level = side["credit"] * (1 + SL_MULT)
                if val <= pt_level or val >= sl_level or d >= expiry:
                    side["pnl"] = (side["credit"] - val) * LOT_SIZE
                    side["closed"] = True
        for side in sides.values():
            if not side["closed"]:
                S = float(closes[closes.index <= expiry].iloc[-1])
                val = _spread_value(S, side["short_k"], side["long_k"], side["opt_type"], 0, rv)
                side["pnl"] = (side["credit"] - val) * LOT_SIZE
            trades.append({"entry_date": side["open_date"], "expiry": expiry, "pnl": side["pnl"]})
    return trades


def run_variant_b(closes: pd.Series, expiries: list[date]) -> list[dict]:
    """Hybrid — both sides open day 1, asymmetric deltas per trend (tighter
    delta on the trend side, looser on the counter-trend side), each side
    closed independently at STOP_LOSS_MULT x credit or left to ride to
    expiry (no PT taken early — 'let the winner decay to zero' per the doc)."""
    trades = []
    for i, expiry in enumerate(expiries):
        entry = expiries[i - 1] + timedelta(days=1) if i > 0 else expiries[0] - timedelta(days=30)
        entry_row = closes[closes.index >= entry]
        if entry_row.empty:
            continue
        entry_date = entry_row.index[0]
        rv = trailing_rv(closes, entry_date)
        med = trailing_median_rv(closes, entry_date)
        if np.isnan(rv) or np.isnan(med) or rv <= med:
            continue

        S0 = float(closes[closes.index <= entry_date].iloc[-1])
        T0 = max((expiry - entry_date).days / 365, 1 / 365)
        trend = _trend(closes, entry_date)
        if trend == "bullish":
            put_delta, call_delta = 0.11, 0.165
        elif trend == "bearish":
            put_delta, call_delta = 0.165, 0.11
        else:
            put_delta, call_delta = 0.15, 0.15

        sides = {}
        for side_name, opt_type, target_delta in (("put", "PE", put_delta), ("call", "CE", call_delta)):
            short_k = delta_strike(S0, T0, rv, target_delta, opt_type)
            long_k = short_k - WING if opt_type == "PE" else short_k + WING
            credit = _spread_value(S0, short_k, long_k, opt_type, T0, rv)
            sides[side_name] = {
                "opt_type": opt_type, "short_k": short_k, "long_k": long_k,
                "credit": credit, "closed": False, "pnl": None,
            }

        window = closes[(closes.index >= entry_date) & (closes.index <= expiry)]
        for d in window.index:
            for side in sides.values():
                if side["closed"]:
                    continue
                T = max((expiry - d).days / 365, 0)
                S = float(closes[d])
                val = _spread_value(S, side["short_k"], side["long_k"], side["opt_type"], T, rv)
                sl_level = side["credit"] * (1 + STOP_LOSS_MULT)
                if val >= sl_level or d >= expiry:
                    side["pnl"] = (side["credit"] - val) * LOT_SIZE
                    side["closed"] = True
        for side in sides.values():
            if not side["closed"]:
                S = float(closes[closes.index <= expiry].iloc[-1])
                val = _spread_value(S, side["short_k"], side["long_k"], side["opt_type"], 0, rv)
                side["pnl"] = (side["credit"] - val) * LOT_SIZE
            trades.append({"entry_date": entry_date, "expiry": expiry, "pnl": side["pnl"]})
    return trades


def summarize(trades: list[dict], label: str) -> None:
    if not trades:
        print(f"{label}: no trades")
        return
    pnls = [t["pnl"] for t in trades]
    wins = sum(1 for p in pnls if p > 0)
    print(
        f"{label}: n={len(pnls)}  win%={100*wins/len(pnls):.1f}  "
        f"total/lot=Rs{sum(pnls):.2f}  avg/lot=Rs{sum(pnls)/len(pnls):.2f}  "
        f"worst=Rs{min(pnls):.2f}  best=Rs{max(pnls):.2f}"
    )


def main():
    closes = _historical_daily_closes()
    print(f"NIFTY daily closes: {len(closes)} days, {closes.index.min()} to {closes.index.max()}\n")
    expiries = _month_end_expiries(closes)

    trades_a = run_variant_a(closes, expiries)
    trades_b = run_variant_b(closes, expiries)

    print("Variant A (current design — legging in, morph at half-cycle):")
    summarize(trades_a, "  A")
    print("\nVariant B (hybrid — open both day 1, asymmetric delta, stop-and-hold):")
    summarize(trades_b, "  B")

    mid = len(expiries) // 2
    mid_date = expiries[mid] if expiries else None
    if mid_date:
        a1 = [t for t in trades_a if t["entry_date"] <= mid_date]
        a2 = [t for t in trades_a if t["entry_date"] > mid_date]
        b1 = [t for t in trades_b if t["entry_date"] <= mid_date]
        b2 = [t for t in trades_b if t["entry_date"] > mid_date]
        print("\nChronological split (first half vs second half of history):")
        summarize(a1, "  A H1")
        summarize(a2, "  A H2")
        summarize(b1, "  B H1")
        summarize(b2, "  B H2")


if __name__ == "__main__":
    main()
