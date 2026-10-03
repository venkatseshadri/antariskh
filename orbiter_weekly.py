"""ORBITER v3.0 specs, multi-day-adapted for PROTON's weekly NIFTY iron condor.

Ports the same 5 module specs retrofitted into ATOM (Tier 1, intraday) —
Multi-Gated Entry, ATR Trailing Stop, Dynamic Take-Profit, Dynamic Legging
(see atom/src/atom/orbiter.py) — into a Friday-entry/Tuesday-expiry hold
instead of a same-day session. ATOM's "DTE Selection" doc has no analog
here: it's weekday->index-alternation for ATOM's own intraday NIFTY/SENSEX
swap, and PROTON already has its own fixed weekly cadence.

Data source: `market_data_enriched` / `market_data_multitf` in
capture_nifty.sqlite — the SAME physical DB ATOM's Penguin pipeline writes
to (see config/sqlite_schema.py). Read-only, mode=ro, same pattern as
monthly_ic_pilot.py's _live_daily_closes(). This couples gate/TP data
freshness to ATOM's enricher uptime — by design, gates fail CLOSED (skip
entry, retry next Friday) when the row is missing, while TSL/TP-array
enhancements fail OPEN (the existing static PT/SL backstop in
weekly_ic_pilot_orbiter.py keeps running regardless, so a stale enricher
never leaves a position unmonitored).

No physical ORBITER doc01-05 file exists anywhere in the repo — "spec" is
atom/src/atom/orbiter.py's actual implementation. Legging Phase 3
(asymmetric breakage) mirrors that file's own status: built, never proven
to change exit behavior even at the source (independent per-leg exit
checks already produce the same outcome) — ported here for parity, not
because it's validated.
"""

from __future__ import annotations

import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

sys.path.insert(0, "/home/trading_ceo/projects/atom/src")
from atom.orbiter import (  # noqa: E402
    _gate1_regime_core,
    _gate1_tiger_override_core,
)

from config.sqlite_schema import get_sqlite_capture_path

STRIKE_GAP = 50  # NIFTY only, matches monthly_ic_pilot.STRIKE_GAP

ORBITER_CFG = {
    "gate1.adx.max": 25,
    "gate1.cpr_wide_pct_min": 0.25,  # reverted 07-18 recalibration attempt — narrow CPR correctly flagged 2/2 real trend days (07-16/17), so 0 organic passes was the filter working. Real fix needs a redesign (CPR gates 9:15 alone; ADX is intraday-only per doc), not a threshold tweak.
    "gate1.cpr_wide_min": 0.008,
    "gate1.bb_width_wide_min": 0.003,
    "gate1.structural_window_end": "09:45",  # ADX(14) warm-up (2x14 bars): before this, Gate1 leans on CPR (07-18, revised 07-19)
    "gate1.structural_window_adx_ceiling": 60.0,  # even pre-warmup, block an obvious sustained trend (07-19)
    "gate1.tiger.time_gate": "10:00",
    "gate1.tiger.adx_ceiling": 40.0,
    "gate3.pcr.bull_div_thr": 0.75,
    "gate3.pcr.bear_div_thr": 1.25,
    "phase2.adx.max": 20,
    "phase2.pcr.flat.low": 0.85,
    "phase2.pcr.flat.high": 1.15,
    "tp.vwap_stddev": 2.5,
    "tp.iv_crush.profit_pct": 55,
    "tp.iv_crush.time_pct": 25,
    "tp.decay_target_pct": 80,
    "tsl.atr_multiplier": 1.5,
    "tsl.ratchet.premium_drop_pct": 25,
    "tsl.ratchet.atr_fraction": 0.5,
    "tsl.catastrophe.above_pct": 50,
}


