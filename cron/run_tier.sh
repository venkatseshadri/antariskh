#!/bin/bash
# run_tier.sh <tier_name> — generic one-shot tier dispatcher (HALOGEN project).
#
# Reads antariksh/cron/tiers.json for <tier_name>'s config and applies the
# same flock/log skeleton every bespoke cron/*.sh wrapper used to hand-roll,
# then execs that tier's Python entrypoint. Invoked from crontab via
# cron_notify_wrapper.sh, same as every bespoke wrapper today — this script
# does NOT re-implement failure notification, that stays a layer above.
#
#   cron_notify_wrapper.sh <tier_name> /home/trading_ceo/projects/antariksh/cron/run_tier.sh <tier_name>
#
# Exit-0 skip paths (all cron/monitoring-safe, mirror today's semantics):
#   - unknown tier_name          (typo-safe: never breaks the crontab line)
#   - tier "enabled": false      (replaces "comment out the crontab line")
#   - flock contention           (identical to every existing wrapper)

set -euo pipefail

TIER_NAME="${1:?Usage: run_tier.sh <tier_name>}"
DISPATCHER_DIR="$(cd "$(dirname "$0")" && pwd)"
REGISTRY="$DISPATCHER_DIR/tiers.json"

CFG=$(jq -er --arg t "$TIER_NAME" '.[$t] // empty' "$REGISTRY") || {
    echo "run_tier.sh: unknown tier '$TIER_NAME' — check $REGISTRY" >&2
    exit 0
}

ENABLED=$(jq -r '.enabled' <<<"$CFG")
[ "$ENABLED" = "true" ] || exit 0     # deliberately off

REPO=$(jq -r '.repo' <<<"$CFG")
case "$REPO" in
    antariksh) PROJECT_DIR="/home/trading_ceo/projects/antariksh" ;;
    atom)      PROJECT_DIR="/home/trading_ceo/projects/atom" ;;
    *) echo "run_tier.sh: unknown repo '$REPO' for tier '$TIER_NAME'" >&2; exit 1 ;;
esac

PYTHON_BIN="/usr/bin/python3"
ENTRYPOINT=$(jq -r '.entrypoint' <<<"$CFG")
LOG_SUBDIR=$(jq -r '.log_subdir' <<<"$CFG")
LOG_NAME=$(jq -r '.log_name' <<<"$CFG")
LOCK_NAME=$(jq -r '.lock_name' <<<"$CFG")
mapfile -t ARGS < <(jq -r '.args[]' <<<"$CFG")
mapfile -t ENV_PAIRS < <(jq -r '.env | to_entries[] | "\(.key)=\(.value)"' <<<"$CFG")

if [ -n "$LOG_SUBDIR" ]; then
    LOG_FILE="$PROJECT_DIR/logs/$LOG_SUBDIR/${LOG_NAME}_$(date +%Y%m%d).log"
else
    LOG_FILE="$PROJECT_DIR/logs/${LOG_NAME}_$(date +%Y%m%d).log"
fi
LOCK_FILE="$PROJECT_DIR/locks/${LOCK_NAME}.lock"

mkdir -p "$(dirname "$LOG_FILE")" "$(dirname "$LOCK_FILE")"

exec {LOCK_FD}>"$LOCK_FILE"
flock -n "$LOCK_FD" || exit 0

cd "$PROJECT_DIR"
echo "----- $(date '+%F %T') -----" >> "$LOG_FILE"
env "${ENV_PAIRS[@]}" "$PYTHON_BIN" "$ENTRYPOINT" "${ARGS[@]}" >> "$LOG_FILE" 2>&1
