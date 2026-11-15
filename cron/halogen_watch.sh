#!/bin/bash
# halogen_watch.sh — deterministic-first dispatch health monitor for all 10 currently-
# scheduled trading-tier cron jobs (7 tiers.json entries + NEUTRON+/PROTON+'s bespoke
# scripts), uniformly regardless of live-money vs paper status on any given day.
#
# Deterministic pre-check runs every tick (cheap). claude -p is invoked ONLY when the
# pre-check finds something newly FLAGGED, or a still-unresolved FLAGGED job hasn't been
# re-alerted in 30+ minutes (mirrors cron_notify_wrapper.sh's own per-job throttle) — not
# on every tick, to avoid burning tokens on the overwhelmingly common "everything's fine"
# case.
#
# Least-privilege: claude -p runs under halogen_watch_settings.json (no Write/Edit/rm) —
# it only returns a JSON verdict; any resulting action (the one narrow auto-fix case) is
# taken by this script via jq, never by Claude directly.
#
#   5,20,35,50 9-15 * * 1-5  cron_notify_wrapper.sh halogen_watch  .../halogen_watch.sh
#
# HALOGEN_WATCH_DRYRUN=1 → exercise every guardrail but skip the claude -p call.

set -u

REPO=/home/trading_ceo/projects/antariksh
ATOM=/home/trading_ceo/projects/atom
TIERS_JSON="$REPO/cron/tiers.json"
SETTINGS="$REPO/cron/halogen_watch_settings.json"
STATE_FILE="$REPO/cron/.halogen_watch_state.json"
NOTIFY_STATE_DIR="/home/trading_ceo/.cron_notify_state"

LOG_DIR="$REPO/logs"
DAY=$(TZ=Asia/Kolkata date +%Y%m%d)
LOG="$LOG_DIR/halogen_watch_$DAY.log"
LOCK=/tmp/halogen_watch.lock
CAP_FILE="$LOG_DIR/.halogen_watch_count_$DAY"
PAUSE="$LOG_DIR/.halogen_watch_paused"

PER_DAY_CAP=30
RUN_TIMEOUT=300
REALERT_AFTER_SEC=1800

CLAUDE=/root/.local/bin/claude
GATE="$REPO/cron/check_market_hours.sh"

RALPH_ENV_FILE="${RALPH_ENV_FILE:-/home/trading_ceo/projects/brahmand/.env}"

# Legacy tiers.json jobs deliberately disabled (superseded by OOP projects/{neutron,
# hydrogen} paths, not an accidental/unnoticed pause) -- exempt from DISABLED alerting
# entirely so halogen_watch stops re-flagging a known, intentional, permanent state as
# needing human attention every run. Add a job here ONLY when its disablement is a
# deliberate, durable decision (not "paused for today") -- transient pauses should still
# alert normally so they don't get silently forgotten.
DISABLED_EXEMPT=(
    "hydrogen_ic_pilot_orbiter_nifty"      # superseded by projects/hydrogen
    "hydrogen_ic_pilot_orbiter_sensex"     # superseded by projects/hydrogen
    "weekly_ic_pilot"                      # superseded by projects/neutron
    "weekly_ic_pilot_orbiter"              # superseded by projects/neutron
    "monthly_ic_pilot"                     # superseded by projects/neutron
)
_is_disabled_exempt() {
    local j="$1"
    for e in "${DISABLED_EXEMPT[@]}"; do [ "$e" = "$j" ] && return 0; done
    return 1
}

mkdir -p "$LOG_DIR"
log() { echo "[$(date -Is)] $*" >> "$LOG"; }

if [ -f "$RALPH_ENV_FILE" ]; then set -a; . "$RALPH_ENV_FILE"; set +a; fi

_notify() {
    local msg="$1"
    # MUTED_BY_CEO 2026-10-28: Telegram notifications scoped to Jarvis/Jeeves
    # only. halogen_watch still runs and still LOGS everything to $LOG as
    # before - just no longer pings Telegram. Flip back on by restoring the
    # python3 block below if needed.
    log "[muted-telegram] $msg"
}
_notify_DISABLED_ORIGINAL() {
    local msg="$1"
    /usr/bin/python3 -c "
import sys; sys.path.insert(0,'/home/trading_ceo/projects/brahmand')
from notify import send_telegram
send_telegram('''$msg''', dedupe_key='halogen_watch', throttle_min=0)
" 2>/dev/null || true
}

# --- kill switch ---
[ -e "$PAUSE" ] && { log "paused — skip"; exit 0; }

# --- runs ONLY while the market is live (inverted from claude_review_loop.sh) ---
if [ -x "$GATE" ]; then
    "$GATE" NSE >/dev/null 2>&1 || { log "market not live — skip"; exit 0; }
