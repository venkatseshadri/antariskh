"""Real-data backtest of the hypothesis raised in session 2026-08-18: on days
Gate1 blocks IC entry (ADX>25 or CPR narrow) AND Supertrend/EMA-stack agree on
a direction, does a small directional credit spread in that direction beat
staying flat? Answers whether this applies to NIFTY (NEUTRON+/HYDROGEN+'s
primary index) and SENSEX separately.

Real data only: market_data_enriched (Penguin capture, 2026-05-29 to today)
for gate replication + direction signals, combined_daily_closes() for real
spot path, black_scholes_call/put (same functions PROTON+/NEUTRON+ use live)
for entry/exit pricing. No fabricated numbers.

CAVEAT stated up front, not buried: real capture history is ~2.5 months
(~60 trading days). Sample size on any one bucket will be small -- this is
a directional read, not a statistically robust edge.
"""
import sqlite3
from datetime import date, timedelta

import numpy as np
import pandas as pd

from backtester import black_scholes_call, black_scholes_put
from config.sqlite_schema import get_sqlite_capture_path
from proton_live import combined_daily_closes

RISK_FREE_RATE = 0.06
ADX_MAX = 25.0
CPR_WIDE_PCT_MIN = 0.25  # gate1.cpr_wide_pct_min, same as live config
ENTRY_HOUR = "10:15"  # matches roughly when this session's decision was made


def daily_snapshot(instrument: str) -> pd.DataFrame:
    """One row per trading day, closest to ENTRY_HOUR — matches how a live
    decision would actually see the data (not end-of-day hindsight)."""
    path = get_sqlite_capture_path(instrument)
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        "SELECT timestamp, adx, cpr_width_pct, bb_width, supertrend_direction, "
        "st_consensus, ema_20, ema_50, structure_type, spot "
        "FROM market_data_enriched WHERE instrument=? ORDER BY timestamp"
        , (instrument,),
    ).fetchall()
    con.close()
    df = pd.DataFrame([dict(r) for r in rows])
    df["date"] = df["timestamp"].str[:10]
    df["time"] = df["timestamp"].str[11:16]
    df["hour_diff"] = df["time"].apply(lambda t: abs(
        (int(t[:2]) * 60 + int(t[3:5])) - (int(ENTRY_HOUR[:2]) * 60 + int(ENTRY_HOUR[3:5]))
    ))
    idx = df.groupby("date")["hour_diff"].idxmin()
    return df.loc[idx].sort_values("date").reset_index(drop=True)


def gate1_blocked_with_direction(row) -> str | None:
    """Replicates orbiter.py's real gate1_regime_core (ADX<=25 AND CPR wide ->
    PASS, else BLOCKED). Returns None if PASSED (no trade — matches live) or
    if BLOCKED but direction signals disagree (no confirmed lean). Returns
    'bear' or 'bull' only when Supertrend direction, st_consensus, AND the
    EMA20-vs-EMA50 relationship all agree — the same 3-signal bar used in
    session (Supertrend x2 + EMA stack), not a single noisy indicator."""
    adx = row["adx"]
    cpr_pct = row["cpr_width_pct"]
    if adx is None or cpr_pct is None:
        return None
    cpr_wide = abs(cpr_pct) >= CPR_WIDE_PCT_MIN
    adx_ok = adx <= ADX_MAX
    if adx_ok and cpr_wide:
        return None  # PASSED: sideways, IC-eligible, not this hypothesis's domain

    st_dir = row["supertrend_direction"]
    consensus = row["st_consensus"]
    ema20, ema50 = row["ema_20"], row["ema_50"]
    if st_dir is None or consensus is None or ema20 is None or ema50 is None:
        return None
    ema_lean = "bearish" if ema20 < ema50 else "bullish"
    if st_dir == consensus == ema_lean == "bearish":
        return "bear"
    if st_dir == consensus == ema_lean == "bullish":
        return "bull"
    return None  # signals disagree -- no confirmed lean, matches "don't force it"


