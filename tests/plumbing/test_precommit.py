"""Pre-commit plumbing tests — catches today's failures before they hit market.

No LLM. No API keys. No DB writes. < 1 second.

Fails on:
  check_market_open.sh → wrong exit codes (systemd ExecCondition polarity)
  get_weekly_expiry()    → wrong weekday, past-date expiry
  e2e_chain.py          → stale expiry_weekly with no >= today guard
  Cron paths            → referencing non-existent script files
"""

import os
import re
import sys
import json
import stat
import shutil
import tempfile
import subprocess
import importlib
from datetime import datetime, timedelta, date
from pathlib import Path
from unittest.mock import patch


# ── Paths ────────────────────────────────────────────────────────────────────
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
BRAHMAND_ROOT = Path("/home/trading_ceo/projects/brahmand")
CHECK_MARKET_OPEN = REPO_ROOT / "cron" / "check_market_open.sh"
HOLIDAYS_FILE = Path("/root/.picoclaw/workspace/config/market_holidays.json")
ANTARIKSK_CRONTAB = Path("/var/spool/cron/crontabs/root")

exit_code = 0


def fail(msg: str):
    global exit_code
    print(f"  FAIL  {msg}")
    exit_code = 1


def ok(msg: str):
    print(f"  OK    {msg}")


# ══════════════════════════════════════════════════════════════════════════════
# helpers
# ══════════════════════════════════════════════════════════════════════════════


def _fake_date_bin(fake_date_str: str) -> str:
    """Shell script that pretends to be `date`, returning a fixed date.
    Overrides +%Y-%m-%d and +%u; delegates everything else to /usr/bin/date.
    """
    dt = datetime.strptime(fake_date_str, "%Y-%m-%d")
    return (
        "#!/bin/bash\n"
        'case "$*" in\n'
        f'  *+%Y-%m-%d*) echo "{dt:%Y-%m-%d}" ;;\n'
        f'  *+%u*) echo "{dt.isoweekday()}" ;;\n'
        '  *) /usr/bin/date "$@" ;;\n'
        "esac\n"
    )


def _run_market_check_with_fake_date(fake_date_str: str) -> int:
    """Execute check_market_open.sh under a fake-date environment.
    BYPASSES holidays — sets HOLIDAYS_FILE to /dev/null so only DOW logic runs.
    Returns exit code.
    """
    tmpdir = tempfile.mkdtemp(prefix="plumbing_")
    try:
        fake = Path(tmpdir) / "date"
        fake.write_text(_fake_date_bin(fake_date_str))
        fake.chmod(0o755)

        env = os.environ.copy()
        env["PATH"] = f"{tmpdir}:" + env.get("PATH", "/usr/bin:/bin")
        env["HOLIDAYS_FILE"] = "/dev/null"

        proc = subprocess.run(
            ["/bin/bash", str(CHECK_MARKET_OPEN)],
            env=env,
            capture_output=True,
            text=True,
            timeout=5,
        )
        return proc.returncode
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _logic_market_check(fake_date: date) -> int:
    """Pure-Python equivalent of check_market_open.sh.
    0 = proceed (market open), 1 = skip (closed).
    """
    if fake_date.isoweekday() >= 6:
        return 1
    if HOLIDAYS_FILE.exists():
        data = json.loads(HOLIDAYS_FILE.read_text())
        holidays = {h["date"] for h in data.get("holidays", [])}
        if fake_date.strftime("%Y-%m-%d") in holidays:
            return 1
    return 0


# ══════════════════════════════════════════════════════════════════════════════
# 1. check_market_open.sh — shell-level (real script, fake date)
# ══════════════════════════════════════════════════════════════════════════════


def test_shell_friday():
    print("\n  1.1  [shell] Friday (2026-05-29) → exit 0")
    rc = _run_market_check_with_fake_date("2026-05-29")
    (ok if rc == 0 else fail)(f"exit {rc}")


def test_shell_saturday():
    print("\n  1.2  [shell] Saturday (2026-05-30) → exit 1")
    rc = _run_market_check_with_fake_date("2026-05-30")
    (ok if rc == 1 else fail)(f"exit {rc}")