else
    log "market gate missing ($GATE) — fail-closed, skip"; exit 0
fi

# --- single instance ---
exec 9>"$LOCK"
/usr/bin/flock -n 9 || { log "already running — skip"; exit 0; }

# --- per-day cap ---
count=$(cat "$CAP_FILE" 2>/dev/null || echo 0)
if [ "$count" -ge "$PER_DAY_CAP" ]; then log "per-day cap $PER_DAY_CAP reached — skip"; exit 0; fi

# ── job list: name -> "project_dir|log_path|notify_job_name|is_tiers_json" ─────────────
declare -A JOB_INFO
for tier in $(jq -r 'keys[]' "$TIERS_JSON"); do
    repo=$(jq -r --arg t "$tier" '.[$t].repo' "$TIERS_JSON")
    subdir=$(jq -r --arg t "$tier" '.[$t].log_subdir' "$TIERS_JSON")
    lname=$(jq -r --arg t "$tier" '.[$t].log_name' "$TIERS_JSON")
    case "$repo" in antariksh) pd="$REPO";; atom) pd="$ATOM";; *) continue;; esac
    if [ -n "$subdir" ]; then logpath="$pd/logs/$subdir/${lname}_${DAY}.log"; else logpath="$pd/logs/${lname}_${DAY}.log"; fi
    
    # Exclude MCX because it doesn't run during 9-15 when halogen_watch is active
    if [ "$tier" = "atom_mcx" ]; then continue; fi
    
    JOB_INFO["$tier"]="$pd|$logpath|$tier|1"
done
# run_monthly_neutron_nifty.sh: renamed+relocated 2026-09-02 from
# run_monthly_ic_pilot_orbiter_nifty.sh (antariksh/cron/) to
# projects/neutron/cron/ -- "orbiter" was leftover naming from a defunct,
# unrelated project. See docs/neutron_oop_refactor.md.
NEUTRON_REPO=/home/trading_ceo/projects/neutron
JOB_INFO["run_monthly_neutron_nifty.sh"]="$NEUTRON_REPO|$NEUTRON_REPO/logs/neutron/monthly_neutron_nifty_cron_${DAY}.log|run_monthly_neutron_nifty.sh|0"
# run_monthly_ic_pilot_orbiter_sensex.sh: NOT renamed -- disabled since
# 2026-08-29 ("SENSEX neutron should not run"), still at its old antariksh
# path, untouched by the 2026-09-02 NIFTY rename.

# ── deterministic pre-check ─────────────────────────────────────────────────────────────
declare -A CUR_STATUS
declare -A CUR_DETAIL
NOW_EPOCH=$(date +%s)

for job in "${!JOB_INFO[@]}"; do
    IFS='|' read -r pd logpath notify_name is_tj <<< "${JOB_INFO[$job]}"
    status="OK"; detail=""
    exempt_skip=0

    # Check enabled=false FIRST (tiers.json jobs only) — this is the root cause of any
    # resulting log staleness, so it must win over the generic STALE check below, not the
    # other way round, or the actionable "disabled, maybe re-enable" signal never surfaces.
    if [ "$is_tj" = "1" ]; then
        enabled=$(jq -r --arg t "$job" '.[$t].enabled' "$TIERS_JSON")
        if [ "$enabled" != "true" ]; then
            if _is_disabled_exempt "$job"; then
                # Deliberately/durably disabled -- OK and skip ALL further checks
                # (log-staleness, error-in-log, alert-window) below, since none of
                # those are meaningful for a job that never runs by design.
                status="OK"; detail=""; exempt_skip=1
            else
                status="DISABLED"; detail="tiers.json enabled=false for $job"
            fi
        fi
    fi

    if [ "$exempt_skip" = "0" ] && [ "$status" = "OK" ]; then
        if [ ! -f "$logpath" ]; then
            status="STALE"; detail="no log file yet today: $logpath"
        else
            mtime=$(stat -c %Y "$logpath" 2>/dev/null || echo 0)
            age=$((NOW_EPOCH - mtime))
            if [ "$age" -gt 1200 ]; then
                status="STALE"; detail="log not updated in ${age}s (>20min): $logpath"
            elif tail -30 "$logpath" 2>/dev/null | grep -qE "Traceback|Error"; then
                status="ERROR_IN_LOG"; detail="Traceback/Error in tail of $logpath"
            fi
        fi
    fi

    # cron_notify_wrapper.sh:17 does `echo "$JOB_NAME" | tr -c 'a-zA-Z0-9_.-' '_'` — echo's
    # trailing newline isn't in the allowed set, so tr turns it into a literal trailing "_"
    # before ".last_alert" on every real alert file (verified on disk, e.g.
    # "run_atom_paper.sh_.last_alert", not "run_atom_paper.sh.last_alert"). Match that exactly.
    alert_file="$NOTIFY_STATE_DIR/${notify_name}_.last_alert"
    if [ -f "$alert_file" ] && [ "$status" = "OK" ]; then
        alert_ts=$(cat "$alert_file" 2>/dev/null || echo 0)
        if [ "$((NOW_EPOCH - alert_ts))" -lt 900 ]; then
            status="FAILURE_ALERT"; detail="cron_notify_wrapper alert fired recently for $notify_name"
        fi
    fi

    CUR_STATUS["$job"]="$status"
    CUR_DETAIL["$job"]="$detail"
