"""ATOM++ — VWAP+EMA(25) divergence / swing-break intraday entry, paper pilot
(built 2026-08-19, see chat). Alternative entry/exit signal for ATOM's own
Gamma Scalper tier, run in PARALLEL alongside real ATOM to compare real P&L
over time — same real market data, own state/ledger, zero interaction with
ATOM's own files or positions.

Origin: a YouTube crypto-scalping strategy (transcript pasted in chat),
formalized precisely and backtested against real NIFTY data before this was
built — see tests/scratch/nifty_vwap_ema_swing_backtest.py (11yr spot, proxy
VWAP) and tests/scratch/nifty_fut_vwap_ema_swing_backtest.py (45-day
NIFTY-FUT, real volume-weighted VWAP). Same-window comparison against real
ATOM's own live decision ledger (2026-07-20 to 2026-08-19, 105 closed legs,
₹2,448.50, win% 55.2) was inconclusive -- the swing-break backtest's
apparent edge was dominated by one outlier trade on only 9 samples in that
window, and compared raw directional points against ATOM's defined-risk
spreads, not an apples-to-apples test. This pilot exists to get a real,
same-structure, same-window comparison instead of arguing from a small
backtest.

Structure translation (backtest was raw points/futures-equivalent; ATOM
trades defined-risk credit spreads, so this pilot does too, for a fair
comparison against ATOM's real numbers):
  - LONG signal -> bull_put_spread (sell OTM put, buy further OTM put hedge)
  - SHORT signal -> bear_call_spread (sell OTM call, buy further OTM call hedge)
  - Strike sizing reuses gate2_strikes (same function HYDROGEN+/NEUTRON+ use),
    anchored off this pilot's OWN short-window realized vol * sqrt(T), not
    the shared enriched row's vwap/bb (this signal has its own VWAP/EMA).
  - Entry/exit spread mechanics (_open_side/_price_side) reused directly
    from hydrogen_ic_pilot_orbiter.py -- same proven pricing/fallback logic,
    not reimplemented.

Entry (5-min NIFTY-FUT bars, REAL volume from capture_nifty-fut.sqlite --
NOT the zero-volume spot feed, see backtest scripts' own caveat on this):
  1. EMA(25) and session VWAP (real volume-weighted) computed on 5-min closes.
  2. Divergence filter: |EMA-VWAP| gap wider than 3 bars ago (must be
     expanding, not flat/consolidated) -- same rule as the backtest.
  3. Direction: close above BOTH lines -> long; below BOTH -> short.
  4. Trigger: close breaks the most recent confirmed 5-min swing pivot
     (fractal high/low, +/-5 bar lookback, shifted so no lookahead) in the
     signal direction.
  Entries stop at ENTRY_CUTOFF (14:45) -- needs real time left in the session
  for a 15-min exit signal to have a chance to fire before EOD.

Exit, checked every tick, first match wins:
  1. EOD_HARD -- force close at/after EOD_HARD_TIME (15:15), same reason
     name ATOM's own real ledger already uses for this exact situation.
  2. Fixed SL -- underlying moves 0.5% against entry price (video's own
     rule, no ATR/dynamic sizing, deliberately kept identical to what was
     backtested).
  3. 15-min swing-break against the position (same fractal pivot logic,
     15-min timeframe) -- exit is NOT indicator-based, matching the video
     and the backtest exactly.

Paper only. No LIVE_ENABLED path exists in this file at all -- unlike
HYDROGEN+/NEUTRON+/PROTON+, which started paper and had a live path added
later after real validation, this hasn't earned that yet. Every entry here
is a dry_run event, same shape as those tiers' own dry_run logging, so a
live path could be added later without changing this file's core logic --
but that is explicitly NOT today's task.

Run every 5 min during NSE market hours via a cron wrapper (not installed
anywhere yet -- separate explicit step, matching this project's own
go-live discipline, see chat 2026-08-19 re: nucleus_rotation.py's near-miss
earlier the same night).
"""
from __future__ import annotations

import sys
import os
projects_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../projects"))
if projects_dir not in sys.path:
    sys.path.insert(0, projects_dir)

