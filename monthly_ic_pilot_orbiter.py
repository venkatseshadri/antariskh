"""NEUTRON-ORBITER — ORBITER v3.0 specs on NEUTRON's monthly iron condor.

Usage:
    python3 monthly_ic_pilot_orbiter.py NIFTY
    python3 monthly_ic_pilot_orbiter.py SENSEX

One instrument per process — run as separate cron jobs. Each instrument has its
own state file and ledger, zero overlap with the other or with vanilla NEUTRON.

Same design as ATOM+/PROTON+: Multi-Gated Entry, ATR Trailing Stop, Dynamic
Take-Profit, Dynamic Legging. Enters any trading day vol-filter passes. Static
PT (60% credit) / SL (1.0x credit) backstop always active.

Real-order path (2026-07-27, Board-gated, DRY by default): LIVE_ENABLED gates
actual order placement, same on/off pattern as proton_live.py's
PROTON_LIVE_TRADING. Deliberately NOT parallel to PROTON's dual-index
alternation — NIFTY and SENSEX are fully independent processes here (own
cron, own state, own ledger), matching this file's existing paper design;
neither instrument's entry depends on the other's expiry. Broker is Shoonya
(`NEUTRON_BROKER=SHOONYA` in run_monthly_ic_pilot_orbiter_*.sh, confirmed
against the real live crontab 2026-08-08) — this docstring originally said
Flattrade, from an earlier plan; the live switch to Shoonya happened without
this comment being updated. Don't trust this file's own prose over
NEUTRON_BROKER's actual env value.
"""

import inspect
import json
import os
import sys
import numpy as np
from datetime import date, datetime, time
from pathlib import Path

from config.lot_size import get_lot_size
from config.token_resolver import resolve_monthly_expiry, TokenResolver
from backtester import black_scholes_call, black_scholes_put
from monthly_ic_pilot import (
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
    resting_sl_fired_unreconciled,
    register_reactive_hedge_close,
    confirm_shoonya_fill,
    fill_rejected,
    nucleus_ceiling,
    shoonya_order_status,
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
    gate3_entry_abort,
    gate2_strikes,
    phase_machine_direction,
    consolidation_trigger,
    asymmetric_breakage_trigger,
    orbiter_initial_tsl,
    orbiter_catastrophe_stop,
    orbiter_tp_check,
)

# Gate1 (ADX+CPR regime filter, shared with PROTON+/HYDROGEN+ via
# orbiter_monthly.gate1_regime / atom.orbiter._gate1_regime_core) removed
# for NEUTRON+ entirely, 2026-07-29 (Board override). Both its inputs are
# intraday-scoped and don't map to a 30-day hold: CPR is a single day's
# H/L/C pivot snapshot ("breakout day likely"), and ADX(14) here is
# computed over 1-MINUTE bars (confirmed in enrichers/lib/buffer.py — a
# ~14-minute lookback), not the 5-min ADX atom.orbiter's docstring
# describes for ATOM's original intraday use case. Neither says anything
# meaningful about the coming month. NEUTRON+'s own vol-filter
# (ewma_rv vs its own 126d trailing median, checked earlier in _try_enter,
# see monthly_ic_pilot.py EWMA_LAMBDA note) is the genuinely monthly-scale
# regime signal; gate3 (PCR) remains as the entry-day sanity check.

WING_STRIKES = 4  # was 2 (100pt), widened to 4 (200pt) 2026-08-07 — simulated against real
# enriched NIFTY history (gate2_strikes + real ATR/PT/SL rules, sigma_multiplier held at
# 1.0/current short-strike placement, isolating wing width as the only variable): wider
# wing monotonically increased P&L on the same win/loss trades in every test run, no added
# stop-outs, since it only makes the hedge cheaper/further OTM without changing how often
# the short strike itself gets tested. Max loss per lot (wing - credit) roughly doubles
# accordingly — real capital/margin impact, not free money. gate2.sigma_multiplier
# (short-strike distance / delta) deliberately left unchanged at 1.0 — a separate lever,
# revisited later.
LIVE_ENABLED = os.environ.get("NEUTRON_LIVE_TRADING") == "YES_REAL_MONEY"
BROKER = os.environ.get("NEUTRON_BROKER", "FLATTRADE").upper()
NUCLEUS_TIER = "T4_NEUTRON"

# Roll-in: once a leg's OWN premium has decayed this much from its own entry
# price, close it and open its replacement one step closer to ATM (PE: strike
# +step; CE: strike -step). Independent per leg — short and hedge can roll at
# different times, wing width is allowed to float rather than being kept in
# sync (Board decision 2026-08-01). No cap on rolls per cycle.
SHORT_LEG_ROLL_DECAY_PCT = 0.60
HEDGE_LEG_ROLL_DECAY_PCT = 0.50

INSTRUMENT_PARAMS = {
    # Lot sizes now sourced live from scrip_master (config/lot_size.py),
    # not hardcoded — see that module's docstring for why (2026-07-30, the
    # 75/10-vs-65/20 staleness that hit this file 2026-07-29 recurred
    # independently in 3 sibling files before this fix).
    "NIFTY": {"step": 50, "lot": get_lot_size("NIFTY")},
    "SENSEX": {"step": 100, "lot": get_lot_size("SENSEX")},
}

from elements import _OPT_TYPE, _OTHER_STRUCTURE, _SIDE_FOR_STRUCTURE  # noqa: E402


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