done

# ── diff against stored state, decide who needs LLM attention ──────────────────────────
[ -f "$STATE_FILE" ] || echo '{}' > "$STATE_FILE"
NEEDS_LLM=""
RECOVERED=""

for job in "${!CUR_STATUS[@]}"; do
    cur="${CUR_STATUS[$job]}"
    prev_status=$(jq -r --arg j "$job" '.[$j].status // "OK"' "$STATE_FILE")
    prev_alert_ts=$(jq -r --arg j "$job" '.[$j].last_alerted_ts // 0' "$STATE_FILE")

    if [ "$cur" = "OK" ]; then
        [ "$prev_status" != "OK" ] && RECOVERED="$RECOVERED $job"
        continue
    fi
    if [ "$prev_status" = "OK" ]; then
        NEEDS_LLM="$NEEDS_LLM $job"
    elif [ "$((NOW_EPOCH - prev_alert_ts))" -ge "$REALERT_AFTER_SEC" ]; then
        NEEDS_LLM="$NEEDS_LLM $job"
    fi
done

for job in $RECOVERED; do
    log "RECOVERED: $job"
    _notify "✅ [halogen_watch] $job recovered — back to OK."
done

NEEDS_LLM=$(echo "$NEEDS_LLM" | xargs -n1 2>/dev/null | sort -u | xargs)
if [ -z "$NEEDS_LLM" ]; then
    log "all jobs OK or already-alerted-within-window — no LLM call"
    NEW_STATE=$(jq -n --argjson old "$(cat "$STATE_FILE")" '$old')
    for job in "${!CUR_STATUS[@]}"; do
        NEW_STATE=$(echo "$NEW_STATE" | jq --arg j "$job" --arg s "${CUR_STATUS[$job]}" \
            '.[$j].status = $s')
    done
    echo "$NEW_STATE" > "$STATE_FILE"
    exit 0
fi

log "NEEDS_LLM: $NEEDS_LLM"

if [ "${HALOGEN_WATCH_DRYRUN:-0}" = "1" ]; then
    log "DRYRUN: would call claude -p for:$NEEDS_LLM"
    log "DRYRUN: settings=$([ -f "$SETTINGS" ] && echo present || echo MISSING) claude=$([ -x "$CLAUDE" ] && echo ok || echo MISSING) flock=held cap=$count/$PER_DAY_CAP"
    exit 0
fi

echo $((count + 1)) > "$CAP_FILE"

# ── build evidence block for only the flagged jobs ──────────────────────────────────────
EVIDENCE=""

# ── Deterministic Ledger Audit (Watcher V2) ─────────────────────────────────────────────
AUDIT_JSON=$(/usr/bin/python3 /home/trading_ceo/projects/compass/audit_logic.py 2>/dev/null)
AUDIT_STATUS=$(echo "$AUDIT_JSON" | jq -r '.status // "OK"')
if [ "$AUDIT_STATUS" = "ATTENTION" ]; then
    AUDIT_ISSUES=$(echo "$AUDIT_JSON" | jq -r '.issues[]?')
    _notify "🔴 [halogen_watch] Watcher V2 Mathematical Ledger Breaches:
$AUDIT_ISSUES"
    EVIDENCE+="- Watcher V2 Anomaly: $AUDIT_ISSUES"$'
'
fi

for job in $NEEDS_LLM; do
    EVIDENCE+="- job=$job status=${CUR_STATUS[$job]} detail: ${CUR_DETAIL[$job]}"$'\n'
done

PROMPT="You are monitoring a live options trading system's cron dispatch health. Some \
scheduled trading-tier jobs were deterministically flagged this tick (evidence below, \
already gathered — you have read-only tools if you need to check a log yourself, but you \
cannot edit/write/rm anything).

FLAGGED JOBS:
$EVIDENCE

YOUR TASK: for each flagged job, give a 1-2 sentence root-cause diagnosis. The ONLY \
self-correcting action available to you is 'reenable_tier': if (and only if) a job's status \
is DISABLED (tiers.json enabled=false) and nothing else in the evidence suggests this was a \
deliberate pause (no other context indicating an intentional stop), you may recommend \
re-enabling it by name. For every other status (STALE, ERROR_IN_LOG, FAILURE_ALERT) do NOT \
recommend any fix — a human must diagnose those; just explain what you see.

