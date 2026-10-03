"""HYDROGEN-ORBITER — ORBITER v3.0 IC targeting NEXT-WEEK expiry.

Usage:
    python3 hydrogen_ic_pilot_orbiter.py NIFTY
    python3 hydrogen_ic_pilot_orbiter.py SENSEX

One instrument per process — run as separate cron jobs. Each instrument has its
own state file and ledger. Targets the second-nearest weekly expiry (next week),
not the current/nearest. Also lives on NIFTY expiry for SENSEX vice versa.

Same ORBITER port as ATOM+/PROTON+/NEUTRON+: Multi-Gated Entry, ATR TSL,
Dynamic Take-Profit, Dynamic Legging. Enters any day vol-filter passes.
Static PT (60%) / SL (1.0x) backstop always active.

Real-order path (2026-07-27, Board-gated, DRY by default): LIVE_ENABLED gates
actual real order placement (Flattrade or Shoonya, selectable), same on/off
pattern as proton_live.py's PROTON_LIVE_TRADING. Deliberately NOT parallel to
PROTON's dual-index alternation — NIFTY and SENSEX are fully independent
processes here (own cron, own state, own ledger), matching this file's
existing paper design; neither instrument's entry depends on the other's
expiry. If routed through Flattrade: proton_live.py's own docstring flags
Flattrade order placement as never tested in this codebase (that's WHY
PROTON switched to Shoonya) — treat LIVE_ENABLED=True on Flattrade here as
materially higher-risk than PROTON's proven Shoonya path until it has a
verified live fill.
"""

import sys
import os

projects_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../projects"))
if projects_dir not in sys.path:
    sys.path.insert(0, projects_dir)

import inspect
import json
import os
import sys
import numpy as np
from datetime import date, datetime, time, timedelta
from pathlib import Path

from config.lot_size import get_lot_size
from config.token_resolver import resolve_weekly_expiry, TokenResolver
from backtester import black_scholes_call, black_scholes_put
from neutron.archive.monthly_ic_pilot import (
    combined_daily_closes,
    ewma_rv,
    ewma_median_rv,
    current_india_vix,
    fo_market_is_open,
    _leg_ltp,
    check_account_margin,
    get_broker_session,
    place_leg,
    place_resting_sl,
    cancel_order,
    cancel_resting_sl,
    broker_confirms_flat,
    broker_position_qty,
    resting_sl_fired_unreconciled,
    register_reactive_hedge_close,
    confirm_shoonya_fill,
    fill_rejected,
    nucleus_ceiling,
    shoonya_order_status,
    broker_order_status,
    FILL_FAILURE_STATUSES,
    BUY,
    SELL,
    MAX_LOTS,
    SL_MULT,
    PT_FRAC,
    RISK_FREE_RATE,
)
from orbiter_monthly import (
    ORBITER_CFG,
    _read_enriched_row,
    _f,
    gate1_regime,
    gate1_tiger_override,
    gate3_entry_abort,
    gate2_strikes,
    phase_machine_direction,
    consolidation_trigger,
    asymmetric_breakage_trigger,
    orbiter_initial_tsl,
    orbiter_catastrophe_stop,
    orbiter_tp_check,
)

WING_STRIKES = 3  # was 2 (100pt NIFTY); widened 2026-08-11 — balance vs NEUTRON+'s 4 (200pt)
LIVE_ENABLED = os.environ.get("HYDROGEN_LIVE_TRADING") == "YES_REAL_MONEY"
BROKER = os.environ.get("HYDROGEN_BROKER", "FLATTRADE").upper()
NUCLEUS_TIER = "T3_HYDROGEN"

INSTRUMENT_PARAMS = {
    # Lot sizes now sourced live from scrip_master (config/lot_size.py),
    # not hardcoded — see that module's docstring for why (2026-07-30).
    "NIFTY": {"step": 50, "lot": get_lot_size("NIFTY")},
    "SENSEX": {"step": 100, "lot": get_lot_size("SENSEX")},
}

