import sys
import copy
from datetime import datetime
import sqlite3

sys.path.insert(0, "/home/trading_ceo/projects/atom/src")
from atom.penguin import PenguinReader
from atom import phase1

# Configure fast SQLite reads
db_path = "/home/trading_ceo/projects/varaha/data/capture_nifty.sqlite"
reader = PenguinReader(db_path)
snaps = [s for s in reader.historical_snapshots("2026-06-05T00:00:00", "2026-09-11T23:59:59") if s.ts[11:16] > "09:30"]

import functools
@functools.lru_cache(maxsize=None)
def fast_lookup(expiry, strike, option_type, ts, index):
    return reader.latest_price_for_asof(expiry, strike, option_type, ts, index)

class CacheReader:
    def latest_price_for(self, expiry, strike, option_type, index="NIFTY"):
        return fast_lookup(expiry, strike, option_type, self.as_of_ts, index)

asof_reader = CacheReader()

def run_sim(name):
    fsm_state = "FLAT"
    open_position = None
    trades = []
    
    for snap in snaps:
        asof_reader.as_of_ts = snap.ts
        if fsm_state == "SINGLE_SPREAD" and open_position is not None:
            ec = phase1.orbiter_check_exit(open_position, asof_reader, snap, levels_state=None)
            if ec.triggered:
                open_position.update(exit_ts=snap.ts, exit_reason=ec.reason, realized_pnl=ec.current_pnl)
                trades.append(copy.deepcopy(open_position))
                open_position, fsm_state = None, "FLAT"
                continue
                
        new_state, decision, order = phase1.cycle(fsm_state, snap, im=None)
        fsm_state = new_state
        if order is not None:
            open_position = {
                "ts": snap.ts, "structure": order.structure, "net_credit": order.net_credit,
                "max_loss": order.max_loss, "lot": order.lot, "legs": order.legs,
                "expiry": order.expiry, "index": order.index, "exit_ts": None,
                "exit_reason": None, "realized_pnl": None
            }
    
    # ensure flat at end
    if open_position is not None:
        ec = phase1.orbiter_check_exit(open_position, asof_reader, snaps[-1], levels_state=None)
        if hasattr(ec, 'current_pnl') and ec.current_pnl is not None:
            open_position.update(exit_ts=snaps[-1].ts, exit_reason="EOD", realized_pnl=ec.current_pnl)
            trades.append(copy.deepcopy(open_position))

    print_res(trades, name)
    return trades

def print_res(trades, name):
    realized = [t['realized_pnl'] for t in trades if t.get('realized_pnl') is not None]
    if not realized: 
        print(f"| {name:30} |      0 |            0 |    0.0% | 0.00 |      0 |")
        return
    wins = len([x for x in realized if x >= 0])
    pnl = sum(realized)
    win_rate = (wins/len(realized))*100
    avg = pnl / len(realized)
    gross_win = sum([x for x in realized if x > 0])
    gross_loss = sum([abs(x) for x in realized if x < 0])
    pf = gross_win / gross_loss if gross_loss > 0 else 999.0
    print(f"| {name:30} | {len(realized):>6} | {pnl:>12,.0f} | {win_rate:>6.1f}% | {pf:>4.2f} | {avg:>6.0f} |")

print("-" * 85)
print(f"| {'System Architecture':30} | {'Trades':>6} | {'Total PnL':>12} | {'Win %':>7} | {'PF':>4} | {'Avg':>6} |")
print("-" * 85)

# 3. Enhanced Atom
run_sim("Enhanced Atom (Core-4 + ORB+ADX)")

# 2. Restore phase1 back to Atom++
old_vwap = """    orb_h = _f(ind.get("open_range_high"))
    orb_l = _f(ind.get("open_range_low"))

    # RULE 2: Override lagging EMA if we have pure fast intraday auction breakout vs VWAP
    if orb_h and spot > orb_h and spot > vwap:
        return 1
    if orb_l and spot < orb_l and spot < vwap:
        return -1

    if spot > vwap and spot > ema and ema > vwap:
        return 1
    if spot < vwap and spot < ema and ema < vwap:
        return -1
    return 0"""
rev_vwap = """    if spot > vwap and spot > ema and ema > vwap:
        return 1
    if spot < vwap and spot < ema and ema < vwap:
        return -1
    return 0"""

old_class = """    tied = [k for k, v in probs.items() if v == best]
    winner = tied[0] if len(tied) == 1 else "SIDEWAYS"
    
    # RULES 1 & 3: Breakout / ADX Override -- prevent Condor entries in runaway trend
    orb_h = _f(ind.get("open_range_high"))
    orb_l = _f(ind.get("open_range_low"))
    spot = _f(ind.get("spot"))
    adx_val = _f(ind.get("adx")) or 0.0

    if winner == "SIDEWAYS":
        # If massive trending momentum OR broke out of morning range, ban Condor
        if adx_val > 25:
             vwap = _f(ind.get("vwap"))
             if spot and vwap:
                 winner = "UP" if spot > vwap else "DOWN"
                 probs[winner] = 0.99
        elif orb_h and spot and spot > orb_h:
             winner = "UP"
             probs[winner] = 0.99
        elif orb_l and spot and spot < orb_l:
             winner = "DOWN"
             probs[winner] = 0.99
             
    conf = round(probs[winner], 2)
    return label_map[winner], conf, probs, votes"""
rev_class = """    tied = [k for k, v in probs.items() if v == best]
    # exact tie (most commonly UP==DOWN on an even bull/bear split) has no honest
    # winner — default to SIDEWAYS rather than silently picking UP via dict order
    winner = tied[0] if len(tied) == 1 else "SIDEWAYS"
    return label_map[winner], round(probs[winner], 2), probs, votes"""

with open("/home/trading_ceo/projects/atom/src/atom/phase1.py", "r") as f: text = f.read()
text2 = text.replace(old_vwap, rev_vwap).replace(old_class, rev_class)
with open("/home/trading_ceo/projects/atom/src/atom/phase1.py", "w") as f: f.write(text2)

# reload the module completely
import importlib
importlib.reload(phase1)
run_sim("Atom++ (Core-4 Intraday, No ORB)")

# 1. Legacy
import atom.config
cfg2 = dict(atom.config.DEFAULTS)
cfg2["indicator.vwap_ema.enabled"] = False
cfg2["indicator.orb.enabled"] = False
cfg2["indicator.supertrend.enabled"] = True
cfg2["indicator.structure.enabled"] = True
phase1.configure(cfg2)
run_sim("Legacy (7-family, Sideways IC)")
print("-" * 85)

# Restore string so git isn't dirty
with open("/home/trading_ceo/projects/atom/src/atom/phase1.py", "w") as f: f.write(text)

