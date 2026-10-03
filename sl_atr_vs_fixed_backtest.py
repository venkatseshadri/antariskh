"""ATR-trailing SL (ORBITER's real orbiter_initial_tsl/orbiter_tsl_ratchet,
short-leg-premium basis, ATR multiplier=1.5) vs a FIXED non-trailing SL at
1.5x entry short-leg premium — same PT/EXPIRY rules held constant for both,
only the SL layer differs, to isolate that one variable.

Real data used: NIFTY daily closes + real ATR/BB/VWAP/max-pain from
market_data_enriched (2026-05-29 to 2026-07-30, 40 real trading days — all
we have; NEUTRON+'s own monthly cadence only allows ~1 real cycle in that
window, so entries here are weekly-Friday (vol-filter gated, same test as
NEUTRON+'s own trailing_rv > trailing_median_rv) purely to get enough real
entries to compare the two SL mechanisms on. Strike selection uses the real
gate2_strikes() with real historical BB/VWAP/max-pain per entry day. Premium
path is Black-Scholes off real daily spot closes, sigma held at entry value
(no historical IV surface available) — same bs_fallback formula the live
system itself uses when a real quote isn't available. Not a claim that this
reproduces NEUTRON+'s actual real-order fills.
"""
import sqlite3
from datetime import date, datetime

import pandas as pd

from backtester import black_scholes_put
from neutron.archive.monthly_ic_pilot import trailing_rv, trailing_median_rv, RISK_FREE_RATE, SL_MULT, PT_FRAC
from orbiter_monthly import gate2_strikes, orbiter_initial_tsl, orbiter_tsl_ratchet, orbiter_catastrophe_stop

DB = "/home/trading_ceo/projects/varaha/data/capture_nifty.sqlite"
STEP, WING_STRIKES, LOT = 50, 2, 65


def load_daily_rows():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    df = pd.read_sql(
        """
        SELECT e.* FROM market_data_enriched e
        INNER JOIN (
            SELECT date(timestamp) d, MAX(timestamp) ts FROM market_data_enriched
            WHERE instrument='NIFTY' GROUP BY d
        ) last ON e.timestamp = last.ts
        WHERE e.instrument='NIFTY' ORDER BY e.timestamp
        """,
        con,
    )
    con.close()
    df["day"] = pd.to_datetime(df["timestamp"]).dt.date
    return df.set_index("day")


def run():
    rows = load_daily_rows()
    closes = rows["spot"].astype(float)
    dates = list(closes.index)

    trades = []
    cycle = None
    for d in dates:
        if cycle is not None:
            row = rows.loc[d]
            S = float(closes[d])
            T = max((cycle["expiry"] - d).days / 365, 0)
            sigma = cycle["sigma"]
            short_ltp = black_scholes_put(S, cycle["short_k"], T, RISK_FREE_RATE, sigma)
            hedge_ltp = black_scholes_put(S, cycle["hedge_k"], T, RISK_FREE_RATE, sigma)
            value = short_ltp - hedge_ltp
            atr = row.get("atr")
            atr = float(atr) if atr and atr == atr else None

            pt_level = cycle["credit"] * (1 - PT_FRAC)
            static_sl_level = cycle["credit"] * (1 + SL_MULT)
            is_expiry_day = d >= cycle["expiry"]

            for method in ("ATR", "FIXED"):
                m = cycle[method]
                if m["done"]:
                    continue
                reason = None
                if value <= pt_level:
                    reason = "PT"
                elif value >= static_sl_level:
                    reason = "STATIC_SL"
                elif is_expiry_day:
                    reason = "EXPIRY"
                elif method == "ATR" and atr is not None:
                    m["dynamic_sl"] = orbiter_tsl_ratchet(
                        m["dynamic_sl"], cycle["entry_short_ltp"], short_ltp, atr
                    )
                    catastrophe = orbiter_catastrophe_stop(m["dynamic_sl"])
                    if short_ltp >= catastrophe:
                        reason = "CATASTROPHE_STOP"
                    elif short_ltp >= m["dynamic_sl"]:
                        reason = "TSL_ATR"
                elif method == "FIXED" and short_ltp >= m["fixed_trigger"]:
                    reason = "FIXED_SL"

                if reason:
                    pnl = (cycle["credit"] - value) * LOT
                    m.update(done=True, exit_date=d, reason=reason, pnl=pnl, value=value)

            if cycle["ATR"]["done"] and cycle["FIXED"]["done"]:
                trades.append(cycle)
                cycle = None
            continue

        rv, med = trailing_rv(closes, d), trailing_median_rv(closes, d)
        if pd.isna(rv) or pd.isna(med) or rv <= med:
            continue
        row = rows.loc[d]
        S0 = float(closes[d])
        smap = gate2_strikes(row.to_dict(), S0, wing_strikes=WING_STRIKES, step=STEP)
        short_k, hedge_k = smap.put_short, smap.put_hedge
        wing = abs(hedge_k - short_k)
        if wing <= 0:
            continue
        T0 = max(7 / 365, 1 / 365)  # ~weekly proxy hold
        entry_short_ltp = black_scholes_put(S0, short_k, T0, RISK_FREE_RATE, rv)
        entry_hedge_ltp = black_scholes_put(S0, hedge_k, T0, RISK_FREE_RATE, rv)
        credit = entry_short_ltp - entry_hedge_ltp
        if credit <= 1.0:
            continue
        atr0 = row.get("atr")
        atr0 = float(atr0) if atr0 and atr0 == atr0 else None
        expiry = d + pd.Timedelta(days=7)
        cycle = {
            "entry_date": d,
            "expiry": expiry.date() if hasattr(expiry, "date") else expiry,
            "short_k": short_k,
            "hedge_k": hedge_k,
            "wing": wing,
            "sigma": rv,
            "credit": credit,
            "entry_short_ltp": entry_short_ltp,
            "ATR": {"done": False, "dynamic_sl": orbiter_initial_tsl(entry_short_ltp, atr0)},
            "FIXED": {"done": False, "fixed_trigger": entry_short_ltp * 1.5},
        }

    return trades


def summarize(trades, method):
    rows = [t[method] for t in trades]
    n = len(rows)
    if n == 0:
        return {"n": 0}
    total = sum(r["pnl"] for r in rows)
    wins = sum(1 for r in rows if r["pnl"] > 0)
    by_reason = {}
    for r in rows:
        by_reason[r["reason"]] = by_reason.get(r["reason"], 0) + 1
    worst = min(r["pnl"] for r in rows)
    return {
        "n": n, "win_rate": round(100 * wins / n, 1), "total": round(total, 2),
        "avg": round(total / n, 2), "worst": round(worst, 2), "by_reason": by_reason,
    }


def main():
    trades = run()
    print(f"real entries found: {len(trades)}  (NIFTY, any-day vol-filter, ~7-day-hold proxy, 2026-05-29..2026-07-30)")
    for method in ("ATR", "FIXED"):
        s = summarize(trades, method)
        print(f"  {method:>6}: {s}")
    print("\nper-trade:")
    for t in trades:
        a, f = t["ATR"], t["FIXED"]
        print(
            f"  entry={t['entry_date']} short_k={t['short_k']} hedge_k={t['hedge_k']} credit={t['credit']:.2f}  "
            f"ATR: {a['exit_date']} {a['reason']:<16} pnl={a['pnl']:>9.2f}  |  "
            f"FIXED: {f['exit_date']} {f['reason']:<16} pnl={f['pnl']:>9.2f}"
        )


if __name__ == "__main__":
    main()