import inspect
import json
import sqlite3
from datetime import date, datetime, time
from pathlib import Path

import numpy as np
import pandas as pd

from config.token_resolver import resolve_weekly_expiry, TokenResolver
from config.lot_size import get_lot_size
from backtester import black_scholes_call, black_scholes_put
from orbiter_monthly import gate2_strikes, orbiter_initial_tsl
from hydrogen_ic_pilot_orbiter import (
    _resolve_two_legs_weekly,
    _price_spread,
    RISK_FREE_RATE,
)
from elements.action_types import ENTER, EXIT

INSTRUMENT = "NIFTY"
STEP = 50
WING_STRIKES = 3
LOOKBACK = 5           # fractal pivot lookback, bars each side
EMA_LEN = 25
FIXED_SL_PCT = 0.005    # 0.5%, per the source video, unchanged from the backtest
ENTRY_CUTOFF = "14:45"  # no new entries this close to EOD -- needs runway for a 15m exit signal
EOD_HARD_TIME = "15:15"
RV_WINDOW = 20           # bars, for this pilot's own short-window realized vol

_OPT_TYPE = {"bull_put_spread": "PE", "bear_call_spread": "CE"}
_SIDE_FOR_STRUCTURE = {"bull_put_spread": "put", "bear_call_spread": "call"}

FUT_DB_PATH = Path("/home/trading_ceo/projects/varaha/data/capture_nifty-fut.sqlite")

BASE = Path(__file__).resolve().parent
STATE_PATH = BASE / "data" / "atom_plus_plus" / "atom_plus_plus_nifty_state.json"
LEDGER_PATH = BASE / "logs" / "atom_plus_plus" / "atom_plus_plus_nifty.jsonl"


def _load_state() -> dict | None:
    if STATE_PATH.exists():
        raw = STATE_PATH.read_text()
        return json.loads(raw) if raw.strip() else None
    return None


def _save_state(cycle: dict | None):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(cycle, indent=2, default=str))


def _log(event: dict):
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    caller = inspect.stack()[1].function
    event = {**event, "ts": datetime.now().isoformat(), "module": caller, "order_mode": "PAPER"}
    with open(LEDGER_PATH, "a") as f:
        f.write(json.dumps(event, default=str) + "\n")


def _load_fut_minute_bars(today: date) -> pd.DataFrame:
    """Real intraday 1-min NIFTY-FUT bars for today, WITH real volume --
    read-only, same capture DB the backtest scripts validated against."""
    con = sqlite3.connect(f"file:{FUT_DB_PATH}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT timestamp, open, high, low, close, volume FROM market_data "
            "WHERE instrument='NIFTY-FUT' AND date(timestamp)=? ORDER BY timestamp",
            (today.isoformat(),),
        ).fetchall()
    finally:
        con.close()
    if not rows:
        return pd.DataFrame(columns=["open", "high", "low", "close", "volume"])
    df = pd.DataFrame(rows, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"])
    df = df.set_index("timestamp").sort_index()
    df["bar_volume"] = df["volume"].diff().fillna(df["volume"]).clip(lower=0)
    return df


def _resample(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    if df.empty:
        return df
    o = df["open"].resample(rule).first()
    h = df["high"].resample(rule).max()
    l = df["low"].resample(rule).min()
    c = df["close"].resample(rule).last()
    v = df["bar_volume"].resample(rule).sum()
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c, "volume": v}).dropna(subset=["close"])


def _session_vwap(df: pd.DataFrame) -> pd.Series:
    tp = (df["high"] + df["low"] + df["close"]) / 3
    pv = (tp * df["volume"]).cumsum()
    vol = df["volume"].cumsum().replace(0, np.nan)
    return (pv / vol).ffill()


def _swing_pivots(df: pd.DataFrame, lookback: int = LOOKBACK) -> tuple[pd.Series, pd.Series]:
    is_high = df["high"] == df["high"].rolling(2 * lookback + 1, center=True).max()
    is_low = df["low"] == df["low"].rolling(2 * lookback + 1, center=True).min()
    sh = df["high"].where(is_high).shift(lookback).ffill()
    sl = df["low"].where(is_low).shift(lookback).ffill()
    return sh, sl


