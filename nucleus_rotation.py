"""NUCLEUS ROTATION — dynamic margin router between NEUTRON+/ATOM/HYDROGEN+,
built 2026-08-15 after NEUTRON+ sat blocked (vol-filter, then EWMA regime)
for 2 straight days with its NUCLEUS ceiling fully idle. When NEUTRON+ is
blocked, its idle T4_NEUTRON ceiling gets temporarily redirected to whichever
of ATOM/HYDROGEN can actually use it right now, instead of sitting unused.
Reverses the moment NEUTRON+ becomes eligible again.

Full spec (user-confirmed, 2026-08-14/15 conversation — see chat, not
re-derivable from code alone):
  - NEUTRON "blocked" = flat (no open cycle) AND its own evaluate_entry_gates
    fails on ANY gate (vol filter, gate3 PCR, margin floor, broker-flat,
    nucleus ceiling) — not just the vol filter alone.
  - Priority when blocked: ATOM first, if ATOM's own Gate 1
    (atom.orbiter.gate1_regime, the SAME shared/centralized core NEUTRON+/
    HYDROGEN+ import — not a drifted copy) currently passes ("not too
    volatile") -> bump T1_ATOM's ceiling via nucleus.py's rotation-state
    transfer. ATOM's own risk.py already reads ceiling_inr live every cycle
    (atom/src/atom/risk.py:219-226) and sizes accordingly — no new order-
    placement code needed on ATOM's side at all.
  - Else HYDROGEN, if its own evaluate_entry_gates() passes -> open a NEW,
    INDEPENDENT IC structure (own state file, own ledger) sized against
    T4_NEUTRON's own ceiling entry (NUCLEUS_TIER override, this process
    only — safe, cron spawns a fresh process each run, never shared with
    HYDROGEN's own real 15-min cron). HYDROGEN's real position is never
    touched by this at all.
  - Else: idle that cycle. No PROTON leg — its own hold-window redesign is
    unfinished/disabled, deferred explicitly (2026-08-14 conversation).
  - Reversal, once NEUTRON's full gate passes again:
      ATOM leg -> clear the rotation state; nucleus.py's next allocation
      stops transferring. No forced close — ATOM is intraday, self-flattens,
      any open ATOM position rides its own exit.
      HYDROGEN leg -> close ONLY the added structure, ONLY if its net P&L is
      breakeven or better (loss-guard). If underwater, skip this cycle,
      retry next hour, let it ride to its own SL/PT untouched.
  - Checked hourly. A rotation (open OR reverse, either leg) can't fire again
    within ROTATION_COOLDOWN_MIN of the last one — avoids flip-flopping on a
    borderline day (NEUTRON's eligibility has sat within ~2% of its own
    threshold for days at a time, see 2026-08-13/14 logs).
  - Fully automatic, no Telegram confirm — explicit user override, this is a
    bigger departure from this project's human-in-the-loop norm than
    anything else built so far; flagged repeatedly during design, standing
    override accepted "till all 4 systems are running."
  - Race safety: the HYDROGEN leg acquires HYDROGEN's OWN cron lockfile
    (locks/hydrogen_ic_pilot_orbiter_nifty.lock) before opening/closing the
    extra structure — same lock its own 15-min cron takes non-blocking, so
    HYDROGEN's tick just skips if we're mid-rotation, and we wait briefly if
    HYDROGEN's tick is mid-flight. Same race class as the tsym-ownership
    TOCTOU already found/fixed once between these two tiers. The ATOM leg
    only writes a ceiling number (no position placed here), no lock needed.
  - HYDROGEN's extra structure, once open, is monitored at HYDROGEN's own
    15-min cadence, NOT this module's hourly cadence — see the small hook in
    hydrogen_ic_pilot_orbiter.py's run_daily(). Hourly is the rotation
    DECISION cadence; leaving a live position unmonitored for up to an hour
    would be a real, avoidable risk gap.

Run once per hour via cron/run_nucleus_rotation.sh — NOT installed on
algo_prod's live crontab yet, pending explicit go-ahead (see chat: this is
the actual "go live" moment for a new automated real-money system, kept as a
separate step from "build it").
"""
from __future__ import annotations

import sys
import os
projects_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../projects"))
if projects_dir not in sys.path:
    sys.path.insert(0, projects_dir)

import fcntl
import json
import sys
from datetime import date, datetime
from pathlib import Path

import neutron.archive.monthly_ic_pilot_orbiter as neutron
import hydrogen_ic_pilot_orbiter as hydrogen
import nucleus
from orbiter_monthly import gate1_regime, _read_enriched_row
from neutron.archive.monthly_ic_pilot import combined_daily_closes as neutron_closes
from elements.action_types import ENTER

ROTATION_COOLDOWN_MIN = 90  # 1-2hr per spec, midpoint

