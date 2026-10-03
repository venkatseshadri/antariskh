import sys
import json
import os
import glob
from datetime import datetime

# Path setup
sys.path.insert(0, "/usr/local/lib/python3.12/dist-packages")
sys.path.insert(0, "/home/trading_ceo/projects")

from elements.broker_session import get_broker_session

def get_token_from_master(exchange: str, target_tsym: str) -> str:
    master_path = f"/home/trading_ceo/projects/antariksh/data/masters/{exchange}_symbols.txt"
    try:
        with open(master_path, "r") as f:
            for line in f:
                parts = line.strip().split(',')
                if len(parts) > 4 and parts[4] == target_tsym:
                    return parts[1]
    except FileNotFoundError:
        pass
    raise ValueError(f"Token not found for {target_tsym} in {exchange} master.")

def load_all_managed_tsyms() -> set:
    """Parses all active state files to build a whitelist of what we SHOULD own."""
    owned = set()
    
    # 1. Hydrogen
    h_path = '/home/trading_ceo/projects/antariksh/data/hydrogen/hydrogen_ic_pilot_orbiter_nifty_live_state.json'
    if os.path.exists(h_path):
        with open(h_path) as f:
            st = json.load(f)
            if st:
                cyc = st.get('stranded_legs', {}).get('cycle', st)
                for side in ('call', 'put'):
                    if cyc.get(side):
                        owned.add(cyc[side]['legs']['short']['tsym'])
                        owned.add(cyc[side]['legs']['hedge']['tsym'])

    # 2. Neutron
    n_path = '/home/trading_ceo/projects/antariksh/data/neutron/monthly_ic_pilot_orbiter_nifty_live_state.json'
    if os.path.exists(n_path):
        with open(n_path) as f:
            st = json.load(f)
            if st:
                cyc = st.get('stranded_legs', {}).get('cycle', st)
                for side in ('call', 'put'):
                    if cyc.get(side):
                        owned.add(cyc[side]['legs']['short']['tsym'])
                        owned.add(cyc[side]['legs']['hedge']['tsym'])

    # 3. Proton
    for p_path in glob.glob('/home/trading_ceo/projects/proton/data/*state*json'):
        with open(p_path) as f:
            st = json.load(f)
            if st and 'orbiter_position' in st:
                cyc = st['orbiter_position']
                for side in ('call', 'put'):
                    if cyc and cyc.get(side): # cyc could be None if flat
                        owned.add(cyc[side]['legs']['short']['tsym'])
                        owned.add(cyc[side]['legs']['hedge']['tsym'])
                        
    return owned

def liquidate_position(api, tsym: str, current_qty: int):
    exchange = "NFO"
    side = "S" if current_qty > 0 else "B" 
    qty_to_place = abs(current_qty)
    
    print(f"\n[{datetime.now().strftime('%H:%M:%S')}] LIQUIDATING ORPHAN: {tsym} (Qty: {current_qty})")
    
    token = get_token_from_master(exchange, tsym)
    quote = api.get_quotes(exchange=exchange, token=token)
    
    if not quote or quote.get('stat') != 'Ok':
        print(f"FAILED: Could not fetch quote for {tsym}")
        return

    bid = float(quote.get('bp1', 0.0))
    ask = float(quote.get('sp1', 0.0))
    prev_close = float(quote.get('c', 0.0))

    if side == "S":
        true_price = bid if bid > 0 else prev_close
        clamped_limit = max(0.05, round((true_price * 0.95) / 0.05) * 0.05)
    else:
        true_price = ask if ask > 0 else prev_close
        clamped_limit = round((true_price * 1.05) / 0.05) * 0.05

    print(f"Token: {token} | Bid: {bid} | Ask: {ask} | Limit Price: {clamped_limit}")

    resp = api.place_order(
        buy_or_sell=side,
        product_type="M",
        exchange=exchange,
        tradingsymbol=tsym,
        quantity=qty_to_place,
        discloseqty=0,
        price_type="LMT", 
        price=clamped_limit,
        remarks="EOD_ORPHAN_SWEEP",
    )
    
    if resp and resp.get('stat') == 'Ok':
        print(f"SUCCESS: Order placed {resp.get('norenordno')}")
    else:
        print(f"REJECTED: {resp}")

def main():
    print(f"=== EOD Orphan Sweep Started: {datetime.now()} ===")
    api = get_broker_session("SHOONYA")
    if not api:
        print("CRITICAL: Failed Shoonya Authentication.")
        sys.exit(1)

    # 1. Get Live Broker Positions
    pos_data = api.get_positions()
    if not pos_data or not isinstance(pos_data, list):
        print("No active positions or failed to fetch. Exiting.")
        sys.exit(0)
        
    open_pos = [p for p in pos_data if int(p.get('netqty', 0)) != 0]

    # 2. Get Whitelist
    managed_tsyms = load_all_managed_tsyms()
    
    # 3. Find Mutants/Orphans
    orphans = []
    for p in open_pos:
        tsym = p.get('tsym')
        qty = int(p.get('netqty'))
        if tsym not in managed_tsyms:
            orphans.append({"tsym": tsym, "qty": qty})

    if not orphans:
        print("All live positions matched to active state files. No orphans detected.")
        sys.exit(0)

    # 4. Burn the Orphans
    print(f"DETECTED {len(orphans)} ORPHANED POSITIONS! Liquidating...")
    for o in orphans:
        try:
            liquidate_position(api, tsym=o["tsym"], current_qty=o["qty"])
        except Exception as e:
            print(f"ERROR processing {o['tsym']}: {e}")
            
    print("=== Sweep Complete ===")

if __name__ == "__main__":
    main()