def _short_rv(closes_5m: pd.Series, window: int = RV_WINDOW) -> float:
    logret = np.log(closes_5m / closes_5m.shift(1)).dropna()
    if len(logret) < window:
        return float("nan")
    return float(logret.tail(window).std() * np.sqrt(252 * 75))  # ~75 5-min bars/session


def evaluate_signal(now: datetime | None = None) -> dict:
    """Pure read of real market data + swing/VWAP/EMA logic -- no state
    mutation, no orders. Returns the same 'ELIGIBLE'/'SKIP' shape as the
    other tiers' evaluate_entry_gates(), for consistency and so this can be
    called safely to just check status without side effects."""
    now = now or datetime.now()
    today = now.date()
    raw = _load_fut_minute_bars(today)
    if raw.empty:
        return {"action": "SKIP", "reason": "no_data_today"}

    df5 = _resample(raw, "5min")
    if len(df5) < EMA_LEN + 3:
        return {"action": "SKIP", "reason": "insufficient_bars"}

    df5["ema"] = df5["close"].ewm(span=EMA_LEN, adjust=False).mean()
    df5["vwap"] = _session_vwap(df5)
    df5["gap"] = (df5["ema"] - df5["vwap"]).abs()
    sh, sl = _swing_pivots(df5)
    df5["swing_high"], df5["swing_low"] = sh, sl

    last = df5.iloc[-1]
    prev3 = df5["gap"].iloc[-4] if len(df5) >= 4 else None
    gap_expanding = prev3 is not None and last["gap"] > prev3

    hm = now.strftime("%H:%M")
    if hm >= ENTRY_CUTOFF:
        return {"action": "SKIP", "reason": "past_entry_cutoff", "spot": last["close"]}

    above_both = last["close"] > last["ema"] and last["close"] > last["vwap"]
    below_both = last["close"] < last["ema"] and last["close"] < last["vwap"]
    long_break = pd.notna(last["swing_high"]) and last["close"] > last["swing_high"]
    short_break = pd.notna(last["swing_low"]) and last["close"] < last["swing_low"]

    rv = _short_rv(df5["close"])
    if np.isnan(rv):
        return {"action": "SKIP", "reason": "insufficient_rv_history", "spot": last["close"]}

    if above_both and gap_expanding and long_break:
        return {"action": "ELIGIBLE", "structure": "bull_put_spread", "spot": float(last["close"]), "rv": rv}
    if below_both and gap_expanding and short_break:
        return {"action": "ELIGIBLE", "structure": "bear_call_spread", "spot": float(last["close"]), "rv": rv}
    return {"action": "SKIP", "reason": "no_signal", "spot": float(last["close"])}


