"""Tests for the Sentinel 4.0 72-hour continuous stress & feature probe runner."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent


def _load_stress():
    spec = importlib.util.spec_from_file_location("stress_test_72h", ROOT / "scripts" / "stress_test_72h.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["stress_test_72h"] = mod
    spec.loader.exec_module(mod)
    return mod


def test_evaluate_stress_verdict_detects_vram_leak_or_probe_failure():
    st = _load_stress()
    good_metrics = [
        {"health_ok": True, "unhealthy_containers": [], "gpu": {"vram_used_mb": 1200.0, "temp_c": 54.0}},
        {"health_ok": True, "unhealthy_containers": [], "gpu": {"vram_used_mb": 1280.0, "temp_c": 57.0}},
    ]
    good_probes = [{"passed": True}]
    assert st.evaluate_stress_verdict(good_metrics, good_probes)["verdict"] == "PASSED"

    # VRAM leak > 512 MB triggers FAILED verdict cleanly
    leaky = [
        {"health_ok": True, "unhealthy_containers": [], "gpu": {"vram_used_mb": 1200.0, "temp_c": 54.0}},
        {"health_ok": True, "unhealthy_containers": [], "gpu": {"vram_used_mb": 2100.0, "temp_c": 61.0}},
    ]
    assert st.evaluate_stress_verdict(leaky, good_probes)["verdict"] == "FAILED"

    # Failed feature probe triggers FAILED verdict
    assert st.evaluate_stress_verdict(good_metrics, [{"passed": False}])["verdict"] == "FAILED"

    # Lazy CUDA arena warmup from cold idle -> steady plateau passes cleanly
    warmup_plateau = (
        [{"health_ok": True, "unhealthy_containers": [], "gpu": {"sentinel_vram_mb": 652.0, "temp_c": 45.0}} for _ in range(6)]
        + [{"health_ok": True, "unhealthy_containers": [], "gpu": {"sentinel_vram_mb": 1142.0, "temp_c": 48.0}} for _ in range(6)]
        + [{"health_ok": True, "unhealthy_containers": [], "gpu": {"sentinel_vram_mb": 1184.0, "temp_c": 50.0}} for _ in range(6)]
    )
    warm_verdict = st.evaluate_stress_verdict(warmup_plateau, good_probes)
    assert warm_verdict["verdict"] == "PASSED"
    assert warm_verdict["vram_drift_mb"] == 42.0
    assert warm_verdict["raw_vram_drift_mb"] == 532.0

    # Continuous post-warmup growth (>512 MB in second half) still fails verdict
    steady_leak = (
        [{"health_ok": True, "unhealthy_containers": [], "gpu": {"sentinel_vram_mb": 652.0, "temp_c": 45.0}} for _ in range(6)]
        + [{"health_ok": True, "unhealthy_containers": [], "gpu": {"sentinel_vram_mb": 1142.0 + i * 120.0, "temp_c": 50.0}} for i in range(6)]
    )
    assert st.evaluate_stress_verdict(steady_leak, good_probes)["verdict"] == "FAILED"
    shared_host = [
        {"health_ok": True, "unhealthy_containers": [], "gpu": {"vram_used_mb": 1060.0, "sentinel_vram_mb": 806.0, "temp_c": 45.0}},
        {"health_ok": True, "unhealthy_containers": [], "gpu": {"vram_used_mb": 6605.0, "sentinel_vram_mb": 810.0, "temp_c": 49.0}},
    ]
    verdict = st.evaluate_stress_verdict(shared_host, good_probes)
    assert verdict["verdict"] == "PASSED"
    assert verdict["vram_drift_mb"] == 4.0