def _f(x) -> float | None:
    if x is None:
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _read_enriched_row(instrument: str = "NIFTY", today: date | None = None) -> dict | None:
    """Latest market_data_enriched + daily market_data_multitf row for `today`.

    Read-only (mode=ro) against the shared capture SQLite — same isolation
    pattern as monthly_ic_pilot.py's _live_daily_closes(). Returns None if
    no enriched row exists for `today` (enricher down/not yet run today) —
    callers must fail closed on entry gates, fail open on TP/TSL extras.

    Fallback (2026-07-17): if today's enriched data is not yet available
    (common early Monday before 09:15 enricher produces its first bar),
    falls back to yesterday's latest enriched row with `_stale_fallback=True`
    in the returned dict. Callers can check this flag to decide whether to
    use the stale data for entry gating or skip."""
    today = today or date.today()
    day_prefix = today.isoformat()
    path = get_sqlite_capture_path(instrument)
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            "SELECT * FROM market_data_enriched WHERE instrument=? "
            "AND timestamp LIKE ? ORDER BY timestamp DESC LIMIT 1",
            (instrument, f"{day_prefix}%"),
        ).fetchone()
        if row is not None:
            out = dict(row)
            daily = con.execute(
                "SELECT bb_upper, bb_lower, atr FROM market_data_multitf "
                "WHERE instrument=? AND timeframe_min=1440 AND timestamp LIKE ? "
                "ORDER BY timestamp DESC LIMIT 1",
                (instrument, f"{day_prefix}%"),
            ).fetchone()
            if daily is not None and daily["atr"] is not None:
                out["atr_daily"] = daily["atr"]
            out["_stale_fallback"] = False
            return out

        yesterday = today - timedelta(days=1)
        yday_prefix = yesterday.isoformat()
        row = con.execute(
            "SELECT * FROM market_data_enriched WHERE instrument=? "
            "AND timestamp LIKE ? ORDER BY timestamp DESC LIMIT 1",
            (instrument, f"{yday_prefix}%"),
        ).fetchone()
        if row is None:
            return None
        out = dict(row)
        y_daily = con.execute(
            "SELECT bb_upper, bb_lower, atr FROM market_data_multitf "
            "WHERE instrument=? AND timeframe_min=1440 AND timestamp LIKE ? "
            "ORDER BY timestamp DESC LIMIT 1",
            (instrument, f"{yday_prefix}%"),
        ).fetchone()
        if y_daily is not None and y_daily["atr"] is not None:
            out["atr_daily"] = y_daily["atr"]
        out["_stale_fallback"] = True
        return out
    finally:
        con.close()


# ── 3-Gate Entry ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class GateResult:
    passed: bool
    gate: str
    reason: str
    details: dict = field(default_factory=dict)


def gate1_regime(row: dict) -> GateResult:
    """Gate 1: Regime Filter — thin adapter over the shared core in
    atom/src/atom/orbiter.py (centralized 2026-07-19; previously hand-ported
    3x across atom/orbiter.py, this file, and orbiter_monthly.py — see
    _gate1_regime_core's docstring there for the full history, including
    the structural pre-open window / ADX sanity ceiling / prior-day-ADX
    rejection all documented once, centrally, instead of 3x here)."""
    return _gate1_regime_core(row, row.get("timestamp") or "", ORBITER_CFG)


def gate1_tiger_override(row: dict, g1: GateResult, bar_ts: str | None = None) -> GateResult:
    """Monday-gap tiger fencing — thin adapter over the shared core in
    atom/src/atom/orbiter.py (centralized 2026-07-19). `bar_ts` is an ISO
    timestamp string; if None, time check defaults to False (caller is
    responsible for providing the right bar time)."""
    return _gate1_tiger_override_core(row, g1, bar_ts or "", ORBITER_CFG, structure_label="IRON_CONDOR")