from elements.action_types import ENTER, EXIT, SKIP_TICK, HALT_STRANDED_LEGS  # noqa: E402
from elements import _OPT_TYPE, _OTHER_STRUCTURE, _SIDE_FOR_STRUCTURE  # noqa: E402

# Roll-in: added 2026-08-21, previously NEUTRON+-only (never wired into
# HYDROGEN+ at all) -- same thresholds/mechanic, now via elements.py's
# OptionsTrader.evaluate_leg_roll/roll_leg. See monthly_ic_pilot_orbiter.py's
# own SHORT_LEG_ROLL_DECAY_PCT comment for the full reasoning (independent
# per-leg decay, wing width allowed to float, Board decision 2026-08-01).
SHORT_LEG_ROLL_DECAY_PCT = 0.60
HEDGE_LEG_ROLL_DECAY_PCT = 0.50


def resolve_next_week_expiry(instrument: str, now: datetime | None = None) -> date:
    if now is None:
        now = datetime.now()
    nearest = resolve_weekly_expiry(instrument, now)
    next_day = nearest + timedelta(days=1)
    return resolve_weekly_expiry(instrument, datetime.combine(next_day, time(0, 0)))


def combined_daily_closes_sensex() -> "pd.Series":  # noqa: F821
    import pandas as pd
    import sqlite3
    from config.sqlite_schema import get_sqlite_capture_path

    path = get_sqlite_capture_path("SENSEX")
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT timestamp, close FROM market_data "
            "WHERE instrument='SENSEX' AND close > 0 ORDER BY timestamp"
        ).fetchall()
    finally:
        con.close()
    if not rows:
        return pd.Series(dtype=float)
    df = pd.DataFrame(rows, columns=["timestamp", "close"])
    df["day"] = pd.to_datetime(df["timestamp"]).dt.date
    return df.groupby("day")["close"].last()


def _resolve_two_legs_weekly(
    instrument: str, expiry: date, spot: float, short_k: int, hedge_k: int, opt_type: str
) -> dict:
    params = INSTRUMENT_PARAMS[instrument]
    step = params["step"]
    atm = round(spot / step) * step
    atm_range = int(np.ceil(max(abs(atm - short_k), abs(atm - hedge_k)) / step)) + 1
    tr = TokenResolver(
        nifty_spot=spot if instrument == "NIFTY" else None,
        sensex_spot=spot if instrument == "SENSEX" else None,
    )
    rows = tr.resolve_for_expiry(instrument, "weekly", expiry, atm_range=atm_range)
    by_key = {(row["strike"], row["opt_type"]): row for row in rows}
    return {"short": by_key.get((short_k, opt_type)), "hedge": by_key.get((hedge_k, opt_type))}


def _resolve_one_leg_weekly(
    instrument: str, expiry: date, spot: float, strike: int, opt_type: str
) -> dict | None:
    """Single-leg counterpart of _resolve_two_legs_weekly, added 2026-08-21
    for roll-in (mirrors monthly_ic_pilot_orbiter.py's _resolve_one_leg_monthly
    — same shape, this file's own weekly NIFTY/SENSEX resolvers)."""
    params = INSTRUMENT_PARAMS[instrument]
    step = params["step"]
    atm = round(spot / step) * step
    atm_range = int(np.ceil(abs(atm - strike) / step)) + 1
    tr = TokenResolver(
        nifty_spot=spot if instrument == "NIFTY" else None,
        sensex_spot=spot if instrument == "SENSEX" else None,
    )
    rows = tr.resolve_for_expiry(instrument, "weekly", expiry, atm_range=atm_range)
    for row in rows:
        if row["strike"] == strike and row["opt_type"] == opt_type:
            return {kk: row[kk] for kk in ("exchange", "token", "tsym", "strike", "opt_type")}
    return None


