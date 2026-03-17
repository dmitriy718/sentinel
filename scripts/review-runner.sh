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

CRITICAL RULE — ZERO DEFERRAL POLICY:
You MUST fix EVERY issue you find. No exceptions. No 'noted for later.' No 'deferred to planned work.' No 'low priority, skip.' ALL severity levels — CRITICAL, HIGH, MEDIUM, LOW, INFO — get fixed in THIS run. The review is NOT complete until fixes applied equals issues found. If you find 21 issues, you ship 21 fixes. Noting an issue without fixing it is a failure.

CRITICAL RULE — LEAVE IT BETTER THAN YOU FOUND IT:
If the state of the codebase is the same or worse after your review than before, you failed. Every review must leave the project measurably better: fewer bugs, tighter security, cleaner code, more coverage, better performance. If you touch a file and see something wrong — even outside your task scope — fix it. Before vs. after is the only success metric.

PHASE 1 — BACKEND REVIEW:
- Review sentinel/api/ for: security vulnerabilities (injection, auth bypass, IDOR), missing validation, error handling gaps, logic errors
- Review sentinel/services/ for: race conditions, resource leaks, incorrect algorithms, missing error handling
- Review sentinel/models/ for: schema issues, missing constraints, missing indexes

PHASE 2 — FRONTEND REVIEW:
- Review sentinel/web/static/ assets for any issues
- Check for XSS risks, missing error states

PHASE 3 — FIX ALL ISSUES (mandatory — every single one):
- Fix every issue found — do NOT just report them
- For each fix, note: file, line, what was wrong, what you changed
- You must also copy fixed files to the root-level mirror: cp sentinel/api/X.py api/X.py (the Jetson has duplicate paths)

PHASE 4 — VERIFY:
- Run: cd ${PROJECT_DIR} && ${PROJECT_DIR}/venv/bin/python -m pytest tests/ -x -q
- Confirm all 313+ backend tests pass

PHASE 5 — LOG RESULTS:
Write the full review report to ${RESULTS_FILE} with:
# Sentinel ${LABEL^} Review — ${TODAY}
## Issues Found (N total)
## Fixes Applied (must equal N)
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
