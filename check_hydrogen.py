import os
import sys

from elements.traders.trader_factory import TraderFactory
from hydrogen_ic_pilot_orbiter import _get_trader

t = _get_trader(api=None, hooks=None, instrument="NIFTY")
print(f"Hydrogen trader class: {t.__class__.__name__}")
print(f"Base classes: {t.__class__.__bases__}")
print(f"Has execute_entry? {hasattr(t, 'execute_entry')}")
print(f"Has mark_open? {hasattr(t, 'mark_open')}")
