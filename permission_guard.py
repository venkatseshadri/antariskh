"""Permission drift monitor — deterministic, no LLM.

Re-checks the exact permission/ownership invariants this session established
today (2026-07-21) after two live incidents:
  1. Cron `.sh` wrappers lost their execute bit (chmod 640 applied too broadly
     during the algo_validator source-isolation setup) — every trading cron
     failed until fixed.
  2. Penguin's enricher heartbeat files got root-owned, crash-looping the
     trading_ceo-run enricher-nifty/sensex services on PermissionError.

Checks only — a mechanical comparison against a known-good baseline. No
judgment calls, so no LLM involved (this is exactly what a deterministic
checker should do; see CANONICAL_STRATEGY_PLAN's "deterministic logic IS the
system" principle applied to ops tooling too).

Run: python3 permission_guard.py
"""

import grp
import json
import os
import pwd
import stat
import sys
from datetime import datetime
from pathlib import Path

REPOS = [Path("/home/trading_ceo/projects/atom"), Path("/home/trading_ceo/projects/antariksh"), Path("/home/trading_ceo/projects")]
HEARTBEAT_DIR = Path("/home/trading_ceo/projects/antariksh/data/live")
LOG_PATH = Path("/home/trading_ceo/projects/antariksh/logs/permission_guard.jsonl")

# Broker daily-auth files (2026-07-25 outage: root:root ownership here silently
# broke the 07:00 Shoonya token refresh cron for algo_prod, no alert, 2 days
# of dead market data before anyone noticed). Recurred 2026-08-05/06 the same
# way. Not under REPOS (lives in python-trader/, a different tree) so needs
# its own explicit check.
# Jarvis mobile-control runtime config (2026-11-24: jarvis-api runs as root,
# so every mobile toggle/param write via os.replace() resets these to
# root:root 644 unless the writer explicitly re-chowns - which it now does,
# but this is the deterministic backstop in case that drifts again).
JARVIS_CONFIG_FILES = [
    (Path("/home/trading_ceo/projects/jarvis/exit_rule_flags.json"), 0o664),
    (Path("/home/trading_ceo/projects/jarvis/entry_rule_flags.json"), 0o664),
    (Path("/home/trading_ceo/projects/jarvis/order_mgmt_flags.json"), 0o664),
    (Path("/home/trading_ceo/projects/jarvis/live_risk_config.json"), 0o664),
]

BROKER_AUTH_FILES = [
    (Path("/home/trading_ceo/projects/python-trader/Shoonya_oAuthAPI-py/GetAuthcode.py"), 0o750),
    (Path("/home/trading_ceo/projects/python-trader/Shoonya_oAuthAPI-py/cred.yml"), 0o660),
]

TRADING_CEO_GID = grp.getgrnam("trading_ceo").gr_gid
TRADING_CEO_UID = pwd.getpwnam("trading_ceo").pw_uid

EXCLUDE_DIRS = {"logs", "data", ".git", "__pycache__", "graphify-out", ".venv",
                 "node_modules", "venv", "site-packages", "dist", "build"}


CONFIG_SUFFIXES = (".json", ".yml", ".yaml", ".ini", ".cfg", ".toml")


def _iter_files(repo: Path, suffixes: tuple[str, ...]):
    for p in repo.rglob("*"):
        if p.suffix not in suffixes:
            continue
        if any(part in EXCLUDE_DIRS for part in p.relative_to(repo).parts[:-1]):
            continue
        if p.is_file():
            yield p


def _iter_source_files(repo: Path):
    return _iter_files(repo, (".py", ".sh"))


def check_source_perms() -> list[dict]:
    """Source files: group must be trading_ceo, must NOT be world-readable,
    and .sh files must keep owner+group execute (cron/systemd exec them
    directly — losing the x bit is exactly what broke every cron today)."""
    fixes = []
    for repo in REPOS:
        if not repo.exists():
            continue
        for f in _iter_source_files(repo):
            st = f.stat()
            mode = stat.S_IMODE(st.st_mode)
            world_readable = bool(mode & 0o004)
            wrong_group = st.st_gid != TRADING_CEO_GID
            missing_exec = f.suffix == ".sh" and not (mode & 0o110)

            if not (world_readable or wrong_group or missing_exec):
                continue

            before = oct(mode)
            target_mode = 0o750 if f.suffix == ".sh" else 0o640
            try:
                if wrong_group:
                    os.chown(f, -1, TRADING_CEO_GID)
                os.chmod(f, target_mode)
            except PermissionError as e:
                # Not owned by this process's user (e.g. a root-written file) —
                # can't chown/chmod as algo_prod. Log and move on instead of
                # crashing the whole run: one un-owned file used to kill every
                # other fix this loop would have made, for as long as the file
                # stayed unowned (2026-08-05/06: ~25hrs of silent no-op runs).
                fixes.append({"file": str(f), "issue": ["unfixable_not_owned"], "error": str(e)})
                continue
            fixes.append(
                {
                    "file": str(f),
                    "issue": [
                        k
                        for k, v in {
                            "world_readable": world_readable,
                            "wrong_group": wrong_group,
                            "missing_exec": missing_exec,
                        }.items()
                        if v
                    ],
                    "mode_before": before,
                    "mode_after": oct(target_mode),
                }
            )
    return fixes


