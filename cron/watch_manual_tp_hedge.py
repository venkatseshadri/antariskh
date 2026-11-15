#!/usr/bin/env python3
import sys
import os
import time
import fcntl
import logging
from datetime import datetime

sys.path.insert(0, "/home/trading_ceo/projects")
from elements.broker_session import _shoonya_session

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | WATCHER | %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler("/home/trading_ceo/projects/antariksh/logs/manual_tp_hedge_watcher.log")
    ]
)
log = logging.getLogger("watcher")

TARGET_ORDNO = "26100600135133"
SHORT_TSYM = "NIFTY06OCT26P22650"
HEDGE_TSYM = "NIFTY06OCT26P22450"
HEDGE_TOKEN = "40696"
HEDGE_QTY = 195
HEDGE_PRD = "I"

def snap_to_tick(price: float, tick: float = 0.05) -> float:
    """Strictly align price to 0.05 tick size bounds."""
    if price is None or price <= 0:
        return tick
    return max(tick, round(round(price / tick) * tick, 2))

def get_marketable_sell_price(api, token):
    for attempt in range(3):
        try:
            q = api.get_quotes("NFO", str(token))
            if q and q.get("stat") == "Ok":
                bp1 = float(q.get("bp1") or q.get("lp") or 0.0)
                if bp1 > 0:
                    # 10% below best bid to guarantee instant execution, snapped to 0.05
                    raw_prc = bp1 * 0.90
                    prc = snap_to_tick(raw_prc, 0.05)
                    log.info(f"Quote bp1={bp1} -> Marketable Limit Sell price snapped={prc}")
                    return prc
        except Exception as e:
            log.warning(f"Quote fetch attempt {attempt+1} failed: {e}")
        time.sleep(1)
    log.error("Quote fetch failed after 3 attempts. Falling back to 0.05 minimum tick limit.")
    return 0.05

def close_hedge(api):
    # Verify current open qty of hedge
    positions = api.get_positions() or []
    hedge_pos = next((p for p in positions if p.get("tsym") == HEDGE_TSYM), None)
    open_qty = int(hedge_pos.get("netqty", 0)) if hedge_pos else 0
    
    if open_qty <= 0:
        log.info(f"Hedge {HEDGE_TSYM} is already closed (open_qty={open_qty}). No action needed.")
        return True

    prc = get_marketable_sell_price(api, HEDGE_TOKEN)
    # Double check snap condition
    assert round((prc * 100) % 5, 4) == 0, f"FATAL: Price {prc} is not a multiple of 0.05"
    
    log.info(f"TRIGGER FIRED: Closing hedge {HEDGE_TSYM} qty={open_qty} @ LMT {prc} (tick-aligned to 0.05)")
    
    resp = api.place_order(
        buy_or_sell="S",
        product_type=HEDGE_PRD,
        exchange="NFO",
        tradingsymbol=HEDGE_TSYM,
        quantity=open_qty,
        discloseqty=0,
        price_type="LMT",
        price=prc,
        retention="DAY",
        remarks="MANUAL_TP_HEDGE_CLOSE"
    )
    
    if not resp or resp.get("stat") != "Ok":
        log.error(f"Failed to place hedge close order with LMT: {resp}. Retrying with MKT order...")
        # Fallback to MKT if broker rejects LMT
        resp = api.place_order(
            buy_or_sell="S",
            product_type=HEDGE_PRD,
            exchange="NFO",
            tradingsymbol=HEDGE_TSYM,
            quantity=open_qty,
            discloseqty=0,
            price_type="MKT",
            price=0.0,
            retention="DAY",
            remarks="MANUAL_TP_HEDGE_CLOSE_MKT"
        )
        if not resp or resp.get("stat") != "Ok":
            log.error(f"Fallback MKT order also failed: {resp}")
            return False

    close_ordno = resp.get("norenordno")
    log.info(f"Hedge close order placed: {close_ordno}. Awaiting fill...")
    
    for _ in range(15):
        time.sleep(1)
        hist = api.single_order_history(close_ordno)
        if hist and isinstance(hist, list) and len(hist) > 0:
            st = hist[0].get("status")
            if st == "COMPLETE":
                log.info(f"Hedge order {close_ordno} COMPLETE! Position safely closed.")
                return True
            elif st in ("REJECTED", "CANCELLED"):
                log.error(f"Hedge order {close_ordno} {st}: {hist[0].get('rejreason')}")
                return False
    log.warning(f"Hedge order {close_ordno} still pending after 15s.")
    return False

def check_trigger_condition(api):
    # Condition 1: Check Target Order Status
    try:
        hist = api.single_order_history(TARGET_ORDNO)
        if hist and isinstance(hist, list) and len(hist) > 0:
            status = hist[0].get("status")
            if status == "COMPLETE":
                log.info(f"Take-Profit order {TARGET_ORDNO} reached COMPLETE!")
                return True
            elif status in ("CANCELLED", "REJECTED"):
                log.warning(f"Take-Profit order {TARGET_ORDNO} was {status}.")
    except Exception as e:
        log.warning(f"Error checking order history: {e}")

    # Condition 2: Fallback position check (if short position was closed)
    try:
        positions = api.get_positions() or []
        short_pos = next((p for p in positions if p.get("tsym") == SHORT_TSYM), None)
        short_qty = int(short_pos.get("netqty", 0)) if short_pos else 0
        if short_qty >= 0:
            log.info(f"Short position {SHORT_TSYM} is closed (netqty={short_qty})!")
            return True
    except Exception as e:
        log.warning(f"Error checking positions: {e}")

    return False

def main():
    lock_file = open("/tmp/manual_tp_hedge.lock", "w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except IOError:
        log.info("Another instance of Manual TP Hedge Watcher is already running. Exiting.")
        sys.exit(0)

    log.info(f"Starting Manual TP Hedge Watcher.")
    log.info(f"Watching Order: {TARGET_ORDNO} (Buy {SHORT_TSYM} @ 30.0)")
    log.info(f"Hedge to close: Sell {HEDGE_QTY} {HEDGE_TSYM}")

    api = _shoonya_session()
    if not api:
        log.error("Failed to authenticate Shoonya session.")
        sys.exit(1)

    while True:
        try:
            if check_trigger_condition(api):
                log.info("Trigger confirmed! Executing hedge closure...")
                success = close_hedge(api)
                if success:
                    log.info("All manual positions safely reconciled. Watcher exiting.")
                    break
                else:
                    log.error("Hedge close failed or pending. Will retry in 2 seconds...")
        except Exception as e:
            log.error(f"Loop error: {e}")
        time.sleep(2)

if __name__ == "__main__":
    main()
