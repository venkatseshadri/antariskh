with open("antariksh/monthly_ic_pilot.py", "r") as f:
    lines = f.readlines()

new_lines = []
skip = False
for line in lines:
    if line.startswith('BUY, SELL = "B", "S"'):
        skip = True
        
    if line.startswith('def broker_position_qty('):
        skip = False
        
    if line.startswith('def shoonya_order_status('):
        skip = True
        
    if line.startswith('def nucleus_ceiling('):
        skip = False
        
    if not skip:
        new_lines.append(line)

proxy_imports = """
from broker_primitives import (
    BUY, SELL, LIMIT, SL_LIMIT, NRML, MARKETABLE_BUFFER_PCT, 
    SL_TRIGGER_BUFFER_PCT, MARGIN_FLOOR_INR, FILL_FAILURE_STATUSES, 
    LiveOrderResult, _ok, _norenordno, marketable_limit, marketable_limit_from_book, 
    place_leg, place_resting_sl, check_account_margin, 
    cancel_order, cancel_resting_sl, shoonya_order_status, confirm_shoonya_fill, fill_rejected
)
def _placeholder_for_MAX_LOTS(): pass
MAX_LOTS = 1
"""

final = "".join(new_lines).replace("import json", "import json" + proxy_imports)

with open("antariksh/monthly_ic_pilot.py", "w") as f:
    f.write(final)