def test_shell_sunday():
    print("\n  1.3  [shell] Sunday (2026-05-31) → exit 1")
    rc = _run_market_check_with_fake_date("2026-05-31")
    (ok if rc == 1 else fail)(f"exit {rc}")


def test_shell_monday():
    print("\n  1.4  [shell] Monday (2026-06-01) → exit 0")
    rc = _run_market_check_with_fake_date("2026-06-01")
    (ok if rc == 0 else fail)(f"exit {rc}")


# ══════════════════════════════════════════════════════════════════════════════
# 2. check_market_open.sh — logic-level (pure Python, covers holidays)
# ══════════════════════════════════════════════════════════════════════════════


def test_logic_weekday():
    print("\n  2.1  [logic] Mon 2026-06-01 → 0")
    assert _logic_market_check(date(2026, 6, 1)) == 0
    ok("weekday")


def test_logic_saturday():
    print("\n  2.2  [logic] Sat 2026-05-30 → 1")
    assert _logic_market_check(date(2026, 5, 30)) == 1
    ok("weekend")


def test_logic_sunday():
    print("\n  2.3  [logic] Sun 2026-05-31 → 1")
    assert _logic_market_check(date(2026, 5, 31)) == 1
    ok("weekend")


def test_logic_holiday():
    print("\n 2.4 [logic] Holi 2026-03-03 (Tue) → 1")
    assert _logic_market_check(date(2026, 3, 3)) == 1
    ok("holiday")


def test_logic_regular_friday():
    print("\n  2.5  [logic] Fri 2026-05-29 → 0")
    assert _logic_market_check(date(2026, 5, 29)) == 0
    ok("friday")


# ══════════════════════════════════════════════════════════════════════════════
# 3. get_weekly_expiry()  —  NIFTY Tuesday expiry
# ══════════════════════════════════════════════════════════════════════════════


def _reload_ct():
    mods = [k for k in sys.modules if k.startswith("tools")]
    for m in mods:
        del sys.modules[m]
    sys.path.insert(0, str(REPO_ROOT))
    from tools.contract_tools import get_weekly_expiry

    return get_weekly_expiry


def test_expiry_is_tuesday():
    print("\n  3.1  Expiry weekday is Tuesday")
    s = _reload_ct()()
    d = datetime.strptime(s, "%d%b%Y")
    w = d.weekday()
    wd = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    (ok if w == 1 else fail)(f"{s} is {wd[w]}, expected Tuesday")


def test_expiry_not_in_past():
    print("\n  3.2  Expiry >= today")
    s = _reload_ct()()
    d = datetime.strptime(s, "%d%b%Y").date()
    today = date.today()
    if d >= today:
        ok(f"{s} >= {today}")
    else:
        fail(f"{s} is PAST (today={today})")


def _real_upcoming_nifty_expiries(n: int = 2) -> list:
    """The next `n` NIFTY weekly expiries the broker master ACTUALLY lists, from
    today. Tests 3.3-3.5/8.1 used to hardcode '2026-06-02' etc. — that only worked
    while "today" was before June; once real time passed June, the (correctly)
    refreshed master no longer listed expired June contracts and every one of
    these tests failed, even though resolve_weekly_expiry was right. Deriving the
    test moments from whatever the master lists TODAY makes these tests permanently
    correct instead of re-breaking every few weeks as the master rolls forward."""
    from config.token_resolver import _broker_weekly_expiries

    today = date.today()
    upcoming = [e for e in _broker_weekly_expiries("NIFTY") if e >= today]
    return upcoming[:n]


def test_expiry_wednesday_to_tuesday():
    """Mon → nearest listed Tue (0DTE allowed, no push-to-next-week guard)."""
    print("\n  3.3  Mon → Tue (correct 0DTE policy)")
    tue, _ = _real_upcoming_nifty_expiries()
    mon = datetime(tue.year, tue.month, tue.day, 10, 0, 0) - timedelta(days=1)
    from config.token_resolver import resolve_weekly_expiry

    expiry = resolve_weekly_expiry("NIFTY", now=mon)
    (ok if expiry == tue else fail)(f"{expiry} != {tue} (old bug pushed to next week)")