BASE = Path(__file__).resolve().parent
STATE_PATH = BASE / "data" / "nucleus_rotation_state.json"
HYDROGEN_EXTRA_STATE_PATH = BASE / "data" / "hydrogen" / "nucleus_rotation_hydrogen_extra_state.json"
HYDROGEN_EXTRA_LEDGER_PATH = BASE / "logs" / "hydrogen" / "nucleus_rotation_hydrogen_extra.jsonl"
LEDGER_PATH = BASE / "logs" / "nucleus_rotation.jsonl"
HYDROGEN_LOCK_PATH = BASE / "locks" / "hydrogen_ic_pilot_orbiter_nifty.lock"  # HYDROGEN's OWN cron lockfile


def _log_ledger(event: dict):
    LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    event = {"ts": datetime.now().isoformat(), **event}
    with open(LEDGER_PATH, "a") as f:
        f.write(json.dumps(event, default=str) + "\n")


def _load_state() -> dict:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text())
        except json.JSONDecodeError:
            pass
    return {"active": False, "target_tier": None, "amount_inr": None, "opened_at": None, "last_decision_ts": None}


def _save_state(state: dict):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.write_text(json.dumps(state, indent=2, default=str))


def _cooldown_active(state: dict, now: datetime) -> bool:
    ts = state.get("last_decision_ts")
    if not ts:
        return False
    last = datetime.fromisoformat(ts)
    return (now - last).total_seconds() / 60 < ROTATION_COOLDOWN_MIN


def _read_hydrogen_extra_cycle() -> dict | None:
    if HYDROGEN_EXTRA_STATE_PATH.exists():
        raw = HYDROGEN_EXTRA_STATE_PATH.read_text()
        return json.loads(raw) if raw.strip() else None
    return None


def _save_hydrogen_extra_cycle(cycle: dict | None):
    HYDROGEN_EXTRA_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    HYDROGEN_EXTRA_STATE_PATH.write_text(json.dumps(cycle, indent=2, default=str))


def _log_hydrogen_extra(event: dict):
    HYDROGEN_EXTRA_LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    event = {"ts": datetime.now().isoformat(), **event}
    with open(HYDROGEN_EXTRA_LEDGER_PATH, "a") as f:
        f.write(json.dumps(event, default=str) + "\n")


