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
    monkeypatch.setattr(tracked_sl_registry, "get_sqlite_capture_path",
                        lambda instrument: tmp_path / "test_tracked_sl.sqlite")
