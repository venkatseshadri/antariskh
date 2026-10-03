"""One-shot: close PROTON+'s stranded position at market open 2026-08-20, per
explicit user instruction (chat) -- both the fully-hedged PUT spread AND the
naked CALL hedge, so PROTON+ ends fully flat rather than left one-sided
(PUT-only, no CE short to complete the iron condor).

Reuses proton_live.py's OWN real primitives, unchanged:
  - _full_close_side() for the PUT side (short+hedge both real, cancel
    resting SL, buy back short, sell hedge)
  - _unwind_partial_side() for the CALL side (only the hedge leg is real,
    the short was REJECTED -- closes just the hedge, never touches the
    non-existent short)

Both primitives were built and unit-tested the same night this incident
happened (tests/test_proton_partial_fill_unwind.py) -- this is the first
time they run for real, closing a real position, not a fresh test.

Safety gates:
  - Refuses to run before fo_market_is_open() -- NSE F&O has NO pre-open
    session (unlike equity's 09:00-09:08), and there's a REAL documented
    incident (monthly_ic_pilot.py's fo_market_is_open docstring,
    2026-08-04) of an order appearing to succeed (REST accept, fake
    order number) but silently failing at the exchange when placed before
    9:15 -- state got marked "complete" when nothing was actually real.
    Never risk repeating that here.
  - Refuses to run if the real state file's stranded_legs doesn't EXACTLY
    match the known incident (same tsyms) -- never blindly closes whatever
    happens to be in the file if something changed since this was written.
  - After both closes report "complete", re-fetches real get_positions()
    and verifies netqty==0 for all 3 tsyms before clearing the halt state
    -- doesn't trust the stage="complete" report alone, given the exact
    silent-failure mode documented above.

After verified-flat, clears stranded_legs from PROTON+'s real state file
so it returns to normal (flat, eligible for its own future entry gates) --
does NOT touch the crontab or disable PROTON+ going forward; that's a
separate decision if wanted.
"""
import json
import sys
import time as time_mod
from datetime import datetime

import proton_live as pl
from neutron.archive.monthly_ic_pilot import fo_market_is_open

EXPECTED_PUT_SHORT_TSYM = "NIFTY25AUG26P23950"
EXPECTED_PUT_HEDGE_TSYM = "NIFTY25AUG26P23900"
EXPECTED_CALL_HEDGE_TSYM = "NIFTY25AUG26C24250"


def _real_netqty(api, tsym: str) -> int | None:
    positions = api.get_positions() or []
    by_tsym = {p["tsym"]: int(float(p["netqty"])) for p in positions}
    return by_tsym.get(tsym)


def main():
    now = datetime.now()
    if not fo_market_is_open(now):
        print(f"REFUSING: market not open yet (fo_market_is_open()==False at {now.isoformat()}).")
        return 1

    state = json.loads(pl.STATE_PATH.read_text())
    stranded = state.get("stranded_legs")
    if not stranded:
        print("No stranded_legs in real state -- nothing to close. Exiting without action.")
        return 1

    cycle = stranded["cycle"]
    put_side = cycle["put"]
    call_side = cycle["call"]

    put_short_tsym = put_side["legs"]["short"]["tsym"]
    put_hedge_tsym = put_side["legs"]["hedge"]["tsym"]
    call_hedge_tsym = call_side["legs"]["hedge"]["tsym"]

    if (put_short_tsym, put_hedge_tsym, call_hedge_tsym) != (
        EXPECTED_PUT_SHORT_TSYM, EXPECTED_PUT_HEDGE_TSYM, EXPECTED_CALL_HEDGE_TSYM,
    ):
        print("REFUSING: real state's stranded_legs doesn't match the expected known incident.")
        print(f"  got: put_short={put_short_tsym} put_hedge={put_hedge_tsym} call_hedge={call_hedge_tsym}")
        print("Something changed since this script was written -- not closing blindly.")
        return 1

    api = pl._shoonya_session()
    if api is None:
        print("REFUSING: no broker session.")
        return 1

    qty = cycle["qty"]

    print(f"Closing PUT side (short {put_short_tsym}, hedge {put_hedge_tsym}, qty {qty})...")
    put_result = pl._full_close_side(api, put_side, qty)
    print(json.dumps(put_result, indent=2, default=str))

    print(f"\nClosing stranded CALL hedge only ({call_hedge_tsym}, qty {qty})...")
    call_orders = stranded["orders"]  # real entry-attempt orders: hedge OK, short REJECTED
    call_result = pl._unwind_partial_side(api, call_side, qty, call_orders)
    print(json.dumps(call_result, indent=2, default=str))

    put_ok = put_result.get("stage") == "complete"
    call_ok = call_result is None or call_result.get("stage") == "complete"

    if not (put_ok and call_ok):
        print(f"\nAt least one close FAILED at the order stage -- state NOT cleared, still halted.")
        print(f"put_ok={put_ok} call_ok={call_ok}")
        return 1

    # Don't trust "complete" alone -- verify against real broker positions,
    # same silent-failure class this script guards against on entry.
    print("\nOrder stage reports complete -- verifying real positions...")
    time_mod.sleep(3)  # brief settle before re-querying
    residual = {}
    for tsym in (put_short_tsym, put_hedge_tsym, call_hedge_tsym):
        qty_now = _real_netqty(api, tsym)
        residual[tsym] = qty_now
        print(f"  {tsym}: netqty={qty_now}")

    if any(v not in (0, None) for v in residual.values()):
        print("\nVERIFICATION FAILED -- at least one leg still shows non-zero real position.")
        print("stranded_legs NOT cleared. Manual check required before trusting this is flat.")
        return 1

    state["stranded_legs"] = None
    state["open_position"] = None
    state["orbiter_position"] = None
    pl.STATE_PATH.write_text(json.dumps(state, indent=2, default=str))
    print("\nVerified flat on all 3 legs. stranded_legs cleared -- PROTON+ is flat, halt lifted.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