def _strike_has_liquidity(api, exchange: str, token: str, max_spread_pct: float = 0.15) -> bool:
    """Real bid/ask liquidity check, added 2026-08-21 alongside roll-in
    (mirrors monthly_ic_pilot_orbiter.py's own check, added there 2026-08-05
    after a real NEUTRON+ NIFTY strike sat as a resting order with zero
    fills — sub-1% spread neighbors, this one at 56%). Fail closed on any
    unreadable quote or a missing/zero bid or ask."""
    try:
        q = api.get_quotes(exchange, token)
    except Exception:
        return False
    if not q or q.get("stat") != "Ok":
        return False
    bid = float(q.get("bp1") or 0)
    ask = float(q.get("sp1") or 0)
    if bid <= 0 or ask <= 0:
        return False
    return (ask - bid) / ask <= max_spread_pct


def _spread_value_bs(
    S: float, short_k: float, hedge_k: float, opt_type: str, T: float, sigma: float
) -> float:
    if T <= 0:
        if opt_type == "PE":
            return max(short_k - S, 0) - max(hedge_k - S, 0)
        return max(S - short_k, 0) - max(S - hedge_k, 0)
    bs = black_scholes_put if opt_type == "PE" else black_scholes_call
    return bs(S, short_k, T, RISK_FREE_RATE, sigma) - bs(S, hedge_k, T, RISK_FREE_RATE, sigma)


def _price_spread(side: dict, S: float, T: float, broker: str = "SHOONYA") -> tuple[float, str, dict | None]:
    legs = side.get("legs") or {}
    if legs.get("short") and legs.get("hedge"):
        api = get_broker_session(broker)
        if api is not None:
            short_ltp = _leg_ltp(api, legs["short"]["exchange"], legs["short"]["token"])
            hedge_ltp = _leg_ltp(api, legs["hedge"]["exchange"], legs["hedge"]["token"])
            if not (np.isnan(short_ltp) or np.isnan(hedge_ltp)):
                return short_ltp - hedge_ltp, "real", {"short": short_ltp, "hedge": hedge_ltp}
    value = _spread_value_bs(S, side["short_k"], side["hedge_k"], side["opt_type"], T, side["sigma"])
    return value, "bs_fallback", None


def _open_side(
    instrument: str, structure: str, row: dict, S0: float, expiry: date, sigma: float, today: date
) -> dict:
    params = INSTRUMENT_PARAMS[instrument]
    T0 = max((expiry - today).days / 365, 1 / 365)
    smap = gate2_strikes(row, S0, wing_strikes=WING_STRIKES, step=params["step"], sigma=sigma, T=T0)
    opt_type = _OPT_TYPE[structure]
    short_k, hedge_k = (
        (smap.put_short, smap.put_hedge) if opt_type == "PE" else (smap.call_short, smap.call_hedge)
    )
    legs_raw = _resolve_two_legs_weekly(instrument, expiry, S0, short_k, hedge_k, opt_type)
    legs = {
        k: {kk: v[kk] for kk in ("exchange", "token", "tsym", "strike", "opt_type")}
        for k, v in legs_raw.items()
        if v is not None
    }
    side = {
        "instrument": instrument,
        "short_k": short_k,
        "hedge_k": hedge_k,
        "opt_type": opt_type,
        "legs": legs,
        "sigma": sigma,
    }
    value, pricing_source, leg_prices = _price_spread(side, S0, T0, BROKER)
    # atr_daily/atr are the UNDERLYING index's daily point-ATR, not the
    # option premium's own ATR — orbiter_initial_tsl adds it straight onto
    # the rupee premium, dimensionally meaningless (no per-leg premium ATR
    # or live delta tracked anywhere to convert correctly). Same fix as
    # monthly_ic_pilot_orbiter.py's _open_side, 2026-08-02 — forced None so
    # orbiter_initial_tsl falls back to its pct-of-premium path instead of a
    # guessed conversion factor on live-money SL math.
    atr = None
    entry_short_ltp = (
        leg_prices["short"]
        if leg_prices
        else (black_scholes_put if opt_type == "PE" else black_scholes_call)(
            S0, short_k, T0, RISK_FREE_RATE, sigma
        )
    )
    side.update(
        {
            "entry_credit": value,
            "entry_short_ltp": entry_short_ltp,
            "dynamic_sl": orbiter_initial_tsl(entry_short_ltp, atr),
            "pricing_source": pricing_source,
            "entry_leg_prices": leg_prices,
        }
    )
    return side