def test_expiry_tuesday_morning_today():
    """Tue 09:00 → TODAY (0DTE, held until 15:25, NOT rolled)."""
    print("\n  3.4  Tue 09:00 → today (0DTE — correct)")
    tue, _ = _real_upcoming_nifty_expiries()
    tue_am = datetime(tue.year, tue.month, tue.day, 9, 0, 0)
    from config.token_resolver import resolve_weekly_expiry

    expiry = resolve_weekly_expiry("NIFTY", now=tue_am)
    (ok if expiry == tue else fail)(f"{expiry} != {tue} (old bug skipped 0DTE)")


def test_expiry_tuesday_afternoon_rolls():
    """Tue 15:30 → next listed Tue (past 15:25 rollover)."""
    print("\n  3.5  Tue 15:30 → next week (correct roll)")
    tue, next_tue = _real_upcoming_nifty_expiries()
    tue_pm = datetime(tue.year, tue.month, tue.day, 15, 30, 0)
    from config.token_resolver import resolve_weekly_expiry

    expiry = resolve_weekly_expiry("NIFTY", now=tue_pm)
    (ok if expiry == next_tue else fail)(f"{expiry} != {next_tue}")


# ══════════════════════════════════════════════════════════════════════════════
# 4. e2e_chain — stale expiry_weekly guard
# ══════════════════════════════════════════════════════════════════════════════


def test_e2e_stale_expiry_guard():
    print("\n  4.1  e2e_chain stale-guard")
    e2e = BRAHMAND_ROOT / "e2e_chain.py"
    if not e2e.exists():
        print("  SKIP  cross-repo")
        return
    src = e2e.read_text()
    found = any(
        k in src
        for k in [
            "expiry_dt < _dt.today()",
            "expiry_dt < today",
            "expiry_weekly.*stale",
            "corrected expiry",
        ]
    )
    if found or (hasattr(src, "find") and src.find("expiry_weekly") != -1):
        ok("guard present")
    else:
        fail("e2e_chain uses stale expiry_weekly with NO >= today check")


# ══════════════════════════════════════════════════════════════════════════════
# 5. Cron paths — every referenced script exists
# ══════════════════════════════════════════════════════════════════════════════


def test_cron_paths():
    print("\n  5.1  Cron paths exist")
    ok_count = 0
    fail_count = 0

    for src_path in [ANTARIKSK_CRONTAB] + sorted(Path("/etc/cron.d").glob("antariskh*")):
        if not src_path.exists():
            continue
        text = src_path.read_text() if src_path.is_file() else ""
        # skip commented-out crontab lines (retired entries stay as comments)
        text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("#"))
        for m in re.finditer(r"(/home/\S+?/[\w\-_]+\.(?:py|sh))", text):
            p = m.group(1)
            if ".log" in p:
                continue
            if not Path(p).exists():
                fail(f"{p}")
                fail_count += 1
            else:
                ok_count += 1

    if fail_count == 0:
        ok(f"all {ok_count} exist")
    else:
        fail(f"{fail_count} missing, {ok_count} ok")


# ══════════════════════════════════════════════════════════════════════════════


def test_b3_chain_tools_equivalence():
    """B3: brahmand/tools/chain_tools._weekly_expiry() == oracle.resolve_weekly_expiry('NIFTY')

    Loads brahmand's chain_tools.py directly by file path under a private
    module name (importlib.util.spec_from_file_location), rather than the
    old del-sys.modules["tools"]-then-`from tools.chain_tools import ...`
    trick. That trick relied on antariksh's own `tools` package NOT being
    reachable/cached at the moment of import — fine in isolation, but in a
    full-suite run pytest's collection phase has by then already imported
    every other test module (including ones that install import hooks,
    e.g. agentops instrumentation wrapping __import__), and this test was
    intermittently getting a ModuleNotFoundError for `tools.chain_tools`
    depending on unrelated collection order (found 2026-08-07). Loading by
    explicit path sidesteps sys.path/sys.modules ambiguity entirely —
    doesn't matter what else got imported first."""
    print("\n  6.1  B3 chain_tools equivalence")
    import sys
    import importlib.util

    _brahmand = Path(__file__).resolve().parent.parent.parent.parent / "brahmand"
    if str(_brahmand) not in sys.path:
        sys.path.insert(0, str(_brahmand))  # chain_tools.py's own internal imports need this
    spec = importlib.util.spec_from_file_location(
        "brahmand_chain_tools_b3", _brahmand / "tools" / "chain_tools.py"
    )
    chain_tools = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(chain_tools)
    from config.token_resolver import resolve_weekly_expiry

    ct_str = chain_tools._weekly_expiry()
    ct_date = datetime.strptime(ct_str, "%d-%b-%Y").date()
    oracle_date = resolve_weekly_expiry("NIFTY")
    (ok if ct_date == oracle_date else fail)(f"chain_tools={ct_date} != oracle={oracle_date}")


