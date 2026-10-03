#!/bin/bash
# ONE-TIME job, 2026-08-07. Places the resting SL that failed pre-market
# (07:48 REJECTED — F&O session not open yet) on NEUTRON+ NIFTY's call
# short leg (NIFTY25AUG26C25300), after real market open. Self-deletes
# from `at` queue by nature (at jobs run once). Takes the SAME flock as
# the regular 15-min cron tick to avoid a concurrent-write race on state.
set -e
PROJECT_DIR="/home/trading_ceo/projects/antariksh"
LOCK_FILE="$PROJECT_DIR/locks/monthly_ic_pilot_orbiter_nifty.lock"
LOG_FILE="$PROJECT_DIR/logs/neutron/one_time_place_sl_20260807.log"
mkdir -p "$(dirname "$LOCK_FILE")" "$(dirname "$LOG_FILE")"

exec {LOCK_FD}>"$LOCK_FILE"
flock -w 60 "$LOCK_FD" || { echo "$(date '+%F %T') could not get lock in 60s, aborting" >> "$LOG_FILE"; exit 1; }

cd "$PROJECT_DIR"
export NEUTRON_LIVE_TRADING=YES_REAL_MONEY
export NEUTRON_BROKER=SHOONYA

/usr/bin/python3 - >> "$LOG_FILE" 2>&1 <<'PYEOF'
import json, sys
from datetime import datetime
sys.path.insert(0, '.')
from monthly_ic_pilot_orbiter import get_broker_session, BROKER, _replace_resting_sl_live

print(f"----- {datetime.now()} -----")
state_path = 'data/neutron/monthly_ic_pilot_orbiter_nifty_live_state.json'
state = json.loads(open(state_path).read())

if 'stranded_legs' in state:
    print("state is stranded again (regular tick must have re-halted it) — not touching, needs human")
    sys.exit(1)

side = state.get('call')
if side is None:
    print("no call side in state (position was closed/rolled since this was scheduled) — nothing to do")
    sys.exit(0)

if side.get('sl_order_ids', {}).get('short'):
    print(f"sl_order_ids already set ({side['sl_order_ids']}) — regular tick must have re-armed it already, nothing to do")
    sys.exit(0)

qty = state['lot_size']
short_tsym = side['legs']['short']['tsym']
hedge_tsym = side['legs']['hedge']['tsym']

api = get_broker_session(BROKER)
positions = api.get_positions() or []
by_tsym = {p['tsym']: int(float(p['netqty'])) for p in positions}
short_qty = by_tsym.get(short_tsym)
hedge_qty = by_tsym.get(hedge_tsym)
print(f"broker position check: short={short_qty} hedge={hedge_qty} (expect {-qty}/{qty})")

if short_qty != -qty or hedge_qty != qty:
    print("position mismatch — NOT placing SL, needs human review")
    sys.exit(1)

result = _replace_resting_sl_live(api, side, qty, side['dynamic_sl'], remarks_prefix='NEUTRON_NIFTY_RECONCILE_0807')
print(json.dumps(result, indent=2, default=str))

if result['replace']['ok']:
    state['call'] = side
    open(state_path, 'w').write(json.dumps(state, indent=2, default=str))
    print("SUCCESS: state updated with new sl_order_ids")
else:
    print("FAILED: SL placement rejected again — needs human")
    sys.exit(1)
PYEOF
STATUS=$?

MSG_FILE="$PROJECT_DIR/logs/neutron/one_time_place_sl_20260807.log"
TAIL=$(tail -15 "$MSG_FILE")
if [ "$STATUS" -eq 0 ]; then
    /usr/bin/python3 /home/trading_ceo/projects/atom/notify.py "NEUTRON+ NIFTY: post-open resting SL placement ran.
$TAIL"
else
    /usr/bin/python3 /home/trading_ceo/projects/atom/notify.py "🔴 NEUTRON+ NIFTY: post-open resting SL placement FAILED/needs review.
$TAIL"
fi
exit "$STATUS"