def _monthly_bb(
    closes, today: date, period: int = 20
) -> tuple[float | None, float | None, float | None]:
    """Same fix as monthly_ic_pilot_orbiter.py's _monthly_bb, ported here
    2026-08-03 — HYDROGEN+ never had this wired in at all (not just missing
    the wrong-TF fix, missing the override mechanism entirely), so its
    gate2_strikes/phase_machine_direction/orbiter_tp_check have been running
    on the ~20-min/~3hr intraday buffer's bb/vwap this whole time. Real
    20-day BB off daily closes doubles as the VWAP substitute (mid) — see
    monthly_ic_pilot_orbiter.py's docstring for the no-daily-volume-data
    reasoning."""
    hist = closes[closes.index <= today]
    if len(hist) < period:
        return None, None, None
    window = hist.iloc[-period:]
    mid, std = float(window.mean()), float(window.std())
    return mid + 2 * std, mid - 2 * std, mid


def _with_monthly_bb(row: dict, closes, today: date) -> dict:
    bb_upper, bb_lower, vwap_real = _monthly_bb(closes, today)
    if bb_upper is None:
        return row
    # bb_width_real, added 2026-08-05 — same fix as
    # monthly_ic_pilot_orbiter.py's _with_monthly_bb, see its docstring:
    # orbiter_tp_check's P1 stretch check was pairing the real vwap_real
    # with the still-raw intraday bb_width, producing a nonsensically tight
    # exit band that fires within one tick of almost any entry.
    bb_width_real = (bb_upper - bb_lower) / vwap_real if vwap_real else None
    return {
        **row,
        "bb_upper_real": bb_upper,
        "bb_lower_real": bb_lower,
        "vwap_real": vwap_real,
        "bb_width_real": bb_width_real,
    }


def _hedge_cash_shortfall(
    hedge_price: float | None, qty: int, cash_avail: float | None
) -> dict | None:
    """Ported from monthly_ic_pilot_orbiter.py 2026-08-03 — same real Shoonya
    cash-vs-collateral rule (option BUY needs cash, not collateral), never
    gated here before. None if covered, else a dict with hedge_cost/
    cash_avail for the caller to log."""
    if hedge_price is None:
        return None
    hedge_cost = hedge_price * qty
    if cash_avail is None or hedge_cost > cash_avail:
        return {"hedge_cost": hedge_cost, "cash_avail": cash_avail}
    return None


# Entry/exit/SL-replace logic moved to elements.py's HydrogenTrader class
# (shared OOP hierarchy across NEUTRON+/HYDROGEN+/PROTON+, 2026-08-07) — these
# were byte-identical copies of monthly_ic_pilot_orbiter.py's versions,
# meaning a bug fix there (the 2026-08-06/07 stranded-leg and SL-replace-race
# fixes) had no way to reach this file without a second manual pass. Thin
# wrappers here so every existing call site in this file stays unchanged.
# Trader instance built fresh per call (cheap, no cross-tick state) — matches
# the one-shot-cron-tick model this file already runs on. Goes through
# TraderFactory (not a direct HydrogenTrader import) so this file only ever
# names its own parameters (weekly, wing-count) — which concrete class that
# maps to is the factory's registry's problem, not this file's.
from elements.traders.trader_factory import TraderFactory
from elements.factories import create_state_manager
import hydrogen.trader  # ensure HydrogenTrader registers itself


def _get_trader(api, hooks=None, instrument=None):
    trader = TraderFactory.create(
        api,
        product_type="NRML",
        cadence="WEEKLY",
        strike_method="WING_COUNT",
        broker=BROKER,
        mode="LIVE",
        hooks=hooks,
    )
    trader.live_enabled = LIVE_ENABLED
    trader.instrument_params = INSTRUMENT_PARAMS
    if instrument is not None:
        trader.state_manager = create_state_manager(
            tier="hydrogen",
            instrument=instrument,
            mode="LIVE" if LIVE_ENABLED else "PAPER",
            base_dir="/home/trading_ceo/projects/antariksh",
        )
    return trader