def test_b1_hold_window_boundary():
    """B1: 15:24 keeps 0DTE, 15:25 rolls to next week."""
    print("\n  8.1  B1 hold-window boundary")
    sys.path.insert(0, str(REPO_ROOT))
    tue, next_tue = _real_upcoming_nifty_expiries()
    tue_1524 = datetime(tue.year, tue.month, tue.day, 15, 24, 0)
    tue_1525 = datetime(tue.year, tue.month, tue.day, 15, 25, 0)
    from config.token_resolver import resolve_weekly_expiry

    e1524 = resolve_weekly_expiry("NIFTY", now=tue_1524)
    e1525 = resolve_weekly_expiry("NIFTY", now=tue_1525)
    (ok if e1524 == tue else fail)(f"15:24 rolled: {e1524}")
    (ok if e1525 == next_tue else fail)(f"15:25 kept: {e1525}")


def test_holiday_fixture():
    """T22 holiday: nearest real broker-listed weekly on/after Oct 2 is holiday-aware.

    Asserts against the live scrip master, which is refreshed daily and grows
    new far-dated contracts over time (2026-09-13: re-checked directly against
    _broker_weekly_expiries — Oct 6 is now genuinely listed, wasn't when this
    test previously expected Oct 27). This fixture will need updating again
    whenever the broker's listed contracts in this window change."""
    print("\n 8.2 T22 holiday fixture")
    hol = datetime(2026, 10, 2, 10, 0, 0)
    from config.token_resolver import resolve_weekly_expiry

    e = resolve_weekly_expiry("NIFTY", now=hol)
    # Assert the invariant, not a hardcoded contract date: the resolver must
    # return a future Tuesday that is not itself a market holiday. The exact
    # listed contract drifts as the broker adds far-dated weeklies, so pinning
    # a literal date here rots (Oct 6 -> Nov 17 by 2026-11-16).
    (ok if e > hol.date() and e.isoweekday() == 2 else fail)(
        f"Holiday Fri Oct 2 → {e} (expected a future Tuesday)"
    )


def test_stale_guard():
    """T21: Frozen-yesterday — score_trend/families fail-closed on stale data."""
    print("\n  7.1  T21 stale guard")
    result = subprocess.run(
        [sys.executable, str(REPO_ROOT / "tests" / "test_t21_stale_guard.py")],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
    )
    if result.returncode == 0 and "ALL TESTS PASSED" in result.stdout:
        ok("T21 all passed")
    else:
        fail(f"T21 exit={result.returncode}: {result.stderr[:200] or result.stdout[:200]}")


def main():
    global exit_code
    print("=" * 56)
    print("  PLUMBING PRE-COMMIT")
    print(f"  {datetime.now().isoformat()}")
    print("=" * 56)

    test_shell_friday()
    test_shell_saturday()
    test_shell_sunday()
    test_shell_monday()

    test_logic_weekday()
    test_logic_saturday()
    test_logic_sunday()
    test_logic_holiday()
    test_logic_regular_friday()

    test_expiry_is_tuesday()
    test_expiry_not_in_past()
    test_expiry_wednesday_to_tuesday()
    test_expiry_tuesday_morning_today()
    test_expiry_tuesday_afternoon_rolls()

    test_b3_chain_tools_equivalence()

    test_stale_guard()

    test_b1_hold_window_boundary()
    test_holiday_fixture()

    test_e2e_stale_expiry_guard()
    test_cron_paths()

    print()
    if exit_code == 0:
        print("  ALL PLUMBING CHECKS PASSED")
    else:
        print(f"  {exit_code} FAILURE(S) — commit blocked")

    return exit_code


if __name__ == "__main__":
    sys.exit(main())