def gate3_entry_abort(row: dict, structure: str | None = None) -> GateResult:
    """Gate 3: PCR-divergence entry-abort check (Option A: Directional Wing Filter)."""
    pcr = _f(row.get("pcr_total"))
    if pcr is None:
        return GateResult(True, "GATE3_ENGINE", "PASSED: no PCR data (skip gate)", {})

    extreme_low = ORBITER_CFG.get("gate3.pcr.extreme_low", 0.40)
    extreme_high = ORBITER_CFG.get("gate3.pcr.extreme_high", 1.80)
    if pcr < extreme_low or pcr > extreme_high:
        return GateResult(
            False, "GATE3_ENGINE", f"PCR={pcr:.2f} extreme panic/euphoria — ABORT", {"pcr": pcr}
        )

    bull_div_thr = ORBITER_CFG["gate3.pcr.bull_div_thr"]
    bear_div_thr = ORBITER_CFG["gate3.pcr.bear_div_thr"]
    bull_div = pcr < bull_div_thr
    bear_div = pcr > bear_div_thr

    if structure is None:
        if bull_div:
            return GateResult(
                False, "GATE3_ENGINE", f"PCR={pcr:.2f} < bull_div — ABORT", {"pcr": pcr}
            )
        if bear_div:
            return GateResult(
                False, "GATE3_ENGINE", f"PCR={pcr:.2f} > bear_div — ABORT", {"pcr": pcr}
            )
        return GateResult(
            True, "GATE3_ENGINE", f"PASSED: PCR={pcr:.2f} within range", {"pcr": pcr}
        )

    # Option A: Directional Wing Filtering
    if bear_div:
        if structure == "bear_call_spread":
            return GateResult(
                False,
                "GATE3_ENGINE",
                f"PCR={pcr:.2f} > {bear_div_thr} blocks bear_call_spread (bullish sentiment)",
                {"pcr": pcr},
            )
        if structure == "iron_condor":
            return GateResult(
                True,
                "GATE3_ENGINE",
                f"PASSED: PCR={pcr:.2f} bullish sentiment degrades condor to bull_put_spread",
                {"pcr": pcr, "structure": "bull_put_spread", "original_structure": "iron_condor"},
            )
        return GateResult(
            True,
            "GATE3_ENGINE",
            f"PASSED: PCR={pcr:.2f} bullish sentiment permits bull_put_spread",
            {"pcr": pcr},
        )

    if bull_div:
        if structure == "bull_put_spread":
            return GateResult(
                False,
                "GATE3_ENGINE",
                f"PCR={pcr:.2f} < {bull_div_thr} blocks bull_put_spread (bearish sentiment)",
                {"pcr": pcr},
            )
        if structure == "iron_condor":
            return GateResult(
                True,
                "GATE3_ENGINE",
                f"PASSED: PCR={pcr:.2f} bearish sentiment degrades condor to bear_call_spread",
                {"pcr": pcr, "structure": "bear_call_spread", "original_structure": "iron_condor"},
            )
        return GateResult(
            True,
            "GATE3_ENGINE",
            f"PASSED: PCR={pcr:.2f} bearish sentiment permits bear_call_spread",
            {"pcr": pcr},
        )

    return GateResult(
        True, "GATE3_ENGINE", f"PASSED: PCR={pcr:.2f} within balanced range", {"pcr": pcr}
    )


@dataclass(frozen=True)
class StrikeMap:
    put_short: int
    put_hedge: int
    call_short: int
    call_hedge: int
    vwap: float
    bb_upper: float | None
    bb_lower: float | None
    max_pain: int | None
    atm: int


