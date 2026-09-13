"""Backtest of the VWAP+EMA(25) divergence / swing-break strategy from the
YouTube video (transcript in chat, 2026-08-19), applied to real NIFTY 1-min
data (trading-knowledge-base/nifty_minute_2015_2026.csv, same file NEUTRON+'s
backtest uses). Research only, not wired into ATOM.

Honest caveats, stated up front (never silently fabricate):
  - Volume is 0 throughout the source file -- NIFTY spot is a computed index,
    not a traded instrument, no real traded volume exists for it. True VWAP
    needs volume weighting. Substitute used: session-anchored cumulative
    average of typical price (H+L+C)/3 -- the standard index-VWAP proxy, NOT
    a real volume-weighted number. Flagged, not hidden.
  - The video never precisely defines "swing break" -- it's eyeballed on a
    line chart. Formalized here as: a fractal pivot high/low over a
    +/-LOOKBACK bar window (a standard, defensible TA definition, not the
    only possible one). Results are conditional on this specific choice.
  - Entry timeframe 5-min, exit timeframe 15-min, per the video. Tested on
    NIFTY index points (not options/futures), which is the standard way to
    validate a technical setup before mapping to real execution costs
    (spread, slippage, brokerage) -- those are NOT included here.
  - Fixed SL = 0.5% of entry price, per the video, no ATR/dynamic sizing.
  - One position at a time, no pyramiding, NSE cash hours only (9:15-15:30).
"""
import numpy as np
import pandas as pd

DATA_PATH = "/home/trading_ceo/projects/trading-knowledge-base/nifty_minute_2015_2026.csv"
LOOKBACK = 5          # bars each side for a pivot to count as a swing high/low
EMA_LEN = 25
FIXED_SL_PCT = 0.005   # 0.5%, per the video


def load_minute_data() -> pd.DataFrame:
    df = pd.read_csv(DATA_PATH, parse_dates=["date"])
    df = df.set_index("date").sort_index()
    return df


def resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    o = df["open"].resample(rule).first()
    h = df["high"].resample(rule).max()
    l = df["low"].resample(rule).min()
    c = df["close"].resample(rule).last()
    out = pd.DataFrame({"open": o, "high": h, "low": l, "close": c}).dropna()
    # NSE cash session only
    out = out.between_time("09:15", "15:30")
    return out


def session_vwap_proxy(df: pd.DataFrame) -> pd.Series:
    """Session-anchored cumulative average of typical price -- see module
    docstring caveat: NOT volume-weighted, real volume doesn't exist here."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    day = df.index.date
    return tp.groupby(day).cumsum() / (pd.Series(1, index=df.index).groupby(day).cumsum())


def swing_pivots(df: pd.DataFrame, lookback: int = LOOKBACK) -> tuple[pd.Series, pd.Series]:
    """Fractal pivot: a bar's high/low that is the max/min within a
    +/-lookback window around it. Returns (swing_high, swing_low) as the
    MOST RECENT confirmed pivot value as-of each bar (shifted forward so no
    lookahead -- a pivot at bar i is only known confirmed at bar i+lookback)."""
    is_high = df["high"] == df["high"].rolling(2 * lookback + 1, center=True).max()
    is_low = df["low"] == df["low"].rolling(2 * lookback + 1, center=True).min()
    swing_high_val = df["high"].where(is_high).shift(lookback)  # confirmed lookback bars later
    swing_low_val = df["low"].where(is_low).shift(lookback)
    return swing_high_val.ffill(), swing_low_val.ffill()


def build_5m_signals(df5: pd.DataFrame) -> pd.DataFrame:
    df = df5.copy()
    df["ema"] = df["close"].ewm(span=EMA_LEN, adjust=False).mean()
    df["vwap"] = session_vwap_proxy(df)
    df["gap"] = (df["ema"] - df["vwap"]).abs()
    df["gap_expanding"] = df["gap"] > df["gap"].shift(3)  # divergence check: gap wider than 3 bars ago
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
    position = None  # {"dir": "LONG"/"SHORT", "entry_price": .., "entry_ts": .., "sl": ..}

    for ts, row in df5.iterrows():
        if position is None:
            if row["long_signal"]:
                position = {"dir": "LONG", "entry_price": row["close"], "entry_ts": ts,
                            "sl": row["close"] * (1 - FIXED_SL_PCT)}
            elif row["short_signal"]:
                position = {"dir": "SHORT", "entry_price": row["close"], "entry_ts": ts,
                            "sl": row["close"] * (1 + FIXED_SL_PCT)}
            continue

        # fixed SL check on 5-min bar first (tighter granularity, safety)
        if position["dir"] == "LONG" and row["low"] <= position["sl"]:
            trades.append({**position, "exit_price": position["sl"], "exit_ts": ts, "reason": "SL"})
            position = None
            continue
        if position["dir"] == "SHORT" and row["high"] >= position["sl"]:
            trades.append({**position, "exit_price": position["sl"], "exit_ts": ts, "reason": "SL"})
            position = None
            continue

        # 15-min swing-break exit: look at the most recent 15-min bar available as-of ts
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

    # force-close any open position at data end (EOD would be the real rule; end-of-file here)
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

    # chronological split, same discipline as other backtests in this repo
    n = len(trades)
    mid = n // 2
    h1, h2 = pnls[:mid], pnls[mid:]
    if len(h1) and len(h2):
        print(f"H1: n={len(h1)} avg={h1.mean():.2f} total={h1.sum():.1f}")
        print(f"H2: n={len(h2)} avg={h2.mean():.2f} total={h2.sum():.1f}")


def main():
    print("Loading real NIFTY 1-min data...")
    raw = load_minute_data()
    print(f"{len(raw)} rows, {raw.index.min()} to {raw.index.max()}\n")

    df5 = resample(raw, "5min")
    df15 = resample(raw, "15min")
    df5 = build_5m_signals(df5)

    print("Running backtest (full history, real data, no cherry-picking)...")
    trades = run_backtest(df5, df15)
    summarize(trades)


if __name__ == "__main__":
    main()
