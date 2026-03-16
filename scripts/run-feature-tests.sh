#!/usr/bin/env bash
# ============================================================================
# Sentinel — Feature Test Runner (v1.2.0 new tests)
# ============================================================================
# Runs the 155 new backend tests added for v1.2.0 features and logs results.
# Scheduled by cron at 9:22 AM and 3:22 PM (after review completes).
# ============================================================================

set -euo pipefail

PROJECT_DIR="/opt/sentinel"
RESULTS_DIR="${PROJECT_DIR}/Tests/DailyTests/features"
VENV="${PROJECT_DIR}/venv/bin"
TIMESTAMP=$(date +%Y-%m-%d_%H%M)
LOG_FILE="${RESULTS_DIR}/backend_features_${TIMESTAMP}.log"

mkdir -p "$RESULTS_DIR"

echo "============================================================================" | tee "$LOG_FILE"
echo "SENTINEL FEATURE TEST RUN — $(date)" | tee -a "$LOG_FILE"
echo "============================================================================" | tee -a "$LOG_FILE"

cd "$PROJECT_DIR"

FEATURE_TESTS=(
    tests/test_scheduler_service.py
    tests/test_nl_search_service.py
    tests/test_face_recognition_service.py
    tests/test_digest_service.py
    tests/test_heatmap_service.py
    tests/test_timelapse_service.py
    tests/test_analytics_api.py
    tests/test_search_api.py
    tests/test_schedules_api.py
    tests/test_digest_api.py
    tests/test_heatmap_api.py
    tests/test_incidents_api.py
    tests/test_alpr_api.py
    tests/test_faces_api.py
    tests/test_nl_search_api.py
    tests/test_timelapse_api.py
)

${VENV}/python -m pytest "${FEATURE_TESTS[@]}" -v --tb=short 2>&1 | tee -a "$LOG_FILE"
EXIT_CODE=${PIPESTATUS[0]}

echo "" | tee -a "$LOG_FILE"
echo "============================================================================" | tee -a "$LOG_FILE"
if [ $EXIT_CODE -eq 0 ]; then
    echo "RESULT: ALL FEATURE TESTS PASSED" | tee -a "$LOG_FILE"
else
    echo "RESULT: FEATURE TESTS FAILED (exit code ${EXIT_CODE})" | tee -a "$LOG_FILE"
fi
echo "Log: ${LOG_FILE}" | tee -a "$LOG_FILE"
echo "============================================================================" | tee -a "$LOG_FILE"

exit $EXIT_CODE