def gate2_strikes(row: dict, spot: float, wing_strikes: int = 3) -> StrikeMap:
    """Gate 2: anchor condor short strikes off 20-delta (proton_live.py's
    delta_strike(), 2026-08-13 Board call -- ~80% single-side / ~60% combined
    IC POP, theoretical) if present, else real BB (multitf daily), else
    synthesize from bb_width (same fallback ATOM uses), plus VWAP/MaxPain."""
    atm = round(spot / STRIKE_GAP) * STRIKE_GAP
    vwap = _f(row.get("vwap_real")) or _f(row.get("vwap")) or spot
    bb_width = _f(row.get("bb_width"))

    if row.get("bb_upper_real") is not None:
        bb_upper, bb_lower = _f(row["bb_upper_real"]), _f(row["bb_lower_real"])
    elif bb_width and bb_width > 0:
        bb_upper, bb_lower = spot * (1 + bb_width / 2), spot * (1 - bb_width / 2)
    else:
        bb_upper, bb_lower = None, None

    max_pain_raw = _f(row.get("max_pain_strike"))
    max_pain = int(max_pain_raw) if max_pain_raw else None

    def _nearest(target: float) -> int:
        return round(target / STRIKE_GAP) * STRIKE_GAP

    if row.get("put_delta_strike") is not None and row.get("call_delta_strike") is not None:
        put_short = int(row["put_delta_strike"])
        call_short = int(row["call_delta_strike"])
    elif bb_upper and bb_lower:
        call_short = _nearest(bb_upper) + STRIKE_GAP
        put_short = _nearest(bb_lower) - STRIKE_GAP
    else:
        call_short = atm + wing_strikes * STRIKE_GAP
        put_short = atm - wing_strikes * STRIKE_GAP

    call_short = max(call_short, atm + wing_strikes * STRIKE_GAP)
    put_short = min(put_short, atm - wing_strikes * STRIKE_GAP)
    call_hedge = call_short + wing_strikes * STRIKE_GAP
    put_hedge = put_short - wing_strikes * STRIKE_GAP

    if max_pain is not None and max_pain != atm:
        if max_pain > atm:
            call_short = max(call_short, max_pain + wing_strikes * STRIKE_GAP)
            call_hedge = call_short + wing_strikes * STRIKE_GAP
        else:
            put_short = min(put_short, max_pain - wing_strikes * STRIKE_GAP)
            put_hedge = put_short - wing_strikes * STRIKE_GAP

    # NOT applying orbiter_monthly.py's 50-ending liquidity snap here —
    # checked 2026-08-05 (added, then reverted same day): PROTON+ trades
    # the NEAREST weekly expiry, and a live comparison on HYDROGEN+'s
    # next-week contract (2 weeks out, less liquid than PROTON+'s 1-week)
    # showed every strike — 50- and 100-ending alike — genuinely liquid
    # (80k-600k+ OI, sub-0.6pt spreads). The dead-50-strike gap that
    # motivated the monthly-side fix is monthly-specific (contracts ~3
    # weeks+ out where trading interest concentrates on round-100 strikes),
    # not a weekly one.

    return StrikeMap(
        put_short, put_hedge, call_short, call_hedge, vwap, bb_upper, bb_lower, max_pain, atm
    )


# ── Dynamic Legging Phase Machine ──────────────────────────────────────────


def phase_machine_direction(row: dict, spot: float) -> str:
    """Phase 1: directional anchor via VWAP vs spot. Prefers row['vwap_real']
    (real 5d SMA, see proton_live.py._weekly_bb) over the ~3hr rolling
    buffer vwap -- wrong-timeframe fix, 2026-08-12, ported from
    orbiter_monthly.py's 2026-08-02 fix for the same bug in NEUTRON+.

    Trend-following mapping (2026-09-02, owner-approved INTENTIONAL_STRATEGY_
    CHANGE, ported from the same fix in elements/legacy_orbiter.py's copy —
    see docs/neutron_oop_refactor.md Conflict A / §17). Previously inverted:
    sold a CALL credit spread on an up-move and a PUT credit spread on a
    down-move. Spot above VWAP (uptrend) now sells a PUT credit spread;
    spot below VWAP (downtrend) sells a CALL credit spread; the neutral
    zone stays a PUT default (this module's own consolidation_trigger/
    MORPH_ADD path, unlike NEUTRON+'s, was not extended to an immediate
    iron-condor entry -- out of scope for this port, see the ledger)."""
    vwap = _f(row.get("vwap_real")) or _f(row.get("vwap"))
    if vwap and spot > vwap * 1.002:
        return "bull_put_spread"
    if vwap and spot < vwap * 0.998:
        return "bear_call_spread"
    return "bull_put_spread"


