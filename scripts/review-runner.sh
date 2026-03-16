#!/usr/bin/env bash
# ============================================================================
# Sentinel — Automated Codebase Review Runner
# ============================================================================
# Invoked by cron at 8:03 AM and 2:03 PM daily.
# Launches Claude Code CLI to perform a full codebase review, fix issues,
# and log results to Tests/DailyTests/reviews/.
#
# Usage:  ./scripts/review-runner.sh [morning|afternoon]
# ============================================================================

set -euo pipefail

export NVM_DIR="$HOME/.nvm"
[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"

PROJECT_DIR="/opt/sentinel"
RESULTS_DIR="${PROJECT_DIR}/Tests/DailyTests/reviews"
LABEL="${1:-manual}"
TODAY=$(date +%Y-%m-%d)
TIMESTAMP=$(date +"%Y-%m-%d %H:%M:%S")
LOG_FILE="${RESULTS_DIR}/${LABEL}_review_${TODAY}.log"
RESULTS_FILE="${RESULTS_DIR}/${LABEL}_review_${TODAY}.md"

mkdir -p "$RESULTS_DIR"

exec > >(tee -a "$LOG_FILE") 2>&1

echo "============================================================================"
echo "SENTINEL CODEBASE REVIEW — ${LABEL}"
echo "Started: ${TIMESTAMP}"
echo "============================================================================"

if ! command -v claude &>/dev/null; then
    echo "ERROR: 'claude' CLI not found."
    exit 1
fi

REVIEW_PROMPT="Execute a comprehensive codebase review of the Sentinel project at ${PROJECT_DIR}. Today is $(date +'%B %d, %Y'), this is the ${LABEL} review.

Write ALL findings and actions to ${RESULTS_FILE}.

PHASE 1 — BACKEND REVIEW:
- Review sentinel/api/ for: security vulnerabilities (injection, auth bypass, IDOR), missing validation, error handling gaps, logic errors
- Review sentinel/services/ for: race conditions, resource leaks, incorrect algorithms, missing error handling
- Review sentinel/models/ for: schema issues, missing constraints

PHASE 2 — FRONTEND REVIEW:
- Review sentinel/web/static/ assets for any issues
- Check for XSS risks, missing error states

PHASE 3 — FIX ISSUES:
- Fix every issue found — do NOT just report them
- For each fix, note: file, line, what was wrong, what you changed

PHASE 4 — VERIFY:
- Run: cd ${PROJECT_DIR} && ${PROJECT_DIR}/venv/bin/python -m pytest tests/ -x -q
- Confirm all 309+ backend tests pass

PHASE 5 — LOG RESULTS:
Write the full review report to ${RESULTS_FILE} with:
# Sentinel ${LABEL^} Review — ${TODAY}
## Issues Found
## Fixes Applied
## Verification Results
## Summary

If fixes were made, commit with: git add -A && git commit -m 'Review fix: [description]'
If no issues found, still write 'No issues found — all checks passed'."

cd "$PROJECT_DIR"
claude --print --dangerously-skip-permissions "$REVIEW_PROMPT" 2>&1 || {
    EXIT_CODE=$?
    echo "ERROR: Claude exited with code ${EXIT_CODE}" >&2
    exit $EXIT_CODE
}

echo "============================================================================"
echo "REVIEW COMPLETE — ${LABEL} — $(date +'%H:%M:%S')"
echo "Results: ${RESULTS_FILE}"
echo "============================================================================"