def _resolve_two_legs_monthly(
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
    if instrument == "NIFTY":
        rows = tr.resolve_weekly_nifty_for_expiry(expiry, atm_range=atm_range)
    else:
        rows = tr.resolve_monthly_sensex_for_expiry(expiry, atm_range=atm_range)
    by_key = {(row["strike"], row["opt_type"]): row for row in rows}
    return {"short": by_key.get((short_k, opt_type)), "hedge": by_key.get((hedge_k, opt_type))}


def _resolve_one_leg_monthly(instrument: str, expiry: date, spot: float, strike: int, opt_type: str) -> dict | None:
    params = INSTRUMENT_PARAMS[instrument]
    step = params["step"]
    atm = round(spot / step) * step
    atm_range = int(np.ceil(abs(atm - strike) / step)) + 1
    tr = TokenResolver(
        nifty_spot=spot if instrument == "NIFTY" else None,
        sensex_spot=spot if instrument == "SENSEX" else None,
    )
    if instrument == "NIFTY":
        rows = tr.resolve_weekly_nifty_for_expiry(expiry, atm_range=atm_range)
    else:
        rows = tr.resolve_monthly_sensex_for_expiry(expiry, atm_range=atm_range)
    for row in rows:
        if row["strike"] == strike and row["opt_type"] == opt_type:
            return {kk: row[kk] for kk in ("exchange", "token", "tsym", "strike", "opt_type")}
    return None


def _leg_decay_pct(entry_price: float, current_price: float) -> float:
    if entry_price <= 0:
        return 0.0
    return (entry_price - current_price) / entry_price


def _register_reactive_hedge_close(instrument: str, side_name: str, side: dict, qty: int, sl_norenordno: str | None) -> None:
    """Thin NEUTRON-tagged wrapper over monthly_ic_pilot.register_reactive_hedge_close
    (shared with proton_live.py — same registration shape, different tier tag).
    See that function's docstring for the full rationale."""
    register_reactive_hedge_close("NEUTRON", instrument, side_name, side, qty, sl_norenordno)


def _hedge_cash_shortfall(hedge_price: float | None, qty: int, cash_avail: float | None) -> dict | None:
    """None if the hedge (option-BUY) leg's cost is covered by real cash
    alone, else a dict with hedge_cost/cash_avail for the caller to log.
    Buying an option requires cash, not collateral — real Shoonya rejection
    hit live 2026-07-29 (RED:RULE:{Allow CAC credit but disallow collateral
    and daylong cash for option buy}); see check_account_margin's docstring
    for why cash_avail must come from its cash-only return, not avail.
    2026-08-02."""
    if hedge_price is None:
        return None
    hedge_cost = hedge_price * qty
    if cash_avail is None or hedge_cost > cash_avail:
        return {"hedge_cost": hedge_cost, "cash_avail": cash_avail}
    return None


def _strike_has_liquidity(api, exchange: str, token: str, max_spread_pct: float = 0.15) -> bool:
    """Real bid/ask liquidity check, added 2026-08-05. Found live: a
    NEUTRON+ NIFTY monthly strike with real bp1=39.30/sp1=90.25 (spread
    56% of ask) sat as a resting order with zero fills for a full tick,
    while neighboring strikes had sub-1% spreads. False on any unreadable
    quote or a missing/zero bid or ask (fail closed — don't roll into a
    strike we can't confirm is tradeable)."""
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


def _side_value_bs(
    instrument: str, S: float, short_k: float, hedge_k: float, opt_type: str, T: float, sigma: float
) -> float:
    if T <= 0:
        if opt_type == "PE":
            return max(short_k - S, 0) - max(hedge_k - S, 0)
        return max(S - short_k, 0) - max(S - hedge_k, 0)
    bs = black_scholes_put if opt_type == "PE" else black_scholes_call
    return bs(S, short_k, T, RISK_FREE_RATE, sigma) - bs(S, hedge_k, T, RISK_FREE_RATE, sigma)


def _price_side(side: dict, S: float, T: float) -> tuple[float, str, dict | None]:
    legs = side.get("legs") or {}
    if legs.get("short") and legs.get("hedge"):
        api = get_broker_session(BROKER)
        if api is not None:
            short_ltp = _leg_ltp(api, legs["short"]["exchange"], legs["short"]["token"])
            hedge_ltp = _leg_ltp(api, legs["hedge"]["exchange"], legs["hedge"]["token"])
            if not (np.isnan(short_ltp) or np.isnan(hedge_ltp)):
                return short_ltp - hedge_ltp, "real", {"short": short_ltp, "hedge": hedge_ltp}
    value = _side_value_bs(
        side.get("instrument", "NIFTY"),
        S,
        side["short_k"],
        side["hedge_k"],
        side["opt_type"],
        T,
        side["sigma"],
    )
    return value, "bs_fallback", None


def _open_side(
    instrument: str, structure: str, row: dict, S0: float, expiry: date, sigma: float, today: date
) -> dict:
    params = INSTRUMENT_PARAMS[instrument]
    T0 = max((expiry - today).days / 365, 1 / 365)
    smap = gate2_strikes(
        row, S0, wing_strikes=WING_STRIKES, step=params["step"], sigma=sigma, T=T0,
        liquidity_snap_100=True,
    )
    opt_type = _OPT_TYPE[structure]
    short_k, hedge_k = (
        (smap.put_short, smap.put_hedge) if opt_type == "PE" else (smap.call_short, smap.call_hedge)
    )
    legs_raw = _resolve_two_legs_monthly(instrument, expiry, S0, short_k, hedge_k, opt_type)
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
    value, pricing_source, leg_prices = _price_side(side, S0, T0)
    # atr_daily/atr are the UNDERLYING index's point-ATR (e.g. ~233 for NIFTY
    # at ~24000 spot), not the option premium's own ATR — orbiter_initial_tsl
    # adds it straight onto the rupee premium, off by ~2.6x, dimensionally
    # meaningless (no per-leg premium ATR or live delta is tracked anywhere
    # in this pipeline to convert index points -> premium rupees correctly).
    # Same wrong-timeframe/wrong-unit class as Gate1 ADX/CPR and Phase2 ADX
    # above — forced None here so orbiter_initial_tsl/orbiter_tsl_ratchet
    # fall back to their own dimensionally-correct pct-of-premium path
    # instead of a guessed conversion factor on live-money SL math. Real fix
    # needs per-leg premium-candle history or live delta, neither built yet
    # — see neutron_plus_open_issues_20260729 memory. 2026-08-02.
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


# Entry/exit/SL-replace/verify logic moved to elements.py's NeutronTrader
# class (shared OOP hierarchy across NEUTRON+/HYDROGEN+/PROTON+, migrated
# 2026-08-07 after Hydrogen and Proton proved the hierarchy solid) — these
# were byte-identical copies of hydrogen_ic_pilot_orbiter.py's/proton_live.py's
# versions, meaning a bug fix here had no way to reach them without a second
# manual pass (exactly the gap that caused the 2026-08-06/07 incident this
# file's own fixes were written to close). Thin wrappers here so every
# existing call site in this file stays unchanged. _roll_leg_live migrated
# 2026-08-21 (evaluate_leg_roll/roll_leg on elements.py, NIFTY illiquid-strike
# and hedge-cash-shortfall checks ported over as injectable callbacks — see
# that method's docstring). Trader instance
# built fresh per call (cheap, no cross-tick state) — matches the
# one-shot-cron-tick model this file already runs on. Goes through
# TraderFactory (not a direct NeutronTrader import) so this file only ever
# names its own parameters (monthly, wing-count) — which concrete class that
# maps to is the factory's registry's problem, not this file's.
from elements import TraderFactory


def _get_trader(api, hooks=None):
    return TraderFactory.create(
        api, product_type="NRML", cadence="MONTHLY", strike_method="WING_COUNT", broker=BROKER,
        hooks=hooks,
    )


def _verify_real_entry(api, legs: dict, qty: int, margin_before: float | None) -> dict:
    return _get_trader(api).verify_real_entry(legs, qty, margin_before)


def _enter_side_live(api, side: dict, qty: int, remarks_prefix: str) -> dict:
    return _get_trader(api).enter_side(side, qty, remarks_prefix)


def _exit_side_live(api, side: dict, qty: int, exit_prices: dict | None, remarks_prefix: str) -> dict:
    return _get_trader(api).exit_side(side, qty, exit_prices, remarks_prefix)


def _replace_resting_sl_live(api, side: dict, qty: int, new_trigger: float, remarks_prefix: str) -> dict:
    return _get_trader(api).replace_resting_sl(side, qty, new_trigger, remarks_prefix)


def _monthly_bb(closes, today: date, period: int = 20) -> tuple[float | None, float | None, float | None]:
    """Real 20-*day* Bollinger Band + SMA anchor off daily closes (~1-month
    lookback, matching NEUTRON+'s ~27-day hold) — gate2_strikes' own bb_width,
    and phase_machine_direction/orbiter_tp_check's own vwap, both fall back to
    a ~20-*minute*/~3-hour rolling value from the enrichers/lib/buffer.py
    intraday IndicatorBuffer (bb_width~0.001 at real entry, 07-29), the same
    wrong-timeframe class of gap already documented and removed for Gate1's
    ADX/CPR above. BB found live 2026-07-31 checking why the call strike
    landed almost ATM; VWAP found 2026-08-02 (no daily-volume data exists in
    this pipeline, so the same 20d-close mid-band SMA doubles as the VWAP
    substitute — not volume-weighted, but timeframe-correct, which the old
    ~3hr rolling vwap wasn't). Feeds gate2_strikes / phase_machine_direction /
    orbiter_tp_check via row['bb_upper_real']/['bb_lower_real']/['vwap_real']
    (their first-priority branch), overriding the intraday value for
    NEUTRON+ only — orbiter_weekly.py/PROTON+/HYDROGEN+ untouched."""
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
    # bb_width_real, added 2026-08-05: orbiter_tp_check's P1 stretch check
    # (sigma_est = vwap * bb_width / 4) was silently still reading the raw
    # intraday row['bb_width'] (~0.002) even after vwap_real got fixed to
    # the real 20d SMA — this docstring claimed orbiter_tp_check used the
    # *_real overrides "first-priority" but it never actually did for this
    # specific field. Found live: an entry's own vwap_real sat ~400pts from
    # spot (normal — 20d SMA vs a trending week), but bb_width's tiny scale
    # produced a ~32pt stretch band, so VWAP_STRETCH fired within one tick
    # of every entry regardless of what the position was actually doing —
    # NEUTRON+ churning in and out every ~15min instead of holding for
    # weeks. bb_width_real is the same (upper-lower)/mid definition, scaled
    # to match vwap_real's real timeframe.
    bb_width_real = (bb_upper - bb_lower) / vwap_real if vwap_real else None
    return {
        **row,
        "bb_upper_real": bb_upper,
        "bb_lower_real": bb_lower,
        "vwap_real": vwap_real,
        "bb_width_real": bb_width_real,
    }


NEUTRON_VOL_GATE_RATIO = 0.9  # 2026-08-17, Board call: strict entry_rv>median_rv
# was blocking IC entry through an extended low-vol stretch (08-14/08-17); IC
# profits from low realized vol by construction, so a hard median floor was
# backwards for this structure. Loosened, not removed — still filters the
# worst low-vol days, just less strict.

NIFTY_VRP_RATIO = 1.1  # 2026-08-26: NIFTY-only bypass — if RV blocks entry but
# india_vix > entry_rv*1.1 (positive volatility risk premium: options pricing
# in more move than RV is realizing), let it through anyway. Backtested in
# tests/scratch/neutron_iv_rank_ab_backtest.py against the only window with
# India VIX history (2026-06-11 to 08-26) — thin sample (2 testable cycles,
# 1 pass), but the one bypassed cycle (2026-07-01, RV 11.5% vs IV 13.2%) was
# the best-performing trade in that whole window. Deployed live despite the
# thin sample because both tiers are single-lot only; revisit before scaling
# lot size, and once VIX history is long enough for a real backtest.


def evaluate_entry_gates(instrument: str, closes, today: date, now: datetime) -> dict:
    """All of _try_enter's gate/margin/flat checks, no order placement —
    extracted 2026-08-15 so nucleus_rotation.py can ask "would NEUTRON+
    enter right now" with zero risk of accidentally placing a real order.
    Same live gates NEUTRON+ itself uses, single source of truth — not a
    parallel/duplicated re-check that could drift. Returns a terminal
    SKIP/REFUSE_ENTRY event dict, or action="ELIGIBLE" bundling everything
    _try_enter needs to proceed to order placement. Does NOT call LOG() —
    callers are responsible for logging (so the rotation checker's reads
    don't pollute NEUTRON's own ledger every hour)."""
    entry_rv = ewma_rv(closes, today)
    median_rv = ewma_median_rv(closes, today)
    vol_pass = bool(not np.isnan(entry_rv) and not np.isnan(median_rv) and entry_rv > median_rv * NEUTRON_VOL_GATE_RATIO)

    vrp_bypass = False
    if instrument == "NIFTY" and not vol_pass and not np.isnan(entry_rv):
        iv = current_india_vix()
        if iv is not None and iv / 100 > entry_rv * NIFTY_VRP_RATIO:
            vrp_bypass = True

    if instrument == "SENSEX" and not vol_pass:
        # Paper-only: skip vol-filter for SENSEX (not enough history yet),
        # let ORBITER gates alone decide. Real-money would gate here.
        if np.isnan(entry_rv):
            entry_rv = 0.15
    elif not vol_pass and not vrp_bypass:
        reason = (
            "insufficient_history"
            if (np.isnan(entry_rv) or np.isnan(median_rv))
            else "low_vol_regime"
        )
        return {
            "instrument": instrument,
            "action": "SKIP",
            "reason": reason,
            "entry_rv": entry_rv,
            "median_rv": median_rv,
        }
    if not vrp_bypass and entry_rv <= median_rv * NEUTRON_VOL_GATE_RATIO:
        return {
            "instrument": instrument,
            "action": "SKIP",
            "reason": "low_vol_regime",
            "entry_rv": entry_rv,
            "median_rv": median_rv,
        }

    row = _read_enriched_row(instrument, today)
    if row is None:
        return {"instrument": instrument, "action": "SKIP", "reason": "no_enriched_data"}

    stale_event = None
    if row.get("_stale_fallback"):
        stale_event = {
            "instrument": instrument,
            "action": "STALE_ENRICHED_DATA",
            "note": "using yesterday's enriched row — today's not yet available",
        }

    def _ret(d):
        return {**d, "stale_event": stale_event}

    g3 = gate3_entry_abort(row)
    if not g3.passed:
        return _ret({"instrument": instrument, "action": "SKIP", "reason": g3.reason, "gate": g3.gate})

    row = _with_monthly_bb(row, closes, today)

    if LIVE_ENABLED and not fo_market_is_open(now):
        return _ret({"instrument": instrument, "action": "SKIP", "reason": "fo_market_not_open", "broker": BROKER})

    api = get_broker_session(BROKER) if LIVE_ENABLED else None
    cash_avail = None
    if LIVE_ENABLED:
        if api is None:
            return _ret({"instrument": instrument, "action": "SKIP", "reason": "no_broker_session", "broker": BROKER})
        margin_ok, avail_margin, cash_avail = check_account_margin(api, BROKER)
        if not margin_ok:
            return _ret({
                "instrument": instrument,
                "action": "SKIP",
                "reason": "margin_insufficient",
                "avail_margin": avail_margin,
                "broker": BROKER,
            })

    expiry = resolve_monthly_expiry(instrument, now)
    S0 = float(closes[closes.index <= today].iloc[-1])
    structure = phase_machine_direction(row, S0)
    side = _open_side(instrument, structure, row, S0, expiry, entry_rv, today)

    params = INSTRUMENT_PARAMS[instrument]

    if LIVE_ENABLED:
        legs = side["legs"]
        if not broker_confirms_flat(api, [legs["short"]["tsym"], legs["hedge"]["tsym"]]):
            return _ret({
                "instrument": instrument,
                "action": "REFUSE_ENTRY",
                "reason": "broker_position_check_failed_or_nonzero",
                "broker": BROKER,
            })
        if side.get("entry_leg_prices") is None:
            return _ret({
                "instrument": instrument,
                "action": "REFUSE_ENTRY",
                "reason": "no_real_quotes_for_live_order",
                "broker": BROKER,
            })
        # Buying the hedge leg (an option BUY) requires actual cash per
        # Shoonya's margin rule — real rejection hit live 2026-07-29:
        # RED:RULE:{Allow CAC credit but disallow collateral and daylong
        # cash for option buy}. check_account_margin()'s avail_margin above
        # (cash+collateral) can't catch this — cash_avail (fetched at the
        # margin_ok check above) is the officially documented cash-only
        # field, checked against the hedge leg's own cost specifically. See
        # check_account_margin's docstring. 2026-08-02.
        shortfall = _hedge_cash_shortfall(
            side["entry_leg_prices"].get("hedge"), params["lot"] * MAX_LOTS, cash_avail
        )
        if shortfall is not None:
            return _ret({
                "instrument": instrument,
                "action": "REFUSE_ENTRY",
                "reason": "cash_insufficient_for_option_buy",
                "broker": BROKER,
                **shortfall,
            })
        wing = abs(side["hedge_k"] - side["short_k"])
        required_margin = max(wing - side["entry_credit"], 0.0) * params["lot"] * MAX_LOTS
        ceiling, ceiling_reason = nucleus_ceiling(NUCLEUS_TIER)
        if ceiling is None or required_margin > ceiling:
            return _ret({
                "instrument": instrument,
                "action": "REFUSE_ENTRY",
                "reason": "nucleus_ceiling_check_failed",
                "required_margin": required_margin,
                "nucleus_ceiling": ceiling,
                "nucleus_fail_reason": ceiling_reason,
                "broker": BROKER,
            })

    return _ret({
        "instrument": instrument,
        "action": "ELIGIBLE",
        "entry_rv": entry_rv,
        "median_rv": median_rv,
        "vrp_bypass": vrp_bypass,
        "structure": structure,
        "gate3": g3.reason,
        "S0": S0,
        "expiry": expiry,
        "side": side,
        "api": api,
        "params": params,
    })


def _try_enter(instrument: str, closes, today: date, now: datetime) -> dict:
    result = evaluate_entry_gates(instrument, closes, today, now)
    stale_event = result.pop("stale_event", None)
    if stale_event:
        LOG(stale_event)
    if result["action"] != "ELIGIBLE":
        LOG(result)
        return result

    structure = result["structure"]
    side = result["side"]
    S0 = result["S0"]
    expiry = result["expiry"]
    entry_rv = result["entry_rv"]
    median_rv = result["median_rv"]
    api = result["api"]
    params = result["params"]

    cycle = {
        "instrument": instrument,
        "entry_date": today.isoformat(),
        "entry_ts": now.isoformat(),
        "expiry": expiry.isoformat(),
        "structure": structure,
        "phase": "DIRECTIONAL_ANCHOR",
        "spot_entry": S0,
        "lot_size": params["lot"],
        _SIDE_FOR_STRUCTURE[structure]: side,
        _SIDE_FOR_STRUCTURE[_OTHER_STRUCTURE[structure]]: None,
    }
    event = {
        "instrument": instrument,
        "action": "ENTER",
        "entry_rv": entry_rv,
        "median_rv": median_rv,
        "structure": structure,
        "gate3": result["gate3"],
        "cycle": cycle,
        "dry_run": not LIVE_ENABLED,
    }
    if not LIVE_ENABLED:
        LOG(event)
        return event

    qty = params["lot"] * MAX_LOTS
    enter_result = _enter_side_live(api, side, qty, remarks_prefix=f"NEUTRON_{instrument}")
    event["enter_result"] = enter_result
    event["broker"] = BROKER
    if enter_result["stage"].startswith("complete"):
        sl_ordno = enter_result.get("sl_orders", {}).get("short", {}).get("norenordno")
        side["sl_order_ids"] = {"short": sl_ordno}
        _register_reactive_hedge_close(instrument, _SIDE_FOR_STRUCTURE[structure], side, qty, sl_ordno)
        cycle[_SIDE_FOR_STRUCTURE[structure]] = side
        LOG(event)
        return event

    LOG({**event, "stranded": True})
    return {
        "instrument": instrument,
        "action": "HALT_STRANDED_LEGS",
        "stranded_legs": {"cycle": cycle, "enter_result": enter_result},
    }


def _mark_open(instrument: str, cycle: dict, closes, today: date, now: datetime) -> dict:
    S = float(closes[closes.index <= today].iloc[-1])
    expiry = date.fromisoformat(cycle["expiry"])
    entry_ts = datetime.fromisoformat(cycle["entry_ts"])
    expiry_ts = datetime.combine(expiry, time(15, 30))
    T = max((expiry - today).days / 365, 0)
    is_expiry_day = today >= expiry
    lot_size = cycle.get("lot_size", INSTRUMENT_PARAMS["NIFTY"]["lot"])

    if LIVE_ENABLED and not fo_market_is_open(now):
        # Same fo_market_is_open() gate as _try_enter — this tick's exit/
        # roll/MORPH_ADD paths all place real orders too, same phantom-order
        # risk as a fresh entry if attempted before 09:15. See
        # fo_market_is_open's docstring. 2026-08-05.
        return {"action": "SKIP_TICK", "instrument": instrument, "reason": "fo_market_not_open", "broker": BROKER}

    api = get_broker_session(BROKER) if LIVE_ENABLED else None
    if LIVE_ENABLED and api is None:
        return {"action": "SKIP_TICK", "instrument": instrument, "reason": "no_broker_session", "broker": BROKER}

    row = _read_enriched_row(instrument, today)
    if row is not None:
        row = _with_monthly_bb(row, closes, today)
    events = []
    active_sides = [s for s in ("put", "call") if cycle.get(s) is not None]

    # Reconciliation: did a resting SL already fire at the broker since the
    # last tick (cron down, or it fired between 15-min polls)? If so, a side
    # we think is still open is actually already closed at the broker — halt
    # for a human rather than keep computing PT/SL/TSL off a dead leg, or
    # worse, try to close it a second time. Same discipline as proton_live.py's
    # _check_exit reconciliation.
    if LIVE_ENABLED:
        finalized_sides = []
        for side_name in active_sides:
            side = cycle[side_name]
            if not side.get("sl_order_ids"):
                continue
            short_tsym = side["legs"]["short"]["tsym"]
            if resting_sl_fired_unreconciled(api, short_tsym):
                # feed.py's WS-reactive handler (config/tracked_sl_registry.py,
                # 2026-08-08) may have already closed the hedge within
                # seconds of the SL firing, and marks the side with
                # reactively_closed as proof before this tick ever runs.
                # If so, finalize cleanly instead of halting for a human --
                # the position really is flat, just needs the state file to
                # reflect it. Real fill prices for exact PnL aren't captured
                # by the reactive path (it confirms the close order placed,
                # not its fill price) -- logged as unknown rather than
                # guessed; a human can reconcile the exact number from the
                # broker ledger if needed, same as always. If NOT reactively
                # closed (feed.py down, hedge close failed, etc.), halt as
                # before -- this is the safety net, not a demotion of it.
                reactive = side.get("reactively_closed")
                if reactive:
                    events.append({
                        "side": side_name,
                        "reason": "REACTIVE_SL_FIRE_FINALIZED",
                        "hedge_close": reactive,
                        "broker": BROKER,
                    })
                    cycle[side_name] = None
                    finalized_sides.append(side_name)
                    continue
                stranded = {
                    "cycle": cycle,
                    "reason": "resting_sl_fired_unreconciled",
                    "side": side_name,
                    "broker": BROKER,
                }
                return {
                    "instrument": instrument,
                    "action": "HALT_STRANDED_LEGS",
                    "stranded_legs": stranded,
                }
        if finalized_sides:
            active_sides = [s for s in active_sides if s not in finalized_sides]

    for side_name in active_sides:
        side = cycle[side_name]
        structure = "bull_put_spread" if side["opt_type"] == "PE" else "bear_call_spread"
        value, pricing_source, leg_prices = _price_side(side, S, T)
        pnl = (side["entry_credit"] - value) * lot_size
        pt_level = side["entry_credit"] * (1 - PT_FRAC)
        sl_level = side["entry_credit"] * (1 + SL_MULT)

        reason = None
        if value <= pt_level:
            reason = "PT"
        elif value >= sl_level:
            reason = "SL"
        elif len(active_sides) == 2 and asymmetric_breakage_trigger(structure, side["short_k"], S):
            # Morph collapse: short strike breached while running as a full
            # condor -- close this (losing) side, leave the survivor alone.
            # asymmetric_breakage_trigger previously only set
            # cycle["phase"]="ASYMMETRIC_BREAKAGE" as a label with no
            # behavioral effect (grepped: never read elsewhere) -- the
            # collapse-back-to-single-spread half of MORPH was never wired,
            # only the add-side half (consolidation_trigger/MORPH_ADD) was.
            reason = "ASYMMETRIC_BREAKAGE"
            cycle["phase"] = "ASYMMETRIC_BREAKAGE"
        elif is_expiry_day:
            reason = "EXPIRY"

        # Resting SL-LMT is placed with retention="DAY" (exchange auto-cancels
        # it EOD) and previously only got re-placed when orbiter_tsl_ratchet
        # actually moved the trigger. In a quiet market the ratchet never
        # fires, so the day-1 order silently expires at the broker and never
        # gets re-armed on later days — found live 2026-07-31: both NEUTRON+
        # NIFTY legs' resting SLs showed CANCELED at ~day-1 EOD (2026-07-29)
        # and stayed unarmed through 2026-07-31 with the position still open.
        # resting_sl_fired_unreconciled() can't catch this (position qty is
        # still nonzero — the SL expired, it didn't fire), so nothing else
        # in this file would have noticed. Re-arm at the same dynamic_sl
        # trigger whenever the recorded order is confirmed dead.
        if reason is None and LIVE_ENABLED:
            old_ordno = side.get("sl_order_ids", {}).get("short")
            if old_ordno:
                status = shoonya_order_status(old_ordno)
                if status is not None and status.get("status") in FILL_FAILURE_STATUSES:
                    replace_result = _replace_resting_sl_live(
                        api, side, cycle.get("lot_size", lot_size), side["dynamic_sl"],
                        remarks_prefix=f"NEUTRON_{instrument}",
                    )
                    events.append(
                        {
                            "side": side_name,
                            "reason": "SL_REARMED_EXPIRED",
                            "old_status": status.get("status"),
                            "new_trigger": side["dynamic_sl"],
                            "replace_result": replace_result,
                            "broker": BROKER,
                        }
                    )

        current_short_ltp = leg_prices["short"] if leg_prices else None
        if reason is None and row is not None:
            if current_short_ltp is not None:
                old_sl = side["dynamic_sl"]
                # orbiter_tsl_ratchet's atr-scaled step is unusable here (see
                # _open_side's atr comment — wrong-unit index points, no
                # per-leg premium ATR/delta tracked). The dominant real-world
                # effect of that formula was snapping dynamic_sl down to
                # breakeven (entry_short_ltp) almost immediately once premium
                # decayed past the 25% threshold — its own
                # max(new_sl, short_entry_ltp) floor dominated given atr's
                # ~233pt magnitude vs a ~216 rupee premium. Reimplemented
                # directly here, dimensionally clean, no atr: ratchet to
                # breakeven once premium has decayed >= the same threshold,
                # never up. 2026-08-02.
                entry_ltp = side["entry_short_ltp"]
                if entry_ltp > 0:
                    drop_pct = (entry_ltp - current_short_ltp) / entry_ltp
                    threshold = ORBITER_CFG["tsl.ratchet.premium_drop_pct"] / 100.0
                    if drop_pct >= threshold:
                        # 2026-08-18: continuous trail, not a one-shot snap to breakeven --
                        # this used to freeze dynamic_sl at entry_ltp forever once threshold
                        # was first crossed, even as premium kept decaying further (real
                        # incident: NEUTRON+ call decayed ~60% while its SL sat pinned at
                        # exact breakeven the whole way). Reuses the same threshold as the
                        # ongoing trail distance -- no new number invented. Still min()-only,
                        # never moves up. See orbiter_weekly.orbiter_tsl_ratchet's docstring.
                        trailing_candidate = current_short_ltp * (1 + threshold)
                        side["dynamic_sl"] = min(side["dynamic_sl"], entry_ltp, trailing_candidate)
                if LIVE_ENABLED and side["dynamic_sl"] != old_sl and side.get("sl_order_ids", {}).get("short"):
                    replace_result = _replace_resting_sl_live(
                        api, side, cycle.get("lot_size", lot_size), side["dynamic_sl"],
                        remarks_prefix=f"NEUTRON_{instrument}",
                    )
                    events.append(
                        {
                            "side": side_name,
                            "reason": "SL_RATCHET_REPLACED",
                            "old_trigger": old_sl,
                            "new_trigger": side["dynamic_sl"],
                            "replace_result": replace_result,
                            "broker": BROKER,
                        }
                    )
                catastrophe = orbiter_catastrophe_stop(side["dynamic_sl"])
                if current_short_ltp >= catastrophe:
                    reason = "CATASTROPHE_STOP"
                elif current_short_ltp >= side["dynamic_sl"]:
                    reason = "TSL_ATR"
            if reason is None:
                # net_credit must be lot-multiplied to match pnl's units (pnl =
                # (entry_credit - value) * lot_size) — passing the bare
                # per-point entry_credit here inflated profit_pct/decay_pct by
                # exactly lot_size inside orbiter_tp_check (profit_pct =
                # current_pnl / net_credit * 100), causing IV_CRUSH/DECAY_80
                # to fire on ~2% real profit as if it were >100%. Found live,
                # 2026-07-29 — real entries were exiting within ~10-15 minutes
                # of opening, not a genuine fast decay.
                tp = orbiter_tp_check(
                    structure, side["entry_credit"] * lot_size, pnl, row, S, entry_ts, expiry_ts, now
                )
                if tp.triggered:
                    reason = tp.reason

            # Roll-in: each leg's OWN premium decay vs its own entry price,
            # independent of the other leg (wing width can float — Board
            # decision 2026-08-01). Requires real per-leg prices; skipped on
            # a BS-fallback tick. Only one leg rolls per tick (throttle real
            # order flow) — the other is re-checked next tick. Centralized
            # into elements.py's OptionsTrader.evaluate_leg_roll 2026-08-21
            # (previously NEUTRON+-only inline code, not shared with
            # HYDROGEN+) -- called unconditionally, not gated on
            # LIVE_ENABLED, same as before: _get_trader's mode (now threaded
            # from LIVE_ENABLED, see that function's own comment) is what
            # keeps this broker-safe when not live, while still logging
            # ROLL_IN_WOULD_TRIGGER for visibility.
            if reason is None and leg_prices is not None:
                def _new_strike_for(old_leg, _instrument=instrument):
                    step = INSTRUMENT_PARAMS[_instrument]["step"]
                    return old_leg["strike"] + step if old_leg["opt_type"] == "PE" else old_leg["strike"] - step

                def _resolve_new_leg(old_leg, opt_type, _instrument=instrument, _expiry=expiry, _S=S, _api=api):
                    new_strike = _new_strike_for(old_leg)
                    new_leg = _resolve_one_leg_monthly(_instrument, _expiry, _S, new_strike, opt_type)
                    if new_leg is None:
                        return None
                    return {
                        **new_leg,
                        "_close_price": _leg_ltp(_api, old_leg["exchange"], old_leg["token"]),
                        "_open_price": _leg_ltp(_api, new_leg["exchange"], new_leg["token"]),
                    }

                def _roll_margin_check(projected_wing, _value=value):
                    ceiling, ceiling_reason = nucleus_ceiling(NUCLEUS_TIER)
                    required_margin = max(projected_wing - _value, 0.0) * lot_size * MAX_LOTS
                    if ceiling is None or required_margin > ceiling:
                        return False, {
                            "required_margin": required_margin, "nucleus_ceiling": ceiling,
                            "nucleus_fail_reason": ceiling_reason, "broker": BROKER,
                        }
                    return True, {}

                def _roll_cash_check(open_price, qty, _api=api):
                    _, _, roll_cash_avail = check_account_margin(_api, BROKER)
                    return _hedge_cash_shortfall(open_price, qty, roll_cash_avail)

                _liquidity_check_fn = (
                    (lambda nl, _api=api: _strike_has_liquidity(_api, nl["exchange"], nl["token"]))
                    if instrument == "NIFTY" else None
                )

                roll_event = _get_trader(api).evaluate_leg_roll(
                    side, leg_prices,
                    {"short": SHORT_LEG_ROLL_DECAY_PCT, "hedge": HEDGE_LEG_ROLL_DECAY_PCT},
                    compute_new_strike_fn=_new_strike_for,
                    resolve_new_leg=_resolve_new_leg,
                    margin_check_fn=_roll_margin_check,
                    instrument=instrument, S=S, qty=cycle.get("lot_size", lot_size),
                    cash_check_fn=_roll_cash_check, live_enabled=LIVE_ENABLED,
                    # atr forced None — see _open_side's comment, same
                    # wrong-unit index-point ATR, unusable for the rolled
                    # leg's initial SL either. 2026-08-02.
                    atr=None, orbiter_initial_tsl_fn=orbiter_initial_tsl,
                    remarks_prefix=f"NEUTRON_{instrument}", liquidity_check_fn=_liquidity_check_fn,
                )
                if roll_event is not None:
                    if roll_event["reason"] == "HALT_STRANDED_LEGS":
                        return {
                            "instrument": instrument,
                            "action": "HALT_STRANDED_LEGS",
                            "stranded_legs": {
                                "cycle": cycle, "reason": "roll_open_failed", "side": side_name,
                                "leg": roll_event["leg"], "old_strike": roll_event["old_strike"],
                                "new_strike": roll_event["new_strike"], "roll_result": roll_event["roll_result"],
                                "broker": roll_event["broker"],
                            },
                        }
                    events.append({"side": side_name, **roll_event})

        if reason:
            event = {
                "side": side_name,
                "reason": reason,
                "value": value,
                "pricing_source": pricing_source,
                "pnl_per_lot": pnl,
            }
            if LIVE_ENABLED:
                qty = cycle.get("lot_size", lot_size)
                close_result = _exit_side_live(api, side, qty, leg_prices, remarks_prefix=f"NEUTRON_{instrument}")
                event["close_result"] = close_result
                event["broker"] = BROKER
                if close_result["stage"] == "complete":
                    cycle[side_name] = None
                else:
                    # partial/failed close — keep the side tracked (with
                    # legs_closed progress from _exit_side_live) so the next
                    # tick retries only the remaining leg(s); nulling it here
                    # would orphan a real open position with no further
                    # SL/TP/TSL monitoring.
                    event["partial_close_needs_human"] = True
                    cycle[side_name] = side
            else:
                cycle[side_name] = None
            events.append(event)
            continue

        # Gated on phase == "DIRECTIONAL_ANCHOR" only, until 2026-08-03: once
        # MORPH_ADD succeeded once (phase -> "CONSOLIDATION"), that phase
        # never reverts, so if the other side later exits on its own (e.g.
        # a profitable PCR_DIVERGENCE close, as happened live 2026-07-31)
        # this block could never re-evaluate — permanently stuck one-sided
        # regardless of market conditions, even in a trend that's exactly
        # when a fresh spread on the closed side would help. Found live
        # 2026-08-03 (NIFTY gapped up, put side had already closed 07-31,
        # call side left naked with no re-add path). consolidation_trigger's
        # own PCR-flat + active-side-unbreached check already provides the
        # real safety gate (won't fire mid-trend/mid-breach) — the phase
        # restriction was redundant and wrong. Now re-evaluates every tick
        # whenever exactly one side is active, regardless of phase history.
        # MORPH_ADD centralized into elements.py's OptionsTrader.evaluate_morph_add
        # 2026-08-21 (previously duplicated inline, identically, in this file
        # and hydrogen_ic_pilot_orbiter.py). Gate history/re-evaluation
        # comment above still applies — consolidation_trigger itself lives
        # inside evaluate_morph_add now, phase history no longer gates entry.
        # Outer row/active_sides gate kept here (not just inside
        # evaluate_morph_add) because it also scopes the asymmetric_breakage_trigger
        # fallback below, which evaluate_morph_add knows nothing about.
        if row is not None and len(active_sides) == 1:
            def _build_morph_side(other_structure, _row=row, _S=S):
                return _open_side(
                    instrument, other_structure, _with_monthly_bb(_row, closes, today), _S, expiry, side["sigma"], today
                )

            def _morph_cash_check(hedge_price, qty, cash_avail):
                return _hedge_cash_shortfall(hedge_price, qty, cash_avail)

            morph_event = _get_trader(api).evaluate_morph_add(
                active_sides, structure, side["short_k"], row, S,
                build_new_side_fn=_build_morph_side, qty=cycle.get("lot_size", lot_size),
                remarks_prefix=f"NEUTRON_{instrument}", live_enabled=LIVE_ENABLED,
                cash_check_fn=_morph_cash_check,
            )
            if morph_event is not None:
                other_side_name = morph_event["side"]
                if morph_event["reason"] == "MORPH_ADD":
                    new_side = morph_event["new_side"]
                    cycle[other_side_name] = new_side
                    cycle["phase"] = "CONSOLIDATION"
                    if LIVE_ENABLED:
                        _register_reactive_hedge_close(
                            instrument, other_side_name, new_side,
                            cycle.get("lot_size", lot_size), morph_event.get("sl_ordno"),
                        )
                events.append({**morph_event, "side": other_side_name})
            elif asymmetric_breakage_trigger(structure, side["short_k"], S):
                cycle["phase"] = "ASYMMETRIC_BREAKAGE"

    if not any(cycle.get(s) is not None for s in ("put", "call")):
        return {
            "action": "EXIT",
            "instrument": instrument,
            "spot": S,
            "exits": events,
            "cycle": cycle,
        }
    return {
        "action": "MORPH" if any(e.get("reason") == "MORPH_ADD" for e in events) else "HOLD",
        "instrument": instrument,
        "spot": S,
        "events": events,
        "cycle": cycle,
    }


def run_daily(instrument: str, now: datetime = None) -> dict:
    now = now or datetime.now()
    today = now.date()

    cycle = STATE()
    if isinstance(cycle, dict) and cycle.get("stranded_legs"):
        result = {
            "instrument": instrument,
            "action": "HALT_STRANDED_LEGS",
            "stranded_legs": cycle["stranded_legs"],
        }
        LOG(result)
        return result

    if instrument == "NIFTY":
        closes = combined_daily_closes()
    else:
        closes = combined_daily_closes_sensex()

    if cycle is not None:
        result = _mark_open(instrument, cycle, closes, today, now)
        if result["action"] == "EXIT":
            SAVE(None)
            LOG(result)
        elif result["action"] in ("SKIP_TICK", "HALT_STRANDED_LEGS"):
            if result["action"] == "HALT_STRANDED_LEGS":
                SAVE({"stranded_legs": result["stranded_legs"]})
            LOG(result)
        else:
            SAVE(cycle)
            LOG(result)
    else:
        result = _try_enter(instrument, closes, today, now)
        if result.get("action") == "ENTER":
            SAVE(result["cycle"])
        elif result.get("action") == "HALT_STRANDED_LEGS":
            SAVE({"stranded_legs": result["stranded_legs"]})
    return result


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in INSTRUMENT_PARAMS:
        print("Usage: python3 monthly_ic_pilot_orbiter.py NIFTY|SENSEX", file=sys.stderr)
        sys.exit(1)

    INSTRUMENT = sys.argv[1].upper()
    BASE = Path(__file__).resolve().parent
    # Existing plain-name files already carry real paper-trading history
    # (running since before this real-order path existed) — LIVE gets its
    # own distinctly-named path instead, so flipping NEUTRON_LIVE_TRADING=YES
    # on can never be misread as "continue this paper cycle with real orders."
    # Inverse of proton_live.py's convention (which never had pre-existing
    # paper history under the plain name) for exactly that reason.
    _fname = f"monthly_ic_pilot_orbiter_{INSTRUMENT.lower()}"
    STATE_FILE = BASE / "data" / "neutron" / (f"{_fname}_live_state.json" if LIVE_ENABLED else f"{_fname}_state.json")
    LEDGER_FILE = BASE / "logs" / "neutron" / (f"{_fname}_live.jsonl" if LIVE_ENABLED else f"{_fname}.jsonl")
    ORDER_MODE = "REAL" if LIVE_ENABLED else "PAPER"

    def STATE() -> dict | None:
        if STATE_FILE.exists():
            return json.loads(STATE_FILE.read_text())
        return None

    def SAVE(cycle: dict | None):
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(cycle, indent=2, default=str))

    def LOG(event: dict):
        """Auto-tags `module` (caller, via stack introspection) and
        `order_mode` (ORDER_MODE constant above, not buried inline)."""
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