def consolidation_trigger(row: dict, structure: str, short_strike: float, spot: float) -> bool:
    """Phase 2: fire MORPH_ADD when PCR flat, short strike unbreached.
    ADX gate dropped 2026-08-12, ported from orbiter_monthly.py's 2026-08-01
    fix (same reasoning): this file's `adx` is computed over 1-MINUTE bars
    (enrichers/lib/buffer.py), a ~14-minute lookback that says nothing about
    whether the regime holds for the rest of a multi-day hold. Live-verified
    2026-08-12: on today's real data this fired a MORPH just 5 minutes after
    a simulated entry, off a single noisy ADX dip below 20, not real
    consolidation. PCR (live OI snapshot) + the unbreached check remain."""
    pcr = _f(row.get("pcr_total"))
    pcr_ok = True
    if pcr is not None:
        pcr_ok = ORBITER_CFG["phase2.pcr.flat.low"] <= pcr <= ORBITER_CFG["phase2.pcr.flat.high"]
    breached = spot <= short_strike if structure == "bull_put_spread" else spot >= short_strike
    return pcr_ok and not breached


def asymmetric_breakage_trigger(structure: str, short_strike: float, spot: float) -> bool:
    """Phase 3: has the short strike been breached by spot."""
    return spot <= short_strike if structure == "bull_put_spread" else spot >= short_strike


# ── ORBITER TSL (ATR-based, ratchets down only) ────────────────────────────


def orbiter_initial_tsl(
    short_entry_ltp: float, atr_value: float | None, sl_pct_fallback: float = 35.0
) -> float:
    """atr_value is ignored — see orbiter_tsl_ratchet's docstring. atr_value
    stays in the signature (unused) so proton_live.py/weekly_ic_pilot_
    orbiter.py's call sites don't need changing. 2026-08-02."""
    return round(short_entry_ltp * (1 + sl_pct_fallback / 100.0), 2)


def orbiter_tsl_ratchet(
    current_sl: float, short_entry_ltp: float, short_current_ltp: float, atr_value: float | None
) -> float:
    """atr_value is ignored (kept in the signature, see orbiter_initial_tsl).
    atr_daily here is the underlying index's own real daily ATR (market_
    data_multitf, timeframe_min=1440 — genuinely daily-scoped, not the ~3hr
    rolling-buffer version monthly_ic_pilot_orbiter.py's wrong-TF bug was
    about), but it was still added directly onto a rupee OPTION premium
    with no delta/vol conversion — index points vs premium rupees,
    dimensionally wrong regardless of timeframe. Same root cause, same fix
    as monthly_ic_pilot_orbiter.py, 2026-08-02: reimplemented as a clean
    breakeven ratchet instead — once premium has decayed >= the configured
    threshold from entry, ratchet SL to breakeven, no ATR involved. Never
    moves the SL up.

    2026-08-18: continuous trail added — this used to snap to breakeven
    ONCE (drop_pct >= threshold) and then freeze there forever, no matter
    how much further premium decayed. Real incident: NEUTRON+/HYDROGEN+
    call legs decayed ~60% from entry while their resting SL sat pinned at
    exact breakeven the whole way down, protecting none of the real
    unrealized profit that had built up. Once activated, now also trails to
    `short_current_ltp * (1 + threshold)` — the same configured threshold
    used to gate activation, reused as the ongoing trail distance rather
    than inventing a new number — taking whichever of breakeven/trail is
    tighter. Still monotonic (min() only), still never moves up."""
    if short_entry_ltp <= 0:
        return current_sl
    drop_pct = (short_entry_ltp - short_current_ltp) / short_entry_ltp
    threshold = ORBITER_CFG["tsl.ratchet.premium_drop_pct"] / 100.0
    if drop_pct >= threshold:
        trailing_candidate = short_current_ltp * (1 + threshold)
        return min(current_sl, short_entry_ltp, trailing_candidate)
    return current_sl


def orbiter_catastrophe_stop(dynamic_sl: float) -> float:
    return round(dynamic_sl * (1 + ORBITER_CFG["tsl.catastrophe.above_pct"] / 100.0), 2)


