#!/usr/bin/env python3
"""
Daily token refresh for both Shoonya and Flattrade.
Runs once daily via cron. Updates credentials/tokens in place.
"""

import sys
import os
import json
import logging
import subprocess
import time
from pathlib import Path
from datetime import datetime

PROJECT_ROOT = Path(__file__).parent.parent
PYTHON_TRADER = PROJECT_ROOT / "python-trader"

# Owner rule 11-12: every file this job (or the feed/monitor processes that depend on its
# output) must read, by the SAME user that actually runs this cron (algo_prod). Deterministic
# os.access() check, not an LLM remembering to look - this job already runs AS algo_prod, so
# os.access() here is the real answer, not a simulation. Caught the exact failure class twice
# live on 2026-11-11/12 (a root-owned edit silently stripped algo_prod's read access, found
# only hours later during market hours) - this makes it fail LOUD at 07:0x instead.
CRITICAL_FILES_FOR_ALGO_PROD = [
    PYTHON_TRADER / "Shoonya_oAuthAPI-py/GetAuthcode.py",
    PYTHON_TRADER / "Shoonya_oAuthAPI-py/cred.yml",
    PYTHON_TRADER / "Shoonya_oAuthAPI-py/api_helper.py",
    Path(__file__).resolve(),
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(message)s",
    handlers=[
        logging.FileHandler(
            Path(__file__).parent
            / "logs"
            / f"token_refresh_{datetime.now().strftime('%Y%m%d')}.log"
        ),
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger("TokenRefresh")


def refresh_flattrade():
    """Refresh Flattrade token via auto-OAuth script"""
    logger.info("=" * 70)
    logger.info("FLATTRADE TOKEN REFRESH")
    logger.info("=" * 70)

    script = PYTHON_TRADER / "get_flattrade_token_auto.py"
    if not script.exists():
        logger.error(f"Flattrade script not found: {script}")
        return False

    try:
        logger.info(f"Running: {script}")
        result = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(PYTHON_TRADER),
            capture_output=True,
            text=True,
            timeout=300,
        )

        logger.info(f"Exit code: {result.returncode}")
        if result.stdout:
            logger.info("STDOUT:")
            logger.info(result.stdout)
        if result.stderr:
            logger.warning("STDERR:")
            logger.warning(result.stderr)

        if result.returncode == 0:
            # Check if token was written (new format: access_token, auth_code)
            token_file = PYTHON_TRADER / "tokens.json"
            if token_file.exists():
                with open(token_file, "r") as f:
                    tokens = json.load(f)
                    if "access_token" in tokens and "auth_code" in tokens:
                        logger.info(
                            f"✅ Flattrade token refreshed: {tokens.get('user_id', 'FT055702')} "
                            f"(exchange: {'OK' if tokens.get('exchange_ok') else tokens.get('exchange_error', 'N/A')})"
                        )
                        return True
            logger.warning("Token file not updated or new format missing")
            return False
        else:
            logger.error(f"Script failed with exit code {result.returncode}")
            return False

    except subprocess.TimeoutExpired:
        logger.error("Flattrade refresh timeout (300s exceeded)")
        return False
    except Exception as e:
        logger.error(f"Flattrade refresh error: {e}")
        return False


def refresh_shoonya():
    """Refresh Shoonya token via GetAuthcode.py"""
    logger.info("=" * 70)
    logger.info("SHOONYA TOKEN REFRESH")
    logger.info("=" * 70)

    script = PYTHON_TRADER / "Shoonya_oAuthAPI-py/GetAuthcode.py"
    if not script.exists():
        logger.error(f"Shoonya script not found: {script}")
        return False

    try:
        logger.info(f"Running: {script}")
        result = subprocess.run(
            [sys.executable, str(script)],
            cwd=str(PYTHON_TRADER / "Shoonya_oAuthAPI-py"),
            capture_output=True,
            text=True,
            timeout=300,
        )

        logger.info(f"Exit code: {result.returncode}")
        if result.stdout:
            logger.info("STDOUT:")
            logger.info(result.stdout)
        if result.stderr:
            logger.warning("STDERR:")
            logger.warning(result.stderr)

        if result.returncode == 0:
            # Check if cred.yml was updated
            cred_file = PYTHON_TRADER / "Shoonya_oAuthAPI-py/cred.yml"
            if cred_file.exists():
                mtime = datetime.fromtimestamp(cred_file.stat().st_mtime)
                age_seconds = (datetime.now() - mtime).total_seconds()
                if age_seconds < 300:  # Updated in last 5 minutes
                    logger.info(f"✅ Shoonya credentials refreshed (mtime: {mtime})")
                    return True
            logger.warning("Shoonya cred file not recently updated")
            return False
        else:
            logger.error(f"Script failed with exit code {result.returncode}")
            return False

    except subprocess.TimeoutExpired:
        logger.error("Shoonya refresh timeout (300s exceeded)")
        return False
    except Exception as e:
        logger.error(f"Shoonya refresh error: {e}")
        return False


def verify_critical_file_permissions():
    """Owner rule 11-12: deterministic permission check, runs FIRST (before any refresh
    attempt) so a permission regression is caught even if it would otherwise make the refresh
    itself fail in a confusing way (e.g. FileNotFoundError from a relative-path script that
    can't open its own cred file). This process already runs as the real cron user (algo_prod)
    - os.access(path, os.R_OK) here IS the ground truth for whether algo_prod can read each
    file, not a guess from file mode bits. Returns (all_ok, [failures])."""
    failures = []
    for path in CRITICAL_FILES_FOR_ALGO_PROD:
        try:
            if not path.exists():
                failures.append(f"{path}: does not exist")
            elif not os.access(path, os.R_OK):
                st = path.stat()
                failures.append(f"{path}: NOT READABLE by this process (uid={os.getuid()}) - file uid={st.st_uid} gid={st.st_gid} mode={oct(st.st_mode)[-3:]}")
        except Exception as e:
            failures.append(f"{path}: permission check error: {e}")
    if failures:
        logger.error("CRITICAL FILE PERMISSION CHECK FAILED:")
        for f in failures:
            logger.error(f"  - {f}")
    else:
        logger.info(f"Critical file permission check OK - all {len(CRITICAL_FILES_FOR_ALGO_PROD)} files readable by this process (uid={os.getuid()}).")
    return not failures, failures


def verify_shoonya_live():
    """Owner rule 11-12 (found live, two mornings in a row): refresh_shoonya() above only
    proved GetAuthcode.py exited 0 and touched cred.yml - it never proved the token actually
    WORKS against the broker. Both failures this week (stale password, then a permission
    error) were only discovered live during market hours, hours after the 07:00 cron ran,
    because nothing ever made a real authenticated call with the fresh token. This does: a
    single cheap get_limits() REST call, same credential-injection pattern feed.py already
    uses live (injectOAuthHeader + set_credentials), so a real broker-side failure (expired
    token, wrong product, account issue) surfaces at 07:0x IST - over 2 hours before the 09:15
    market open - instead of being discovered live."""
    try:
        import yaml
        sys.path.insert(0, str(PYTHON_TRADER / "Shoonya_oAuthAPI-py"))
        from api_helper import NorenApiPy
        with open(PYTHON_TRADER / "Shoonya_oAuthAPI-py/cred.yml") as f:
            cred = yaml.safe_load(f)
        api = NorenApiPy()
        api.injectOAuthHeader(cred["Access_token"], cred["UID"], cred["Account_ID"])
        api.set_credentials(cred["Access_token"], cred["UID"], cred["Account_ID"])
        limits = api.get_limits()
        if not limits or (isinstance(limits, dict) and limits.get("stat") == "Not_Ok"):
            logger.error(f"Shoonya live verification FAILED - get_limits() returned: {limits}")
            return False, str(limits)
        logger.info("Shoonya live verification OK - get_limits() succeeded with fresh token.")
        return True, None
    except Exception as e:
        logger.error(f"Shoonya live verification FAILED - exception: {e}")
        return False, str(e)


def verify_shoonya_ws_connects(timeout_sec=15):
    """Owner rule 11-12: get_limits() above proves the REST session works, but the real
    failures both mornings were WS-level (WS close 1008) - REST success does not guarantee
    WS auth succeeds, they are different session types on Shoonya's side. No domestic
    exchange (NSE/BSE/MCX/NCDEX) streams live ticks before 09:00 IST, and GIFT Nifty/SGX
    Nifty are NOT reachable via Shoonya at all (confirmed absent from every exchange master
    file - NSE IFSC is a separate venue this broker doesn't carry) - so there is no real
    pre-market tick to wait for. But start_websocket()+subscribe() still triggers a real
    touchline snapshot packet (previous close/OHLC) via the open callback even outside market
    hours - that round trip IS the thing that failed both mornings, so test exactly that: open,
    subscribe to NIFTY spot (NSE|26000, same token feed.py itself uses), wait briefly for the
    open callback or an explicit ws_auth_failed flag, then close immediately. This runs at
    08:31, well before feed.timer starts feed.py's own session at 09:14 - confirmed no
    collision risk, nothing else holds the one allowed websocket slot at this hour."""
    try:
        import yaml
        sys.path.insert(0, str(PYTHON_TRADER / "Shoonya_oAuthAPI-py"))
        from api_helper import NorenApiPy
        with open(PYTHON_TRADER / "Shoonya_oAuthAPI-py/cred.yml") as f:
            cred = yaml.safe_load(f)
        api = NorenApiPy()
        api.injectOAuthHeader(cred["Access_token"], cred["UID"], cred["Account_ID"])
        api.set_credentials(cred["Access_token"], cred["UID"], cred["Account_ID"])

        opened = {"ok": False, "touchline": None}

        def on_open():
            opened["ok"] = True

        def on_tick(msg):
            if opened["touchline"] is None:
                opened["touchline"] = msg

        api.start_websocket(subscribe_callback=on_tick, socket_open_callback=on_open)
        for _ in range(timeout_sec):
            if opened["ok"] or getattr(api, "ws_auth_failed", False):
                break
            time.sleep(1)

        if getattr(api, "ws_auth_failed", False):
            try:
                api.close_websocket()
            except Exception:
                pass
            logger.error("Shoonya WS verification FAILED - broker rejected session (same WS close 1008 as both live incidents).")
            return False, "WS close 1008 - broker rejected session"

        if not opened["ok"]:
            try:
                api.close_websocket()
            except Exception:
                pass
            logger.error(f"Shoonya WS verification FAILED - socket never opened within {timeout_sec}s.")
            return False, f"no open callback within {timeout_sec}s"

        try:
            api.subscribe("NSE|26000")
        except Exception:
            pass
        time.sleep(2)  # brief window for the initial touchline snapshot packet
        try:
            api.close_websocket()
        except Exception:
            pass

        logger.info(f"Shoonya WS verification OK - socket opened cleanly" + (f", touchline packet received: {opened['touchline']}" if opened["touchline"] else " (no touchline packet within the short window, but open+auth succeeded - not itself a failure)."))
        return True, None
    except Exception as e:
        logger.error(f"Shoonya WS verification FAILED - exception: {e}")
        return False, str(e)


def main():
    logger.info("TOKEN REFRESH JOB — START")
    logger.info(f"Timestamp: {datetime.now().isoformat()}")

    # Owner rule 11-12: runs FIRST, before any refresh attempt - deterministic, not an LLM
    # remembering to check. Catches a permission regression even if it would otherwise surface
    # as a confusing refresh-script error (or not surface until market hours at all).
    perms_ok, perm_failures = verify_critical_file_permissions()

    results = {
        "flattrade": refresh_flattrade(),
        "shoonya": refresh_shoonya() if perms_ok else False,
    }
    if not perms_ok:
        logger.error("Skipped Shoonya refresh attempt - critical file permission check failed above.")

    # Owner rule 11-12: only attempt live verification if the refresh itself reported success -
    # no point calling get_limits() against a token refresh_shoonya() already knows is stale.
    shoonya_live_ok, shoonya_live_err = (True, None)
    if results["shoonya"]:
        shoonya_live_ok, shoonya_live_err = verify_shoonya_live()

    logger.info("=" * 70)
    logger.info("SUMMARY")
    logger.info("=" * 70)
    logger.info(f"Critical file permissions: {'✅ OK' if perms_ok else '❌ FAIL'}")
    logger.info(f"Flattrade: {'✅ OK' if results['flattrade'] else '❌ FAIL'}")
    logger.info(f"Shoonya refresh: {'✅ OK' if results['shoonya'] else '❌ FAIL'}")
    logger.info(f"Shoonya live verification: {'✅ OK' if shoonya_live_ok else '❌ FAIL'}")

    all_ok = perms_ok and all(results.values()) and shoonya_live_ok

    logger.info("=" * 70)
    logger.info("Note: Margin fetch moved to separate 8:00 AM job (margin_calculator.py)")
    logger.info("=" * 70)
    logger.info(f"Overall: {'✅ SUCCESS' if all_ok else '⚠️  PARTIAL/FAIL'}")
    logger.info("=" * 70)

    # Owner rule 11-12 (found live, two mornings in a row - 2026-11-11 stale password,
    # 2026-11-12 root-owned-file permission error): a failed refresh or a token that doesn't
    # actually work both used to sit silent in a log file nobody watches until someone notices
    # missing feed data live during market hours. Alert the instant this job finishes, at
    # ~07:0x IST, over 2 hours before 09:15 open - give a real chance to fix it before the bell.
    if not perms_ok or not results["shoonya"] or not shoonya_live_ok:
        try:
            sys.path.insert(0, str(PROJECT_ROOT))
            from tools.notifications import push_info
            if not perms_ok:
                reason = "file permission regression: " + "; ".join(perm_failures)
            elif not shoonya_live_ok:
                reason = shoonya_live_err
            else:
                reason = "refresh script failed - see token_refresh log"
            push_info(
                f"🚨 Shoonya token refresh FAILED this morning - feed will NOT connect at market "
                f"open without manual intervention. Reason: {reason}. Fix before 09:15 IST."
            )
        except Exception as e:
            logger.error(f"Failed to send Telegram alert for Shoonya token failure: {e}")

    # Exit with code 0 if at least one broker succeeded AND Shoonya (if refreshed) actually works
    sys.exit(0 if (perms_ok and any(results.values()) and shoonya_live_ok) else 1)


def _alert_shoonya_broken(reason: str):
    try:
        sys.path.insert(0, str(PROJECT_ROOT))
        from tools.notifications import push_info
        push_info(
            f"🚨 Shoonya token/feed check FAILED - feed will NOT connect at market open "
            f"without manual intervention. Reason: {reason}. Fix before 09:15 IST."
        )
    except Exception as e:
        logger.error(f"Failed to send Telegram alert: {e}")


def verify_only():
    """Owner rule 11-12: a SECOND, independent checkpoint closer to market open (08:30,
    alongside Crystal's existing pre-market cron - 45 min before the 09:15 bell) that RE-RUNS
    the same permission + live-token checks main() already did at 07:00, without re-running
    the refresh itself. Exists because the 07:00 job only proves things were fine AT 07:00 -
    anything that breaks the file permissions or token between 07:00 and market open (e.g. a
    manual edit, exactly what happened live on 2026-11-12) is otherwise invisible until the
    feed visibly fails to connect during market hours. Deterministic re-check, not a re-trust
    of the morning's result."""
    logger.info("PRE-MARKET VERIFY-ONLY CHECK (08:30 checkpoint) — START")
    perms_ok, perm_failures = verify_critical_file_permissions()
    live_ok, live_err = (False, "skipped - permission check failed first") if not perms_ok else verify_shoonya_live()
    # Owner rule 11-12: WS-level check specifically - REST (get_limits above) succeeding does
    # NOT prove WS auth succeeds, and WS close 1008 is the exact failure both live incidents
    # hit. Safe to run here ONLY because feed.timer doesn't start feed.py's own session until
    # 09:14 - confirmed nothing else holds the one allowed websocket slot at 08:31.
    ws_ok, ws_err = (False, "skipped - earlier check failed first") if not (perms_ok and live_ok) else verify_shoonya_ws_connects()
    logger.info(f"Permissions: {'✅ OK' if perms_ok else '❌ FAIL'} | Live token (REST): {'✅ OK' if live_ok else '❌ FAIL'} | WS connect: {'✅ OK' if ws_ok else '❌ FAIL'}")
    if not perms_ok or not live_ok or not ws_ok:
        reason = "; ".join(perm_failures) if not perms_ok else (live_err if not live_ok else ws_err)
        _alert_shoonya_broken(f"08:30 pre-market checkpoint: {reason}")
        sys.exit(1)
    logger.info("08:30 pre-market checkpoint OK - feed should connect fine at market open.")
    sys.exit(0)


if __name__ == "__main__":
    if "--verify-only" in sys.argv:
        verify_only()
    else:
        main()