def _try_enter(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    today = now.date()

    if _load_state() is not None:
        return {"action": "SKIP_NO_EVENT", "reason": "already_in_position"}

    result = evaluate_signal(now)
    if result["action"] != "ELIGIBLE":
        return result

    structure = result["structure"]
    S0 = result["spot"]
    rv = result["rv"]
    expiry = resolve_weekly_expiry(INSTRUMENT, now)  # 0DTE allowed -- always exits same day anyway
    T0 = max((expiry - today).days / 365, 1 / (365 * 24))  # small positive floor for 0DTE same-day

    smap = gate2_strikes({}, S0, wing_strikes=WING_STRIKES, step=STEP, sigma=rv, T=T0)
    opt_type = _OPT_TYPE[structure]
    short_k, hedge_k = (smap.put_short, smap.put_hedge) if opt_type == "PE" else (smap.call_short, smap.call_hedge)

    legs_raw = _resolve_two_legs_weekly(INSTRUMENT, expiry, S0, short_k, hedge_k, opt_type)
    if legs_raw.get("short") is None or legs_raw.get("hedge") is None:
        event = {"action": "SKIP_NO_EVENT", "reason": "leg_resolution_incomplete"}
        _log(event)
        return event

    legs = {k: {kk: v[kk] for kk in ("exchange", "token", "tsym", "strike", "opt_type")} for k, v in legs_raw.items()}
    side = {"instrument": INSTRUMENT, "short_k": short_k, "hedge_k": hedge_k, "opt_type": opt_type,
            "legs": legs, "sigma": rv}
    value, pricing_source, leg_prices = _price_spread(side, S0, T0)
    entry_short_ltp = leg_prices["short"] if leg_prices else (
        black_scholes_put if opt_type == "PE" else black_scholes_call
    )(S0, short_k, T0, RISK_FREE_RATE, rv)
    side.update({
        "entry_credit": value,
        "entry_short_ltp": entry_short_ltp,
        "pricing_source": pricing_source,
        "entry_leg_prices": leg_prices,
    })

    cycle = {
        "instrument": INSTRUMENT,
        "entry_date": today.isoformat(),
        "entry_ts": now.isoformat(),
        "expiry": expiry.isoformat(),
        "structure": structure,
        "spot_entry": S0,
        "sl_spot": S0 * (1 - FIXED_SL_PCT) if structure == "bull_put_spread" else S0 * (1 + FIXED_SL_PCT),
        "lot_size": get_lot_size(INSTRUMENT),
        _SIDE_FOR_STRUCTURE[structure]: side,
    }
    event = {
        "action": ENTER, 
        "structure": structure, 
        "spot_entry": S0, 
        "rv": rv, 
        "cycle": cycle, 
        "dry_run": True,
        "telemetry": {
            "signal": result
        }
    }
    _save_state(cycle)
    _log(event)
    return event


def _mark_and_check_exit(cycle: dict, now: datetime) -> dict | None:
    today = now.date()
    raw = _load_fut_minute_bars(today)
    if raw.empty:
        return None
    df5 = _resample(raw, "5min")
    df15 = _resample(raw, "15min")
    if df5.empty:
        return None
    spot = float(df5["close"].iloc[-1])
    structure = cycle["structure"]

    hm = now.strftime("%H:%M")
    reason = None
    if hm >= EOD_HARD_TIME:
        reason = "EOD_HARD"
    elif structure == "bull_put_spread" and spot <= cycle["sl_spot"]:
        reason = "SL"
    elif structure == "bear_call_spread" and spot >= cycle["sl_spot"]:
        reason = "SL"
    else:
        sh15, sl15 = _swing_pivots(df15)
        if not df15.empty:
            df15 = df15.copy()
            df15["swing_high"], df15["swing_low"] = sh15, sl15
            last15 = df15.iloc[-1]
            if structure == "bull_put_spread" and pd.notna(last15["swing_low"]) and last15["close"] < last15["swing_low"]:
                reason = "SWING_15M"
            elif structure == "bear_call_spread" and pd.notna(last15["swing_high"]) and last15["close"] > last15["swing_high"]:
                reason = "SWING_15M"

    if reason is None:
        return None

    side_name = _SIDE_FOR_STRUCTURE[structure]
    side = cycle[side_name]
    expiry = date.fromisoformat(cycle["expiry"])
    T = max((expiry - today).days / 365, 0)
    value, pricing_source, _leg_prices = _price_spread(side, spot, T)
    realized_pnl = (side["entry_credit"] - value) * cycle["lot_size"]

    event = {
        "action": EXIT, "reason": reason, "structure": structure,
        "spot_exit": spot, "realized_pnl": realized_pnl, "pricing_source": pricing_source,
    }
    _save_state(None)
    _log(event)
    return event


def run_once(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    if not (time(9, 15) <= now.time() <= time(15, 30)):
        return {"action": "SKIP_NO_EVENT", "reason": "outside_market_hours"}

    cycle = _load_state()
    if cycle is not None:
        exit_event = _mark_and_check_exit(cycle, now)
        return exit_event or {"action": "HOLD_NO_EVENT", "structure": cycle["structure"]}
    return _try_enter(now)


if __name__ == "__main__":
    result = run_once()
    print(json.dumps(result, indent=2, default=str))