def simulate_credit_spread(closes: pd.Series, entry_date: date, direction: str,
                            hold_days: int, wing: float, gap: float, rv: float) -> dict | None:
    """Defined-risk credit spread (bear call above spot / bull put below spot),
    short strike ~1 gap OTM, same wing width style NEUTRON+/HYDROGEN+ actually
    use live. Priced via Black-Scholes at entry and at exit using the REAL
    spot path — rv held flat from entry (no real historical IV-path capture
    exists to do better; this is the same simplification other backtests in
    this repo already make, e.g. sensex_weekly_ic_backtest.py)."""
    idx_dates = closes.index
    future = idx_dates[idx_dates > entry_date]
    if len(future) < hold_days:
        return None
    exit_date = future[hold_days - 1]
    S0 = float(closes.loc[entry_date]) if entry_date in closes.index else None
    if S0 is None:
        prior = idx_dates[idx_dates <= entry_date]
        if len(prior) == 0:
            return None
        S0 = float(closes.loc[prior[-1]])
    S1 = float(closes.loc[exit_date])
    T0 = max(hold_days / 252, 1 / 252)
    T1 = max((hold_days - hold_days) / 252, 1 / 365)  # held to the horizon, expiring same day pricing

    atm = round(S0 / gap) * gap
    if direction == "bear":
        short_k, hedge_k = atm + gap, atm + gap + wing
        entry_credit = black_scholes_call(S0, short_k, T0, RISK_FREE_RATE, rv) - black_scholes_call(S0, hedge_k, T0, RISK_FREE_RATE, rv)
        exit_value = black_scholes_call(S1, short_k, 1 / 365, RISK_FREE_RATE, rv) - black_scholes_call(S1, hedge_k, 1 / 365, RISK_FREE_RATE, rv)
    else:
        short_k, hedge_k = atm - gap, atm - gap - wing
        entry_credit = black_scholes_put(S0, short_k, T0, RISK_FREE_RATE, rv) - black_scholes_put(S0, hedge_k, T0, RISK_FREE_RATE, rv)
        exit_value = black_scholes_put(S1, short_k, 1 / 365, RISK_FREE_RATE, rv) - black_scholes_put(S1, hedge_k, 1 / 365, RISK_FREE_RATE, rv)

    pnl_per_lot = entry_credit - exit_value
    max_loss_per_lot = wing - entry_credit
    return {
        "entry_date": str(entry_date), "exit_date": str(exit_date), "direction": direction,
        "S0": S0, "S1": S1, "entry_credit": round(entry_credit, 2), "pnl_per_lot": round(pnl_per_lot, 2),
        "max_loss_per_lot": round(max_loss_per_lot, 2),
    }


def run(instrument: str, gap: float, wing: float, hold_days: int) -> pd.DataFrame:
    snap = daily_snapshot(instrument)
    closes = combined_daily_closes(instrument)
    trades = []
    for _, row in snap.iterrows():
        direction = gate1_blocked_with_direction(row)
        if direction is None:
            continue
        entry_date = date.fromisoformat(row["date"])
        rv_window = closes[closes.index <= entry_date].tail(20)
        if len(rv_window) < 5:
            continue
        rv = float(np.log(rv_window / rv_window.shift(1)).std() * np.sqrt(252))
        if not np.isfinite(rv) or rv <= 0:
            continue
        trade = simulate_credit_spread(closes, entry_date, direction, hold_days, wing, gap, rv)
        if trade:
            trades.append(trade)
    return pd.DataFrame(trades)


if __name__ == "__main__":
    print("=== NEUTRON+-style (NIFTY, monthly-horizon ~15 trading days, wing=150) ===")
    df = run("NIFTY", gap=50, wing=150, hold_days=15)
    print(df.to_string(index=False) if len(df) else "no qualifying trades")
    if len(df):
        print(f"\nn={len(df)} win_rate={100*(df.pnl_per_lot>0).mean():.1f}% avg_pnl={df.pnl_per_lot.mean():.2f} total={df.pnl_per_lot.sum():.2f}")

    print("\n=== HYDROGEN+-style (NIFTY, weekly-horizon ~5 trading days, wing=50) ===")
    df2 = run("NIFTY", gap=50, wing=50, hold_days=5)
    print(df2.to_string(index=False) if len(df2) else "no qualifying trades")
    if len(df2):
        print(f"\nn={len(df2)} win_rate={100*(df2.pnl_per_lot>0).mean():.1f}% avg_pnl={df2.pnl_per_lot.mean():.2f} total={df2.pnl_per_lot.sum():.2f}")

    print("\n=== SENSEX, monthly-horizon (wing=300) ===")
    df3 = run("SENSEX", gap=100, wing=300, hold_days=15)
    print(df3.to_string(index=False) if len(df3) else "no qualifying trades")
    if len(df3):
        print(f"\nn={len(df3)} win_rate={100*(df3.pnl_per_lot>0).mean():.1f}% avg_pnl={df3.pnl_per_lot.mean():.2f} total={df3.pnl_per_lot.sum():.2f}")

    print("\n=== SENSEX, weekly-horizon (wing=100) ===")
    df4 = run("SENSEX", gap=100, wing=100, hold_days=5)
    print(df4.to_string(index=False) if len(df4) else "no qualifying trades")
    if len(df4):
        print(f"\nn={len(df4)} win_rate={100*(df4.pnl_per_lot>0).mean():.1f}% avg_pnl={df4.pnl_per_lot.mean():.2f} total={df4.pnl_per_lot.sum():.2f}")
