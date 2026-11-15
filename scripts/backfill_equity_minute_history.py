#!/usr/bin/env python3
"""One-shot backfill of per-stock 1-min OHLCV history for Kronos daily features.

Read-only against the broker REST API: get_time_price_series() only — NO orders,
NO websocket, NO service restarts. Writes one CSV per Kronos universe symbol to
the directory Kronos reads via load_minute():

    <OUT>/<SYMBOL>.csv   cols: timestamp,open,high,low,close,volume

SYMBOL = the Kronos universe ticker (TATAMOTORS, LTIM, MM — NOT the master alias),
because stock_trend_orb.py's SECTOR keys are these. The broker master rename is
resolved only for the token lookup (TATAMOTORS->TMPV, LTIM->LTM, MM->M&M).

Idempotent: re-running merges by timestamp (keep=last), so re-runs just refresh.

Usage: python3 backfill_equity_minute_history.py [--days 35] [--out DIR]
"""

import argparse
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import pandas as pd

JARVIS = "/home/trading_ceo/projects/jarvis"
ANTARIKSH = "/home/trading_ceo/projects/antariksh"
MASTER = os.path.join(ANTARIKSH, "data", "masters", "NSE_symbols.txt")
DEFAULT_OUT = "/home/trading_ceo/projects/kronos/data/minute"
IST = timezone(timedelta(hours=5, minutes=30))

# Kronos ticker -> broker master Symbol (renames); everything else is literal.
ALIASES = {"TATAMOTORS": "TMPV", "LTIM": "LTM", "MM": "M&M"}

UNIVERSE = (
    "HDFCBANK,ICICIBANK,SBIN,AXISBANK,KOTAKBANK,INDUSINDBK,BANKBARODA,PNB,FEDERALBNK,"
    "AUBANK,BAJFINANCE,BAJAJFINSV,SHRIRAMFIN,CHOLAFIN,HDFCLIFE,SBILIFE,INFY,TCS,HCLTECH,"
    "WIPRO,TECHM,LTIM,RELIANCE,ONGC,BPCL,IOC,COALINDIA,NTPC,POWERGRID,TATAPOWER,TATASTEEL,"
    "JSWSTEEL,HINDALCO,VEDL,SAIL,MARUTI,MM,M&M,TATAMOTORS,TMPV,BAJAJ-AUTO,EICHERMOT,"
    "HEROMOTOCO,SUNPHARMA,DRREDDY,CIPLA,DIVISLAB,APOLLOHOSP,HINDUNILVR,ITC,NESTLEIND,"
    "BRITANNIA,TATACONSUM,LT,ADANIENT,ADANIPORTS,ULTRACEMCO,GRASIM,BHARTIARTL,TITAN,"
    "ASIANPAINT,TRENT,BEL,HAL"
).split(",")

COLS = ["timestamp", "open", "high", "low", "close", "volume"]
SRC = {"open": "into", "high": "inth", "low": "intl", "close": "intc", "volume": "intv"}


def ensure_master() -> None:
    """Download NSE master if missing (URL lives in config.token_resolver)."""
    if os.path.exists(MASTER):
        return
    sys.path.insert(0, ANTARIKSH)
    from config.token_resolver import _download_master

    _download_master("NSE")


def load_tokens() -> dict:
    ensure_master()
    m = pd.read_csv(
        MASTER,
        header=None,
        names=["exch", "token", "lot", "symbol", "tsym", "inst", "tick", "extra"],
        low_memory=False,
    )
    eq = m[m.inst.astype(str).str.strip() == "EQ"].drop_duplicates("symbol")
    return dict(zip(eq.symbol.astype(str).str.strip(), eq.token))


def resolve_token(sym: str, tokens: dict):
    for key in (ALIASES.get(sym), sym):
        if key and key in tokens:
            return tokens[key]
    return None


