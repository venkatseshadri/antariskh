import os
import json
import datetime

path = "/home/trading_ceo/projects/neutron/data/neutron/monthly_neutron_nifty_live_state.json"
path_hydro = "/home/trading_ceo/projects/antariksh/data/hydrogen/hydrogen_ic_pilot_orbiter_nifty_live_state.json"

if os.path.exists(path_hydro):
    os.remove(path_hydro)
    print("Deleted obsolete hydrogen state.")

state = {
  "instrument": "NIFTY",
  "entry_date": "2026-09-08",
  "entry_ts": "2026-09-08T12:15:07.385437",
  "expiry": "2026-09-29",
  "structure": "bear_call_spread",
  "phase": "DIRECTIONAL_ANCHOR",
  "spot_entry": 23649.7,
  "lot_size": 65,
  "put": None,
  "call": {
    "instrument": "NIFTY",
    "short_k": 24200,
    "hedge_k": 24400,
    "opt_type": "CE",
    "legs": {
      "short": {
        "exchange": "NFO",
        "token": "74068",
        "tsym": "NIFTY29SEP26C24200",
        "strike": 24200,
        "opt_type": "CE"
      },
      "hedge": {
        "exchange": "NFO",
        "token": "74114",
        "tsym": "NIFTY29SEP26C24400",
        "strike": 24400,
        "opt_type": "CE"
      }
    },
    "sigma": 0.0, # dummy 
    "entry_credit": 69.50 - 38.90,
    "entry_short_ltp": 69.50,
    "dynamic_sl": 69.50 * 1.5, # default rough start to allow trail
    "pricing_source": "real",
    "entry_leg_prices": {
      "short": 69.50,
      "hedge": 38.90
    },
    "sl_order_ids": {}
  }
}

os.makedirs(os.path.dirname(path), exist_ok=True)
with open(path, "w") as f:
    json.dump(state, f, indent=2)

print("Reconstructed neutron state.")