# ── 5-Point Take-Profit Priority Array (multi-day elapsed time) ────────────


@dataclass(frozen=True)
class OrbiterExit:
    triggered: bool
    reason: str | None
    pnl: float | None
    detail: str = ""


def orbiter_tp_check(
    structure: str,
    net_credit: float,
    current_pnl: float | None,
    row: dict,
    spot: float,
    entry_ts: datetime,
    expiry_ts: datetime,
    now_ts: datetime,
) -> OrbiterExit:
    """Same 5-point priority order as ATOM, EOD_HARD dropped (PROTON's existing
    `today >= expiry` EXPIRY check is the multi-day equivalent — caller runs
    this before that check each tick). `elapsed`/`total_duration` are the
    Friday-entry-to-Tuesday-expiry window, not same-day HH:MM."""
    # P1: Statistical Stretch (VWAP +/- 2.5 sigma). Prefers *_real (5d SMA)
    # over the intraday buffer values -- without this, bb_width's tiny
    # intraday scale (~0.001-0.002) produces a stretch band only a few
    # points wide, firing VWAP_STRETCH within one tick of nearly every
    # entry regardless of what the position is actually doing. Same bug
    # NEUTRON+ hit and fixed 2026-08-05 (see monthly_ic_pilot_orbiter.py's
    # _with_monthly_bb docstring), ported here 2026-08-12.
    vwap = _f(row.get("vwap_real")) or _f(row.get("vwap"))
    if vwap:
        bb_width = _f(row.get("bb_width_real")) or _f(row.get("bb_width")) or 0.0
        sigma_est = vwap * bb_width / 4 if bb_width else vwap * 0.01
        thr = ORBITER_CFG["tp.vwap_stddev"]
        upper, lower = vwap + thr * sigma_est, vwap - thr * sigma_est
        if spot >= upper or spot <= lower:
            return OrbiterExit(
                True,
                "VWAP_STRETCH",
                current_pnl,
                f"spot {spot} >= {upper:.0f} or <= {lower:.0f} ({thr}sigma)",
            )

    # P3: IV Crush (>=55% profit in <25% of the hold elapsed)
    if current_pnl is not None and net_credit > 0:
        profit_pct = current_pnl / net_credit * 100
        total_duration = max((expiry_ts - entry_ts).total_seconds(), 1)
        elapsed = (now_ts - entry_ts).total_seconds()
        time_pct = elapsed / total_duration * 100
        if (
            profit_pct >= ORBITER_CFG["tp.iv_crush.profit_pct"]
            and time_pct < ORBITER_CFG["tp.iv_crush.time_pct"]
        ):
            return OrbiterExit(
                True,
                "IV_CRUSH",
                current_pnl,
                f"{profit_pct:.0f}% profit in {time_pct:.0f}% of hold",
            )

    # P4: PCR Divergence (smart-money reversal, only exits winners)
    pcr = _f(row.get("pcr_total"))
    if pcr is not None and current_pnl is not None and current_pnl > 0:
        bull_div = pcr < ORBITER_CFG["gate3.pcr.bull_div_thr"]
        bear_div = pcr > ORBITER_CFG["gate3.pcr.bear_div_thr"]
        if structure == "bull_put_spread" and bear_div:
            return OrbiterExit(
                True, "PCR_DIVERGENCE", current_pnl, f"PCR={pcr:.2f} bear_div, bull put profitable"
            )
        if structure == "bear_call_spread" and bull_div:
            return OrbiterExit(
                True, "PCR_DIVERGENCE", current_pnl, f"PCR={pcr:.2f} bull_div, bear call profitable"
            )

    # P5: 80% decay
    if current_pnl is not None and net_credit > 0:
        decay_pct = current_pnl / net_credit * 100
        if decay_pct >= ORBITER_CFG["tp.decay_target_pct"]:
            return OrbiterExit(
                True, "DECAY_80", current_pnl, f"{decay_pct:.0f}% of net credit captured"
            )

    return OrbiterExit(False, None, current_pnl)
