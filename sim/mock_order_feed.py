"""PORCUPINE mock order-update feed — sibling to sim/mock_feed.py.

mock_feed.py replays market TICKS (bars, option prices) into Redis for the
consumer/enricher pipeline. This replays ORDER-UPDATE events (fills, SL
fires, hedge closes) on a scripted timeline, driving the REAL
feed._write_order_update — the exact function Shoonya's order_update_callback
calls in production — so the WHOLE reactive chain (tracked_sl_registry ->
dispatch -> tier handler -> state write-back) runs on real, unmodified code,
just fed synthetic events instead of a live broker WS.

This is the piece PORCUPINE's existing mock_feed.py never had (checked
2026-08-08): it only ever simulated the market-tick side. Order-update
simulation didn't exist until this file.

Script format — a list of events, each fired once the simulated clock
reaches `minute` (minutes since `--start-time`, matching how a trader
thinks about "the SL fired around the 37th minute of the session", not an
absolute timestamp):

    [
      {"minute": 37, "norenordno": "SL1", "tsym": "NIFTY25AUG26C25300",
       "status": "COMPLETE", "reporttype": "Fill"},
      {"minute": 51, "norenordno": "HCLOSE1", "tsym": "NIFTY25AUG26C25400",
       "status": "COMPLETE", "reporttype": "Fill"}
    ]

Usage (from antariksh root):
    SIM_MODE=1 SIM_ROOT=... python3 -m sim.mock_order_feed \\
        --script scenario.json --start-time 09:15 --speed 60
        # speed=60 -> 1 simulated minute per 1 real second; use a huge
        # number (or --instant) for tests that don't want to sleep at all.

Programmatic API (what tests actually use — see
tests/test_orbiter_e2e_ws_flow.py): `run_order_script(events, on_event=...)`
drives the schedule directly, no subprocess, no real sleep needed unless
you want one.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@dataclass
class OrderEvent:
    minute: int
    norenordno: str
    tsym: str
    status: str = "COMPLETE"
    reporttype: str = "Fill"
    exch: str = "NFO"
    trantype: str | None = None
    qty: int | None = None
    prc: float | None = None
    label: str = ""  # free-text, shows up in logs/assertions only

    def to_msg(self) -> dict:
        return {
            "norenordno": self.norenordno, "tsym": self.tsym, "status": self.status,
            "reporttype": self.reporttype, "exch": self.exch, "trantype": self.trantype,
            "qty": self.qty, "prc": self.prc,
        }


def load_script(path: str) -> list[OrderEvent]:
    raw = json.loads(Path(path).read_text())
    return [OrderEvent(**e) for e in raw]


def run_order_script(
    events: list[OrderEvent],
    on_event=None,
    start_time: datetime | None = None,
    speed: float | None = None,
) -> list[dict]:
    """Fires each event's `to_msg()` in minute order, once the simulated
    clock reaches it. `on_event` defaults to feed.py's REAL
    `_write_order_update` (imported lazily so this module has no hard
    dependency on feed.py's own broker-session machinery at import time) —
    the same function a real Shoonya order_update_callback message hits.

    `speed` (simulated-minutes-per-real-second) sleeps between events if
    given; None (the default) fires the whole script instantly — what
    every test in this repo actually wants, since the assertions are about
    ORDER, not wall-clock realism. A CLI-driven manual demo would pass
    something like --speed 60 to watch it unfold in real time instead.

    Returns the list of msg dicts fired, in the order they fired — the
    scenario's own record of what happened, independent of whatever
    on_event's side effects were (useful for asserting "did event N even
    get to run" without needing on_event's return value)."""
    if on_event is None:
        import feed
        on_event = feed._write_order_update

    fired = []
    prev_minute = 0
    for ev in sorted(events, key=lambda e: e.minute):
        if speed:
            wait_minutes = ev.minute - prev_minute
            time.sleep(max(0.0, wait_minutes / speed * 60.0))
            prev_minute = ev.minute
        msg = ev.to_msg()
        on_event(msg)
        fired.append(msg)
    return fired


def main():
    p = argparse.ArgumentParser(description="PORCUPINE mock order-update feed")
    p.add_argument("--script", required=True, help="JSON file: list of order events")
    p.add_argument("--start-time", default="09:15", help="HH:MM, for --speed real-time playback only")
    p.add_argument("--speed", type=float, default=None,
                   help="simulated-minutes-per-real-second; omit to fire instantly")
    a = p.parse_args()

    from sim.sim_env import sim_active
    if not sim_active():
        raise SystemExit("REFUSING: SIM_MODE!=1 — mock_order_feed only drives the test stack.")

    events = load_script(a.script)
    print(f"[mock_order_feed] {len(events)} scripted order events, speed={a.speed or 'instant'}")
    fired = run_order_script(events, speed=a.speed)
    for msg in fired:
        print(f"[mock_order_feed] fired: {msg}")
    print(f"[mock_order_feed] done — {len(fired)} events fired")


if __name__ == "__main__":
    main()
