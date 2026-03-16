#!/usr/bin/env bash
# ============================================================================
# Sentinel — Legacy Test Runner
# ============================================================================
# Runs the original 154 pre-v1.2.0 backend tests and logs results.
# Scheduled by cron at 9:17 AM and 3:17 PM (after review completes).
# ============================================================================

set -euo pipefail

PROJECT_DIR="/opt/sentinel"
RESULTS_DIR="${PROJECT_DIR}/Tests/DailyTests/legacy"
VENV="${PROJECT_DIR}/venv/bin"
TIMESTAMP=$(date +%Y-%m-%d_%H%M)
LOG_FILE="${RESULTS_DIR}/legacy_tests_${TIMESTAMP}.log"

mkdir -p "$RESULTS_DIR"

echo "============================================================================" | tee "$LOG_FILE"
echo "SENTINEL LEGACY TEST RUN — $(date)" | tee -a "$LOG_FILE"
echo "============================================================================" | tee -a "$LOG_FILE"

cd "$PROJECT_DIR"

LEGACY_TESTS=(
    tests/test_adaptive.py
    tests/test_admin.py
    tests/test_alert_engine.py
    tests/test_api_alerts.py
    tests/test_api_cameras.py
    tests/test_auth.py
    tests/test_camera_profiles.py
    tests/test_config.py
    tests/test_constants.py
    tests/test_counter.py
    tests/test_false_positives.py
    tests/test_license.py
    tests/test_logging.py
    tests/test_migration.py
    tests/test_models.py
    tests/test_models_base.py
    tests/test_notifications.py
    tests/test_parking.py
    tests/test_profile_templates.py
    tests/test_profiles_api.py
    tests/test_security.py
    tests/test_storage.py
    tests/test_tracker.py
    tests/test_watchdog.py
    tests/test_zones.py
    tests/test_zones_profile.py
)

${VENV}/python -m pytest "${LEGACY_TESTS[@]}" -v --tb=short 2>&1 | tee -a "$LOG_FILE"
EXIT_CODE=${PIPESTATUS[0]}

echo "" | tee -a "$LOG_FILE"
echo "============================================================================" | tee -a "$LOG_FILE"
if [ $EXIT_CODE -eq 0 ]; then
    echo "RESULT: ALL LEGACY TESTS PASSED" | tee -a "$LOG_FILE"
else
    echo "RESULT: LEGACY TESTS FAILED (exit code ${EXIT_CODE})" | tee -a "$LOG_FILE"
fi
echo "Log: ${LOG_FILE}" | tee -a "$LOG_FILE"
echo "============================================================================" | tee -a "$LOG_FILE"

exit $EXIT_CODE