def fetch(api, token: str, start: datetime, end: datetime, chunk_days: int = 7) -> list:
    """Pull 1-min bars in <=chunk_days windows; retry each window up to 3x."""
    rows, cur = [], start
    while cur < end:
        nxt = min(cur + timedelta(days=chunk_days), end)
        st, et = int(cur.timestamp()), int(nxt.timestamp())
        r = None
        for _ in range(3):
            try:
                r = api.get_time_price_series(
                    exchange="NSE", token=token, starttime=st, endtime=et, interval="1"
                )
                break
            except Exception:
                r = None
                time.sleep(1.5)
        if r:
            rows.extend(r)
        cur = nxt
        time.sleep(0.4)
    return rows


def to_frame(rows: list) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=COLS)
    df = pd.DataFrame(rows)
    df["timestamp"] = pd.to_datetime(df["time"], format="%d-%m-%Y %H:%M:%S")
    for col, src in SRC.items():
        df[col] = pd.to_numeric(df[src], errors="coerce")
    df = df[COLS].dropna(subset=["open", "high", "low", "close"])
    # NSE cash session only: drop junk pre-open / post-close bars.
    hm = df.timestamp.dt.strftime("%H:%M")
    df = df[(hm >= "09:15") & (hm <= "15:29")]
    return df.sort_values("timestamp").reset_index(drop=True)


def merge_write(new: pd.DataFrame, path: str) -> int:
    if new.empty:
        return 0
    frames = [new]
    if os.path.exists(path):
        old = pd.read_csv(path)
        old.columns = [c.lower().strip() for c in old.columns]
        tcol = next(
            (c for c in ("timestamp", "date", "datetime", "time") if c in old.columns),
            old.columns[0],
        )
        old = old.rename(columns={tcol: "timestamp"})
        old["timestamp"] = pd.to_datetime(old["timestamp"], errors="coerce")
        frames.append(old[[c for c in COLS if c in old.columns]])
    df = pd.concat(frames, ignore_index=True)
    df = df.dropna(subset=["timestamp"])
    df = df.drop_duplicates(subset="timestamp", keep="last").sort_values("timestamp")
    df["timestamp"] = df["timestamp"].dt.strftime("%Y-%m-%d %H:%M:%S")
    df.to_csv(path, index=False, columns=COLS)
    return len(df)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=35, help="calendar days of history")
    ap.add_argument("--out", default=DEFAULT_OUT, help="dir for <SYMBOL>.csv")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)

    sys.path.insert(0, JARVIS)
    from trade_monitor_engine import get_shoonya_api

    api = get_shoonya_api()
    if api is None:
        sys.exit("BLOCKED: no broker session (get_shoonya_api returned None)")

    tokens = load_tokens()
    end = datetime.now(IST)
    start = end - timedelta(days=a.days)

    summary = []
    failed = []
    for sym in UNIVERSE:
        tok = resolve_token(sym, tokens)
        if tok is None:
            failed.append(f"{sym}(no token)")
            print(f"[SKIP] {sym}: no EQ token in master", flush=True)
            continue
        try:
            new = to_frame(fetch(api, tok, start, end))
            if new.empty:
                failed.append(f"{sym}(no bars)")
                print(f"[WARN] {sym}: 0 bars this window", flush=True)
                continue
            path = os.path.join(a.out, f"{sym}.csv")
            total = merge_write(new, path)
            summary.append((sym, len(new), total, new.timestamp.min(), new.timestamp.max()))
            print(
                f"[OK] {sym:12s} tok={str(tok):7s} +{len(new):5d} bars "
                f"-> {total:6d} rows ({new.timestamp.min()} .. {new.timestamp.max()})",
                flush=True,
            )
        except Exception as e:
            failed.append(f"{sym}({type(e).__name__})")
            print(f"[FAIL] {sym}: {e}", flush=True)

    print("\n" + "=" * 92)
    print(f"{'SYMBOL':12s} {'NEW':>6s} {'ROWS':>7s}  {'FIRST':19s}  {'LAST':19s}")
    print("-" * 92)
    for sym, nnew, total, lo, hi in summary:
        print(f"{sym:12s} {nnew:6d} {total:7d}  {str(lo):19s}  {str(hi):19s}")
    print("=" * 92)
    print(f"symbols OK: {len(summary)}/{len(UNIVERSE)}  |  writes -> {a.out}")
    if failed:
        print("FAILED: " + ", ".join(failed))


if __name__ == "__main__":
    main()