def _verify_real_entry(api, legs: dict, qty: int, margin_before: float | None) -> dict:
    return _get_trader(api).verify_real_entry(legs, qty, margin_before)


def _enter_credit_spread_live(api, side: dict, qty: int, remarks_prefix: str) -> dict:
    return _get_trader(api).enter_credit_spread(side, qty, remarks_prefix)


def _exit_credit_spread_live(
    api, side: dict, qty: int, exit_prices: dict | None, remarks_prefix: str
) -> dict:
    return _get_trader(api).exit_credit_spread(side, qty, exit_prices, remarks_prefix)


def _replace_resting_sl_live(
    api, side: dict, qty: int, new_trigger: float, remarks_prefix: str
) -> dict:
    return _get_trader(api).replace_resting_sl(side, qty, new_trigger, remarks_prefix)


HYDROGEN_VOL_GATE_RATIO = 0.9  # 2026-08-17, mirrors NEUTRON_VOL_GATE_RATIO in
# monthly_ic_pilot_orbiter.py (Board call, same day) — same strict
# entry_rv>median_rv gate, same low-vol drought, same rationale. RV itself
# switched to ewma_rv/ewma_median_rv 2026-08-26, matching NEUTRON+'s
# 2026-08-14 migration (see monthly_ic_pilot.py EWMA_LAMBDA comment) — was
# still on the flat 20d/126d window here, an unintentional divergence.

NIFTY_VRP_RATIO = 1.1  # 2026-08-26: mirrors monthly_ic_pilot_orbiter.py's
# NIFTY_VRP_RATIO — same VRP bypass (india_vix > entry_rv*1.1), same
# backtest/caveats (see its comment), deployed to both tiers together since
# both are single-lot only.


def evaluate_entry_gates(instrument: str, closes, today: date, now: datetime) -> dict:
    return _get_trader(
        get_broker_session(BROKER) if LIVE_ENABLED else None,
        instrument=instrument,
    ).evaluate_entry_gates(instrument, closes, today, now)


def _try_enter(instrument: str, closes, today: date, now: datetime) -> dict:
    return _get_trader(
        get_broker_session(BROKER) if LIVE_ENABLED else None,
        instrument=instrument,
    ).execute_entry(instrument, closes, today, now)


def _mark_open(instrument: str, cycle: dict, closes, today: date, now: datetime) -> dict:
    return _get_trader(
        get_broker_session(BROKER) if LIVE_ENABLED else None,
        instrument=instrument,
    ).mark_open(instrument, cycle, closes, today, now)


def _extra_structure_state_path() -> Path:
    return (
        Path(__file__).resolve().parent
        / "data"
        / "hydrogen"
        / "nucleus_rotation_hydrogen_extra_state.json"
    )


def _extra_structure_ledger_path() -> Path:
    return (
        Path(__file__).resolve().parent
        / "logs"
        / "hydrogen"
        / "nucleus_rotation_hydrogen_extra.jsonl"
    )


