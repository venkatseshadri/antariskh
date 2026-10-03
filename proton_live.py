"""PROTON — live real-money order placement, dual-index alternation
(Board-gated, DRY_RUN by default).

Schedule (explicit user direction, 2026-07-15 — flagged with backtest
evidence before building; SENSEX-Tuesday tests negative under every strike
method checked, see sensex_weekly_ic_backtest.py / strike_selection_compare.py
history — proceeding anyway per Board decision):
  - Entry trigger is the OTHER index's REAL RESOLVED expiry date (holiday-aware,
    via config.token_resolver.resolve_weekly_expiry), not a hardcoded weekday
    string — a holiday shifts an index's actual expiry off its normal day
    (see latest_changes_deepseek.md), and a fixed "Thu"/"Tue" check would
    silently miss that shift.
  - SENSEX enters when NIFTY's resolved expiry == today, near EOD (~15:20+)
  - NIFTY enters when SENSEX's resolved expiry == today, near EOD (~15:20+)
  - Only one position open at a time (same FSM-gate pattern as ATOM/paper PROTON)
  - Strikes are delta-selected (0.25 NIFTY, 0.20 SENSEX — both back-tested to
    beat the original 1SD method after honest costs), not the 1SD method the
    paper pilots (monthly_ic_pilot.py / weekly_ic_pilot.py) still use.

Broker (2026-07-15 revision): Shoonya, NOT Flattrade. Original build used
Flattrade to preserve capital/risk isolation from ATOM. Reconsidered — the
strongest argument for Flattrade (avoiding WS/session contention with
Penguin) doesn't actually hold, since ATOM's own broker_session.py already
proves stateless REST calls against the SAME token don't interfere with
Penguin's WS session. Flattrade's real weakness: order placement through it
has NEVER been tested in this codebase (SCENARIO_COVERAGE_AND_GAPS_ANALYSIS.md
marks the Shoonya->Flattrade order-fallback test "NOTEST"; NEUTRON/PROTON only
ever called get_quotes() on it). Shoonya's order placement IS proven — ATOM's
2026-07-13 live canary test placed real orders through it. User's explicit
call: switch to Shoonya, accept the shared-account risk, mitigate via a real
margin check (see check_account_margin()) rather than a separate untested
broker. The actual remaining risk isn't API contention, it's ATOM and
HYDROGEN drawing on the same margin pool with neither aware of the other's
open positions — check_account_margin() queries real broker-reported free
margin before every entry, which reflects whatever ATOM has already deployed
(account-level, not position-level — doesn't require parsing ATOM's specific
state, just refuses to enter if the account itself is margin-tight).

Replicates ATOM's live order architecture otherwise unchanged: NRML product
type (no EOD close), hedge-first sequential entry, shorts-first exit, no
auto-unwind on partial fill, local JSON state PLUS a real api.get_positions()
cross-check before any entry, DRY_RUN unless PROTON_LIVE_TRADING=YES_REAL_MONEY,
MAX_LOTS=1 hard cap.

Decomposed into proton/live/{models,order_dispatch,state_manager,market_data,
session_manager,core_trader,orbiter_trader}.py — this file is a thin,
backward-compatible facade re-exporting all public and private names the
original monolith defined, so existing imports (`import proton_live as pl`,
`from proton_live import X`) keep working unchanged.
"""

from __future__ import annotations
import sys
import os

projects_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if projects_dir not in sys.path:
    sys.path.insert(0, projects_dir)

from proton.live.models import *
from proton.live.order_dispatch import *
from proton.live.state_manager import *
from proton.live.market_data import *
from proton.live.session_manager import *
from proton.live.orbiter_trader import *
from proton.live.core_trader import *


if __name__ == "__main__":
    import json

    result = run_live_once(use_orbiter=True)
    print(json.dumps(result, indent=2, default=str))
    if not LIVE_ENABLED:
        print(
            "\n[DRY_RUN] set PROTON_LIVE_TRADING=YES_REAL_MONEY to place real orders.",
            file=sys.stderr,
        )
