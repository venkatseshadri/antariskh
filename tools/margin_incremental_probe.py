"""Read-only investigation tool (2026-08-19, see chat) -- reconstructs the
REAL incremental margin a candidate leg would add on top of the account's
ACTUAL current open positions, by feeding span_calculator the real basket
(from get_positions()) plus the candidate, instead of the candidate alone in
isolation (what proton_live.py's pre-trade check does today). Built to
verify the 2026-08-19 PROTON+ incident: call short (NIFTY25AUG26C24200)
rejected for "Check CASH Ratio, Shortfall INR 36199.27" against 157456.46
cash available -- does span_calculator's own number for JUST that leg,
netted against the real existing book, land anywhere near that shortfall?

Read-only: get_positions() and span_calculator() only, no orders. Safe to
run anytime, market open or closed.
"""
import json
import sys
from datetime import datetime

sys.path.insert(0, "/home/trading_ceo/projects/antariksh")
import proton_live as pl
from atom.broker_margin import position_for_span, fetch_span, span_margin_required


def _parse_dname_leg(p: dict) -> dict | None:
    """dname is space-separated: 'NIFTY 25AUG26 23750 PE ' -- symname,
    expiry(DDMMMYY), strike, opt_type. Cleaner/less ambiguous than parsing
    tsym directly (no digit-boundary guessing between strike and date)."""
    parts = p["dname"].split()
    if len(parts) != 4:
        return None
    symname, expiry_raw, strike, opt_type = parts
    try:
        expiry_date = datetime.strptime(expiry_raw, "%d%b%y").date()
    except ValueError:
        return None
    netqty = int(float(p["netqty"]))
    if netqty == 0:
        return None  # flat leg, no real exposure, excluded from the basket
    action = "BUY" if netqty > 0 else "SELL"
    return position_for_span(
        action, p["exch"], p["instname"], symname,
        expiry_date.strftime("%d-%b-%Y").upper(), float(strike), opt_type,
        abs(netqty), prd=p.get("prd", "M"),
    )


def real_existing_basket(api) -> list[dict]:
    positions = api.get_positions() or []
    basket = []
    for p in positions:
        leg = _parse_dname_leg(p)
        if leg is not None:
            basket.append(leg)
    return basket


def main():
    api = pl._shoonya_session()
    if api is None:
        print("NO_SESSION")
        return
    actid = pl.get_account_id()

    existing = real_existing_basket(api)
    print(f"Real existing basket: {len(existing)} legs")
    for leg in existing:
        print(f"  {leg['symname']} {leg['exd']} {leg['strprc']} {leg['optt']} "
              f"buy={leg['buyqty']} sell={leg['sellqty']}")

    span_existing = fetch_span(api, actid, existing)
    margin_existing = span_margin_required(span_existing)
    print(f"\nspan_calculator(existing alone) = {margin_existing}")

    # Tonight's actual rejected leg: NIFTY25AUG26C24200, SELL, qty 65.
    candidate = position_for_span(
        "SELL", "NFO", "OPTIDX", "NIFTY", "25-AUG-2026", 24200.0, "CE", 65, prd="M",
    )
    span_with_candidate = fetch_span(api, actid, existing + [candidate])
    margin_with_candidate = span_margin_required(span_with_candidate)
    print(f"span_calculator(existing + candidate short) = {margin_with_candidate}")

    if margin_existing is not None and margin_with_candidate is not None:
        incremental = round(margin_with_candidate - margin_existing, 2)
        print(f"\nIncremental margin for the candidate short leg = {incremental}")
        print("Tonight's real rejection: shortfall INR 36199.27 against cash avail 157456.46")
        print(f"(i.e. real cash required for that leg ~= {round(157456.46 + 36199.27, 2)})")
    else:
        print("\nCould not compute incremental margin -- span_calculator call failed.")
        print("existing response:", json.dumps(span_existing, indent=2, default=str)[:500])
        print("with-candidate response:", json.dumps(span_with_candidate, indent=2, default=str)[:500])


if __name__ == "__main__":
    main()