class _HydrogenLock:
    """Blocking acquire of HYDROGEN's OWN cron lockfile — its own wrapper
    takes this non-blocking (skip-if-busy) every 15 min; we wait briefly for
    it instead of skipping, since a rotation decision is hourly and can
    afford a short wait. Prevents this module and HYDROGEN's real cron tick
    from touching the account at the same instant."""

    def __enter__(self):
        HYDROGEN_LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
        self._fh = open(HYDROGEN_LOCK_PATH, "w")
        fcntl.flock(self._fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        fcntl.flock(self._fh, fcntl.LOCK_UN)
        self._fh.close()


def is_neutron_blocked(now: datetime) -> tuple[bool, dict]:
    """NEUTRON+ blocked = flat AND its own full entry gate fails. Reuses the
    exact evaluate_entry_gates() NEUTRON+'s live cron itself calls — single
    source of truth, and it has no order-placement side effects so this is
    safe to call every hour with zero risk of accidentally entering."""
    if neutron_state_file_has_open_cycle():
        return False, {"reason": "neutron_has_open_position"}
    today = now.date()
    closes = neutron_closes()
    result = neutron.evaluate_entry_gates("NIFTY", closes, today, now)
    return result["action"] != "ELIGIBLE", result


def neutron_state_file_has_open_cycle() -> bool:
    # 2026-09-02: NEUTRON's state file moved from antariksh/data/neutron
    # (this file's own BASE) to projects/neutron/data/neutron, renamed
    # monthly_ic_pilot_orbiter_nifty_* -> monthly_neutron_nifty_* --
    # "orbiter" was leftover naming from a defunct, unrelated project, and
    # antariksh isn't NEUTRON's own repo. See docs/neutron_oop_refactor.md.
    neutron_base = Path("/home/trading_ceo/projects/neutron")
    path = neutron_base / "data" / "neutron" / (
        "monthly_neutron_nifty_live_state.json" if neutron.LIVE_ENABLED
        else "monthly_neutron_nifty_state.json"
    )
    if not path.exists():
        return False
    raw = path.read_text()
    if not raw.strip():
        return False
    return json.loads(raw) is not None


def is_atom_too_volatile(today: date) -> tuple[bool, dict]:
    """Reuses ATOM's own Gate 1 (atom.orbiter.gate1_regime, centralized
    2026-07-19 — the SAME shared core imported by NEUTRON+/HYDROGEN+, not a
    hand-ported drift risk). "Too volatile" = Gate 1 currently blocks (ADX
    above ceiling, or CPR narrow). Deliberate scope boundary: this does NOT
    replicate ATOM's full FSM (phase1.decide's regime/confidence classifier,
    tiger override) — modeling that correctly outside ATOM's own process is
    a much bigger undertaking. Gate 1 alone is ATOM's own official, shared,
    volatility-shaped regime check — a defensible proxy, not a claim that
    this predicts ATOM's literal next trade."""
    row = _read_enriched_row("NIFTY", today)
    if row is None:
        return True, {"reason": "no_enriched_data"}  # fail closed: no data -> don't touch ATOM
    g1 = gate1_regime(row)
    return not g1.passed, {"gate1_passed": g1.passed, "reason": g1.reason}


def is_hydrogen_unblocked(now: datetime) -> tuple[bool, dict]:
    """HYDROGEN+'s own full entry gate, same evaluate_entry_gates() its live
    cron uses. Independent of whether HYDROGEN already has its own real
    position open — that position and this rotation's extra structure never
    interact."""
    today = now.date()
    closes = hydrogen.combined_daily_closes()
    result = hydrogen.evaluate_entry_gates("NIFTY", closes, today, now)
    return result["action"] == "ELIGIBLE", result


# ---- ATOM leg: ceiling transfer only, no order placement here -----------------


def _rotate_into_atom(amount: float, now: datetime, state: dict):
    state.update({
        "active": True,
        "target_tier": "T1_ATOM",
        "amount_inr": amount,
        "opened_at": state.get("opened_at") or now.isoformat(),
        "last_decision_ts": now.isoformat(),
    })
    _save_state(state)
    nucleus.run_once()  # force immediate recompute, don't wait for NUCLEUS's own next 15-min tick
    _log_ledger({"action": "ROTATE_IN", "target": "ATOM", "amount_inr": amount})


def _retract_from_atom(now: datetime, state: dict):
    _save_state({"active": False, "target_tier": None, "amount_inr": None,
                 "opened_at": None, "last_decision_ts": now.isoformat()})
    nucleus.run_once()
    _log_ledger({"action": "ROTATE_OUT", "target": "ATOM"})


# ---- HYDROGEN leg: real order placement, loss-guarded unwind -----------------


def _rotate_into_hydrogen(now: datetime, state: dict) -> bool:
    today = now.date()
    with _HydrogenLock():
        closes = hydrogen.combined_daily_closes()
        # Safe process-local rebind — nucleus_rotation.py runs as its own
        # cron process, never shared memory with HYDROGEN's real 15-min
        # cron. NUCLEUS_TIER override makes _try_enter's internal ceiling
        # check use T4_NEUTRON's idle ceiling as the budget, not HYDROGEN's
        # own T3_HYDROGEN ceiling — this is NEUTRON's idle capacity being
        # used, not a second draw on HYDROGEN's own budget.
        hydrogen.NUCLEUS_TIER = "T4_NEUTRON"
        hydrogen.STATE = _read_hydrogen_extra_cycle
        hydrogen.SAVE = _save_hydrogen_extra_cycle
        hydrogen.LOG = _log_hydrogen_extra

        result = hydrogen._try_enter("NIFTY", closes, today, now)
        _log_ledger({"action": "ROTATE_IN_ATTEMPT", "target": "HYDROGEN", "result_action": result.get("action")})
        if result.get("action") != ENTER:
            return False
        hydrogen.SAVE(result["cycle"])

    state.update({
        "active": True,
        "target_tier": "T3_HYDROGEN_EXTRA",
        "amount_inr": None,
        "opened_at": state.get("opened_at") or now.isoformat(),
        "last_decision_ts": now.isoformat(),
    })
    _save_state(state)
    _log_ledger({"action": "ROTATE_IN", "target": "HYDROGEN", "cycle": result["cycle"]})
    return True


def _extra_structure_net_pnl(cycle: dict, closes, today: date) -> float | None:
    """Sum (entry_credit - current_close_cost) across whichever sides are
    open, via hydrogen._price_side — the SAME real-quote-with-BS-fallback
    pricing HYDROGEN's own _mark_open uses, not a re-derived/possibly-
    inconsistent calculation."""
    expiry = date.fromisoformat(cycle["expiry"])
    T = max((expiry - today).days / 365, 0)
    S = float(closes[closes.index <= today].iloc[-1])
    lot_size = cycle.get("lot_size", hydrogen.INSTRUMENT_PARAMS["NIFTY"]["lot"])
    total = 0.0
    any_side = False
    for side_name in ("put", "call"):
        side = cycle.get(side_name)
        if side is None:
            continue
        any_side = True
        value, _pricing_source, _leg_prices = hydrogen._price_side(side, S, T)
        total += (side["entry_credit"] - value) * lot_size
    return total if any_side else None


def _rotate_out_of_hydrogen(now: datetime, state: dict) -> bool:
    today = now.date()
    with _HydrogenLock():
        cycle = _read_hydrogen_extra_cycle()
        if cycle is None:
            # Already closed by its own SL/PT since last check — just clear rotation state.
            _save_state({"active": False, "target_tier": None, "amount_inr": None,
                         "opened_at": None, "last_decision_ts": now.isoformat()})
            _log_ledger({"action": "ROTATE_OUT", "target": "HYDROGEN", "reason": "already_flat"})
            return True

        closes = hydrogen.combined_daily_closes()
        pnl = _extra_structure_net_pnl(cycle, closes, today)
        if pnl is None or pnl < 0:
            _log_ledger({"action": "ROTATE_OUT_SKIPPED", "target": "HYDROGEN",
                         "reason": "underwater_or_unpriceable", "pnl": pnl})
            return False  # loss-guard: ride to its own SL/PT, retry next hour

        hydrogen.NUCLEUS_TIER = "T4_NEUTRON"
        hydrogen.STATE = _read_hydrogen_extra_cycle
        hydrogen.SAVE = _save_hydrogen_extra_cycle
        hydrogen.LOG = _log_hydrogen_extra

        api = hydrogen.get_broker_session(hydrogen.BROKER)
        if api is None:
            _log_ledger({"action": "ROTATE_OUT_SKIPPED", "target": "HYDROGEN", "reason": "no_broker_session"})
            return False

        expiry = date.fromisoformat(cycle["expiry"])
        T = max((expiry - today).days / 365, 0)
        S = float(closes[closes.index <= today].iloc[-1])
        qty = cycle.get("lot_size", hydrogen.INSTRUMENT_PARAMS["NIFTY"]["lot"]) * hydrogen.MAX_LOTS
        for side_name in ("put", "call"):
            side = cycle.get(side_name)
            if side is None:
                continue
            _value, _pricing_source, leg_prices = hydrogen._price_side(side, S, T)
            hydrogen._exit_credit_spread_live(api, side, qty, leg_prices, remarks_prefix="NUCLEUS_ROTATION_EXIT")

        _save_hydrogen_extra_cycle(None)

    _save_state({"active": False, "target_tier": None, "amount_inr": None,
                 "opened_at": None, "last_decision_ts": now.isoformat()})
    _log_ledger({"action": "ROTATE_OUT", "target": "HYDROGEN", "pnl": pnl})
    return True


# ---- main orchestrator ---------------------------------------------------------


def route_margin(now: datetime | None = None) -> dict:
    now = now or datetime.now()
    state = _load_state()

    blocked, neutron_detail = is_neutron_blocked(now)

    if not blocked:
        if not state.get("active"):
            return {"action": "NEUTRON_ELIGIBLE_NO_ROTATION_ACTIVE"}
        if _cooldown_active(state, now):
            return {"action": "HOLD_COOLDOWN", "state": state}
        if state["target_tier"] == "T1_ATOM":
            _retract_from_atom(now, state)
            return {"action": "REVERSED_ATOM"}
        if state["target_tier"] == "T3_HYDROGEN_EXTRA":
            closed = _rotate_out_of_hydrogen(now, state)
            return {"action": "REVERSED_HYDROGEN" if closed else "REVERSE_SKIPPED_LOSS_GUARD"}
        return {"action": "UNKNOWN_ROTATION_TARGET", "state": state}

    # NEUTRON blocked
    if state.get("active"):
        return {"action": "ROTATION_ALREADY_ACTIVE", "target": state.get("target_tier")}
    if _cooldown_active(state, now):
        return {"action": "HOLD_COOLDOWN", "state": state}

    neutron_ceiling, ceiling_reason = neutron.nucleus_ceiling("T4_NEUTRON")
    if not neutron_ceiling or neutron_ceiling <= 0:
        return {"action": "SKIP_NO_IDLE_MARGIN", "reason": ceiling_reason}

    too_volatile, atom_detail = is_atom_too_volatile(now.date())
    if not too_volatile:
        _rotate_into_atom(neutron_ceiling, now, state)
        return {"action": "ROTATED_TO_ATOM", "amount_inr": neutron_ceiling}

    unblocked, hydrogen_detail = is_hydrogen_unblocked(now)
    if unblocked:
        opened = _rotate_into_hydrogen(now, state)
        return {"action": "ROTATED_TO_HYDROGEN" if opened else "HYDROGEN_ENTRY_ATTEMPT_FAILED",
                "detail": hydrogen_detail if not opened else None}

    return {"action": "IDLE_BOTH_BLOCKED", "atom": atom_detail, "hydrogen": hydrogen_detail}


if __name__ == "__main__":
    result = route_margin()
    _log_ledger({"action": "TICK_RESULT", **result})
    print(json.dumps(result, indent=2, default=str))
