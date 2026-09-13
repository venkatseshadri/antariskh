import os
import sys
from pathlib import Path

_ANTARIKSH_ROOT = str(Path(__file__).resolve().parent.parent.parent.parent)
if _ANTARIKSH_ROOT not in sys.path:
    sys.path.insert(0, _ANTARIKSH_ROOT)

from config.db_paths import (
    get_v31_db_path as _v31_path,
    get_multitf_db_path as _v4_path,
)

DATA_ROOT = Path("/home/trading_ceo/projects/varaha/data")
SANDBOX = os.environ.get("BRAHMAND_SANDBOX", "")
MULTITF_SOURCE = os.environ.get("MULTITF_SOURCE", "sqlite")  # "duckdb" | "sqlite"

def get_v31_nifty():
    return _v31_path("NIFTY")

def get_v31_sensex():
    return _v31_path("SENSEX")
