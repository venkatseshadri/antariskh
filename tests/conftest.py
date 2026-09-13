import sys
from pathlib import Path

projects_path = Path(__file__).parent.parent.parent
if str(projects_path) not in sys.path:
    sys.path.insert(0, str(projects_path))

import pytest
from dotenv import load_dotenv

load_dotenv()


@pytest.fixture(autouse=True)
def _isolate_tracked_sl_registry(monkeypatch, tmp_path):
    """config/tracked_sl_registry.py (2026-08-08, the WS-driven reactive
    hedge-close) writes to the real production capture_orders.sqlite by
    default the moment monthly_ic_pilot_orbiter.py/proton_live.py's real
    entry functions succeed — many pre-existing tests exercise exactly that
    path with a FakeApi that returns success, with no awareness this new
    side effect exists. Found 2026-08-08: a test leaked a fake
    ('ORD1','PROTON',...) row into the live table. Autouse so every test is
    safe by default, not just ones an author remembers to isolate — same
    fix already applied on the ATOM side (atom/tests/conftest.py)."""
    from config import tracked_sl_registry

    monkeypatch.setattr(
        tracked_sl_registry,
        "get_sqlite_capture_path",
        lambda instrument: tmp_path / "test_tracked_sl.sqlite",
    )


@pytest.fixture(autouse=True)
def _isolate_margin_snapshot_log(monkeypatch, tmp_path):
    """elements.py's log_margin_snapshot (2026-08-11) writes to the real
    production margin_snapshots.jsonl the moment any LIVE-mode trader's
    enter_credit_spread runs with a non-None api — several existing tests exercise
    that path with a stub/Fake api object. Same isolation pattern as
    _isolate_tracked_sl_registry above, same reasoning: found leaking test
    rows into the real log the same session this was added."""
    from elements import utils

    monkeypatch.setattr(
        utils, "_MARGIN_SNAPSHOT_LOG", str(tmp_path / "test_margin_snapshots.jsonl")
    )


@pytest.fixture(autouse=True)
def _isolate_tsym_ownership_registry(monkeypatch, tmp_path):
    """config/tsym_ownership_registry.py (2026-08-11, the cross-tier
    entry-race guard) writes to the real production capture_orders.sqlite
    the moment any LIVE-mode trader's enter_credit_spread/exit_credit_spread runs — several
    existing tests reuse the same literal tsym strings (SHORT_TSYM/
    HEDGE_TSYM) across many test functions in LIVE mode, so without
    isolation the second test to run sees the first test's leftover claim
    and fails with failed_tsym_already_claimed. Same isolation pattern as
    the two fixtures above, found the same way — new tests failing
    immediately after adding the real feature."""
    from elements import tsym_ownership_registry

    monkeypatch.setattr(
        tsym_ownership_registry,
        "get_sqlite_capture_path",
        lambda instrument: tmp_path / "test_tsym_ownership.sqlite",
    )