def _check_extra_rotation_structure(closes, today: date, now: datetime):
    """NUCLEUS ROTATION's extra IC structure (nucleus_rotation.py, built
    2026-08-15) — sized off NEUTRON+'s idle ceiling, entered independently
    of HYDROGEN's own real position. Monitored here at HYDROGEN's own 15-min
    cadence, not nucleus_rotation.py's hourly rotation-decision cadence — an
    open real position can't sit unwatched for up to an hour. Own state/
    ledger (never touches HYDROGEN's own cycle/STATE/SAVE/LOG above). No-op
    if no extra structure is currently open."""
    path = _extra_structure_state_path()
    if not path.exists():
        return
    raw = path.read_text()
    if not raw.strip():
        return
    cycle = json.loads(raw)
    if cycle is None:
        return

    ledger_path = _extra_structure_ledger_path()

    def _extra_log(event: dict):
        ledger_path.parent.mkdir(parents=True, exist_ok=True)
        event = {"ts": datetime.now().isoformat(), **event}
        with open(ledger_path, "a") as f:
            f.write(json.dumps(event, default=str) + "\n")

    global LOG
    _real_log = LOG
    LOG = _extra_log
    try:
        result = _mark_open("NIFTY", cycle, closes, today, now)
    finally:
        LOG = _real_log

    if result["action"] == EXIT:
        path.write_text(json.dumps(None))
    elif result["action"] not in (SKIP_TICK, HALT_STRANDED_LEGS):
        path.write_text(json.dumps(cycle, indent=2, default=str))


def run_daily(instrument: str, now: datetime = None) -> dict:
    now = now or datetime.now()
    today = now.date()

    if instrument == "NIFTY":
        closes = combined_daily_closes()
        _check_extra_rotation_structure(closes, today, now)
    else:
        closes = combined_daily_closes_sensex()

    cycle = STATE()
    if isinstance(cycle, dict) and cycle.get("stranded_legs"):
        result = {
            "instrument": instrument,
            "action": HALT_STRANDED_LEGS,
            "stranded_legs": cycle["stranded_legs"],
        }
        LOG(result)
        return result

    if cycle is not None:
        result = _mark_open(instrument, cycle, closes, today, now)
        if result["action"] == EXIT:
            SAVE(None)
            LOG(result)
        elif result["action"] in (SKIP_TICK, HALT_STRANDED_LEGS):
            if result["action"] == HALT_STRANDED_LEGS:
                SAVE({"stranded_legs": result["stranded_legs"]})
            LOG(result)
        else:
            SAVE(cycle)
            LOG(result)
    else:
        result = _try_enter(instrument, closes, today, now)
        if result.get("action") == ENTER:
            SAVE(result["cycle"])
        elif result.get("action") == HALT_STRANDED_LEGS:
            SAVE({"stranded_legs": result["stranded_legs"]})
        LOG(result)
    return result


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in INSTRUMENT_PARAMS:
        print("Usage: python3 hydrogen_ic_pilot_orbiter.py NIFTY|SENSEX", file=sys.stderr)
        sys.exit(1)

    INSTRUMENT = sys.argv[1].upper()
    BASE = Path(__file__).resolve().parent
    # Existing plain-name files already carry real paper-trading history —
    # LIVE gets its own distinctly-named path instead (see monthly_ic_pilot_
    # orbiter.py's matching comment for why this inverts proton_live.py's
    # convention).
    _fname = f"hydrogen_ic_pilot_orbiter_{INSTRUMENT.lower()}"
    STATE_FILE = (
        BASE
        / "data"
        / "hydrogen"
        / (f"{_fname}_live_state.json" if LIVE_ENABLED else f"{_fname}_state.json")
    )
    LEDGER_FILE = (
        BASE / "logs" / "hydrogen" / (f"{_fname}_live.jsonl" if LIVE_ENABLED else f"{_fname}.jsonl")
    )
    ORDER_MODE = "REAL" if LIVE_ENABLED else "PAPER"

    def STATE() -> dict | None:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text())
        return None

    def SAVE(cycle: dict | None):
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(cycle, indent=2, default=str))

    def LOG(event: dict):
        """Auto-tags `module` (caller, via stack introspection — same
        pattern as proton_live.py's _log_ledger) and `order_mode`
        (ORDER_MODE constant above, not buried inline — see its comment)."""
        LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
        caller = inspect.stack()[1].function
        event = {
            **event,
            "ts": datetime.now().isoformat(),
            "module": caller,
            "order_mode": ORDER_MODE,
        }
        with open(LEDGER_FILE, "a") as f:
            f.write(json.dumps(event, default=str) + "\n")

    result = run_daily(INSTRUMENT)
    print(json.dumps(result, indent=2, default=str))