End your ENTIRE response with a JSON block (no markdown fences) on the final lines:
{\"overall\": \"ATTENTION\", \"issues\": [{\"job\": \"...\", \"status\": \"...\", \"diagnosis\": \"...\"}], \"reenable_tier\": null|\"tier_name\"}"

# claude binary lives under /root/.local/share/claude/... which is 0700 root-
# only (root:root, drwx------ on /root/.local/share) -- trading_ceo cannot
# traverse into it directly (rc=126 "permission denied", not "not found").
# Rather than loosening /root's permissions (would expose unrelated root-
# owned config/credentials under .local/share), run the read-only claude -p
# diagnosis call via passwordless sudo (trading_ceo has NOPASSWD ALL) --
# scoped to exactly this command, same --settings sandbox applies regardless
# of invoking UID.
/usr/bin/timeout "$RUN_TIMEOUT" sudo -n "$CLAUDE" -p "$PROMPT" \
    --settings "$SETTINGS" --strict-mcp-config >> "$LOG" 2>&1
rc=$?
log "claude -p end rc=$rc"

VERDICT_JSON=$(/usr/bin/python3 - <<PYEOF 2>/dev/null || echo '{}'
import re, json
log = open("$LOG").read()
matches = list(re.finditer(r'\{"overall"[^\n]*\}', log, re.DOTALL))
if matches:
    try:
        obj = json.loads(matches[-1].group())
        print(json.dumps(obj))
    except Exception:
        print("{}")
else:
    print("{}")
PYEOF
)
log "parsed verdict: $VERDICT_JSON"

REENABLE=$(echo "$VERDICT_JSON" | jq -r '.reenable_tier // empty')
if [ -n "$REENABLE" ] && jq -e --arg t "$REENABLE" 'has($t)' "$TIERS_JSON" >/dev/null 2>&1; then
    jq --arg t "$REENABLE" '.[$t].enabled = true' "$TIERS_JSON" > "${TIERS_JSON}.tmp" \
        && mv "${TIERS_JSON}.tmp" "$TIERS_JSON"
    log "auto-corrected: $REENABLE enabled -> true"
    _notify "🔧 [halogen_watch] auto-corrected: $REENABLE was disabled, re-enabled (config-state only, no code/trading change)."
fi

ISSUES=$(echo "$VERDICT_JSON" | jq -r '.issues[]? | "• \(.job) [\(.status)]: \(.diagnosis)"')
NOTIFIED=0
if [ -n "$ISSUES" ]; then
    _notify "🔴 [halogen_watch] Attention needed:
$ISSUES"
    NOTIFIED=1
fi

# DS review finding (2026-08-10, severity HIGH): if claude -p times out/errors/returns an
# unparseable verdict, VERDICT_JSON is "{}" — ISSUES is then empty, so nothing above fires,
# yet the persist step below would still stamp last_alerted_ts for these jobs, suppressing
# re-alerts for 30 more minutes. That's a monitoring-system outage silently disabling the
# monitor itself — the one failure mode this script exists to prevent. Guaranteed fallback:
# if the LLM path produced no notification at all for a NEEDS_LLM tick, send the raw
# deterministic evidence directly, no diagnosis, so a human is never left silent.
if [ "$NOTIFIED" = "0" ]; then
    log "claude -p produced no usable verdict (rc=$rc) — sending raw evidence fallback"
    _notify "🔴 [halogen_watch] claude -p diagnosis unavailable (rc=$rc) — raw evidence:
$EVIDENCE"
fi

# ── persist state for next tick's dedup diff ─────────────────────────────────────────────
# Refresh the timestamp here rather than reusing the pre-loop NOW_EPOCH — the claude -p call
# above can take up to RUN_TIMEOUT, and last_alerted_ts should reflect when the alert (LLM or
# fallback) actually went out, not when the tick started (DS review finding, medium severity).
ALERT_TS=$(date +%s)
NEW_STATE=$(cat "$STATE_FILE")
for job in "${!CUR_STATUS[@]}"; do
    s="${CUR_STATUS[$job]}"
    if echo "$NEEDS_LLM" | grep -qw "$job"; then
        NEW_STATE=$(echo "$NEW_STATE" | jq --arg j "$job" --arg s "$s" --argjson ts "$ALERT_TS" \
            '.[$j].status = $s | .[$j].last_alerted_ts = $ts')
    else
        NEW_STATE=$(echo "$NEW_STATE" | jq --arg j "$job" --arg s "$s" '.[$j].status = $s')
    fi
done
echo "$NEW_STATE" > "$STATE_FILE"

exit 0
