"""Same strategy as nifty_vwap_ema_swing_backtest.py, but using REAL NIFTY
futures volume (python-trader/varaha/data/capture_nifty-fut.sqlite) for a
genuine volume-weighted VWAP instead of the typical-price proxy.

Honest caveat, stated up front: this capture only covers 2026-06-12 to
2026-08-19 (~45 trading days) -- live capture, not a long history. Real
volume-weighting, but a MUCH smaller, more recent sample than the 11-year
spot-index backtest. Treat this as "does it look promising on real recent
data," not a statistically robust multi-year validation -- that's what the
spot version is for. Volume in the raw table is CUMULATIVE per session
(resets each day), diffed here into real per-bar volume.
"""
import sqlite3
import numpy as np
import pandas as pd

DB_PATH = "/home/trading_ceo/projects/varaha/data/capture_nifty-fut.sqlite"
LOOKBACK = 5
EMA_LEN = 25
FIXED_SL_PCT = 0.005


def load_minute_data() -> pd.DataFrame:
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    df = pd.read_sql(
        "SELECT timestamp, open, high, low, close, volume FROM market_data "
        "WHERE instrument='NIFTY-FUT' ORDER BY timestamp", con,
        parse_dates=["timestamp"],
    )
    con.close()
    df = df.set_index("timestamp").sort_index()
    # cumulative-intraday volume -> real per-bar volume, reset each session
    day = df.index.date
    df["bar_volume"] = df.groupby(day)["volume"].diff().fillna(df["volume"])
    df["bar_volume"] = df["bar_volume"].clip(lower=0)  # any capture glitch -> floor at 0, never negative
    return df


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    o = df["open"].resample(rule).first()
    h = df["high"].resample(rule).max()
    l = df["low"].resample(rule).min()
    c = df["close"].resample(rule).last()
    v = df["bar_volume"].resample(rule).sum()
    out = pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v}).dropna(subset=["close"])
    out = out.between_time("09:15", "15:30")
    return out


def session_vwap_real(df: pd.DataFrame) -> pd.Series:
    """Real volume-weighted VWAP, session-anchored."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = df.index.date
    pv = (tp * df["volume"]).groupby(day).cumsum()
    vol = df["volume"].groupby(day).cumsum().replace(0, np.nan)
    vwap = pv / vol
    return vwap.ffill()


def swing_pivots(df: pd.DataFrame, lookback: int = LOOKBACK) -> tuple[pd.Series, pd.Series]:
    is_high = df["high"] == df["high"].rolling(2 * lookback + 1, center=True).max()
    is_low = df["low"] == df["low"].rolling(2 * lookback + 1, center=True).min()
    swing_high_val = df["high"].where(is_high).shift(lookback)
    swing_low_val = df["low"].where(is_low).shift(lookback)
    return swing_high_val.ffill(), swing_low_val.ffill()


def build_5m_signals(df5: pd.DataFrame) -> pd.DataFrame:
    df = df5.copy()
    df["ema"] = df["close"].ewm(span=EMA_LEN, adjust=False).mean()
    df["vwap"] = session_vwap_real(df)
    df["gap"] = (df["ema"] - df["vwap"]).abs()
    df["gap_expanding"] = df["gap"] > df["gap"].shift(3)
    sh, sl = swing_pivots(df)
    df["swing_high"], df["swing_low"] = sh, sl

    above_both = (df["close"] > df["ema"]) & (df["close"] > df["vwap"])
    below_both = (df["close"] < df["ema"]) & (df["close"] < df["vwap"])
    long_break = df["close"] > df["swing_high"]
    short_break = df["close"] < df["swing_low"]

    df["long_signal"] = above_both & df["gap_expanding"] & long_break
    df["short_signal"] = below_both & df["gap_expanding"] & short_break
    return df


def run_backtest(df5: pd.DataFrame, df15: pd.DataFrame) -> list[dict]:
    sh15, sl15 = swing_pivots(df15)
    df15 = df15.copy()
    df15["swing_high"], df15["swing_low"] = sh15, sl15

    trades = []
    position = None

    for ts, row in df5.iterrows():
        if position is None:
            if row["long_signal"]:
                position = {"dir": "LONG", "entry_price": row["close"], "entry_ts": ts,
                            "sl": row["close"] * (1 - FIXED_SL_PCT)}
            elif row["short_signal"]:
                position = {"dir": "SHORT", "entry_price": row["close"], "entry_ts": ts,
                            "sl": row["close"] * (1 + FIXED_SL_PCT)}
            continue

        if position["dir"] == "LONG" and row["low"] <= position["sl"]:
            trades.append({**position, "exit_price": position["sl"], "exit_ts": ts, "reason": "SL"})
            position = None
            continue
        if position["dir"] == "SHORT" and row["high"] >= position["sl"]:
            trades.append({**position, "exit_price": position["sl"], "exit_ts": ts, "reason": "SL"})
            position = None
            continue

        avail15 = df15.loc[:ts]
        if avail15.empty:
            continue
        last15 = avail15.iloc[-1]
        if position["dir"] == "LONG" and pd.notna(last15["swing_low"]) and last15["close"] < last15["swing_low"]:
            trades.append({**position, "exit_price": row["close"], "exit_ts": ts, "reason": "SWING_15M"})
            position = None
        elif position["dir"] == "SHORT" and pd.notna(last15["swing_high"]) and last15["close"] > last15["swing_high"]:
            trades.append({**position, "exit_price": row["close"], "exit_ts": ts, "reason": "SWING_15M"})
            position = None

    if position is not None:
        last_row = df5.iloc[-1]
        trades.append({**position, "exit_price": last_row["close"], "exit_ts": df5.index[-1], "reason": "EOD_FORCE"})

    return trades


def summarize(trades: list[dict]):
    if not trades:
        print("No trades generated.")
        return
    pnls = []
    for t in trades:
        pts = (t["exit_price"] - t["entry_price"]) if t["dir"] == "LONG" else (t["entry_price"] - t["exit_price"])
        pnls.append(pts)
    pnls = np.array(pnls)
    wins = (pnls > 0).sum()
    reasons = pd.Series([t["reason"] for t in trades]).value_counts()
    print(f"trades={len(trades)}  win%={100*wins/len(pnls):.1f}  "
          f"total_pts={pnls.sum():.1f}  avg_pts={pnls.mean():.2f}  "
          f"worst={pnls.min():.1f}  best={pnls.max():.1f}")
    print("exit reasons:\n", reasons.to_string())


def main():
    print("Loading real NIFTY-FUT 1-min data (real volume)...")
    raw = load_minute_data()
    print(f"{len(raw)} rows, {raw.index.min()} to {raw.index.max()}, "
          f"{len(set(raw.index.date))} trading days\n")

    df5 = resample(raw, "5min")
    df15 = resample(raw, "15min")
    df5 = build_5m_signals(df5)

    print("Running backtest (real volume VWAP, full available history)...")
    trades = run_backtest(df5, df15)
    summarize(trades)


if __name__ == "__main__":
    main()