def check_config_perms() -> list[dict]:
    """Config files (.json/.yml/.yaml/.ini/.cfg/.toml) project-wide: only two
    SAFE invariants, not one fixed mode like source files - many configs
    legitimately need group-write (journals/caches several daemons update),
    so this strips world-readable and fixes wrong group only, leaving
    existing owner/group read-write bits untouched. 2026-11-24: explicit
    allowlists (BROKER_AUTH_FILES, JARVIS_CONFIG_FILES) catch the handful of
    configs that need an exact mode; this is the broader, low-risk backstop."""
    explicit_paths = {p.resolve() for p, _ in BROKER_AUTH_FILES + JARVIS_CONFIG_FILES}
    fixes = []
    for repo in REPOS:
        if not repo.exists():
            continue
        for f in _iter_files(repo, CONFIG_SUFFIXES):
            if f.resolve() in explicit_paths:
                continue  # governed by its own exact-mode check below, not this generic one
            st = f.stat()
            mode = stat.S_IMODE(st.st_mode)
            world_readable = bool(mode & 0o004)
            wrong_group = st.st_gid != TRADING_CEO_GID
            if not (world_readable or wrong_group):
                continue

            before = oct(mode)
            target_mode = mode & ~0o007  # strip "other" bits only, keep owner/group as-is
            try:
                if wrong_group:
                    os.chown(f, -1, TRADING_CEO_GID)
                if world_readable:
                    os.chmod(f, target_mode)
            except PermissionError as e:
                fixes.append({"file": str(f), "issue": ["unfixable_not_owned"], "error": str(e)})
                continue
            fixes.append(
                {
                    "file": str(f),
                    "issue": [k for k, v in {"world_readable": world_readable, "wrong_group": wrong_group}.items() if v],
                    "mode_before": before,
                    "mode_after": oct(target_mode),
                }
            )
    return fixes


def check_fixed_file_perms(file_list: list[tuple[Path, int]]) -> list[dict]:
    """Shared checker for an explicit (path, target_mode) list - group must
    be trading_ceo, mode must match exactly."""
    fixes = []
    for f, target_mode in file_list:
        if not f.exists():
            continue
        st = f.stat()
        mode = stat.S_IMODE(st.st_mode)
        wrong_group = st.st_gid != TRADING_CEO_GID
        wrong_mode = mode != target_mode
        if not (wrong_group or wrong_mode):
            continue
        before = oct(mode)
        try:
            if wrong_group:
                os.chown(f, -1, TRADING_CEO_GID)
            os.chmod(f, target_mode)
        except PermissionError as e:
            fixes.append({"file": str(f), "issue": ["unfixable_not_owned"], "error": str(e)})
            continue
        fixes.append(
            {
                "file": str(f),
                "issue": [k for k, v in {"wrong_group": wrong_group, "wrong_mode": wrong_mode}.items() if v],
                "mode_before": before,
                "mode_after": oct(target_mode),
            }
        )
    return fixes


def check_heartbeat_ownership() -> list[dict]:
    """Penguin heartbeat files must be owned by trading_ceo (the systemd
    User= for feed/enricher/consumer services) — root ownership crash-loops
    the enricher services on PermissionError, as happened today."""
    fixes = []
    if not HEARTBEAT_DIR.exists():
        return fixes
    for f in HEARTBEAT_DIR.glob("*.heartbeat"):
        st = f.stat()
        if st.st_uid != TRADING_CEO_UID or st.st_gid != TRADING_CEO_GID:
            before = f"{st.st_uid}:{st.st_gid}"
            try:
                os.chown(f, TRADING_CEO_UID, TRADING_CEO_GID)
            except PermissionError as e:
                fixes.append({"file": str(f), "issue": ["unfixable_not_owned"], "error": str(e)})
                continue
            fixes.append({"file": str(f), "owner_before": before, "owner_after": "trading_ceo:trading_ceo"})
    return fixes


def refresh_validator_feed() -> int:
    """Piggybacks on this cron tick to keep /var/log/algo/*/ current — no
    separate cron for this (2026-07-22: too many crons already). Only the
    daily-rotating cron-stdout logs actually need re-linking each run; the
    trade-evidence files (jsonl ledgers, state json/sqlite, capture DBs) are
    non-dated and get symlinked once, permanently, by the same call."""
    try:
        sys.path.insert(0, str(Path(__file__).parent))
        from validator_feed_sync import sync

        return sum(sync().values())
    except Exception as e:
        print(f"[permission_guard] validator feed sync failed (non-fatal): {e}", file=sys.stderr)
        return 0


def main() -> int:
    fixes = (
        check_source_perms()
        + check_config_perms()
        + check_heartbeat_ownership()
        + check_fixed_file_perms(BROKER_AUTH_FILES)
        + check_fixed_file_perms(JARVIS_CONFIG_FILES)
    )
    linked = refresh_validator_feed()
    event = {"ts": datetime.now().isoformat(), "fixes": fixes, "count": len(fixes), "feed_files_linked": linked}

    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(LOG_PATH, "a") as fh:
        fh.write(json.dumps(event, default=str) + "\n")

    if fixes:
        try:
            sys.path.insert(0, str(Path(__file__).parent))
            from telegram_bridge import send_alert

            body = "\n".join(f"- {fx['file']}" for fx in fixes[:10])
            if len(fixes) > 10:
                body += f"\n...and {len(fixes) - 10} more"
            send_alert(
                "warning",
                f"Permission drift auto-corrected ({len(fixes)} file(s))",
                body,
            )
        except Exception as e:
            print(f"[permission_guard] alert failed (non-fatal): {e}", file=sys.stderr)

    print(f"[permission_guard] {len(fixes)} correction(s) applied" if fixes else "[permission_guard] OK, no drift")
    return 0


if __name__ == "__main__":
    sys.exit(main())
