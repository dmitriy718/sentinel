"""Tests for the Sentinel live node vitals dashboard & AI handoff prompt generator."""

from __future__ import annotations

from scripts.stress_dashboard import build_ai_prompt, compute_checkin_deltas


def test_build_ai_prompt_includes_key_vitals_and_anomalies():
    sample = {
        "hostname": "homeserv",
        "collected_at": "2026-12-17T21:10:00Z",
        "runner_alive": True,
        "runner_pid": "1516067",
        "collector_rtt_ms": 142.3,
        "status": {
            "elapsed_hours": 1.25,
            "target_hours": 72.0,
            "verdict_so_far": {
                "verdict": "PASSED",
                "feature_probe_runs": 5,
                "failed_probe_runs": 0,
                "api_failures": 0,
                "unhealthy_events": 0,
                "vram_drift_mb": 4.0,
                "max_gpu_temp_c": 47.0,
            },
        },
        "api_health": {"ok": True, "version": "4.0.0", "latency_ms": 3.1},
        "gpu": {
            "name": "NVIDIA GeForce RTX 5060 Laptop GPU",
            "temp_c": 46.0,
            "gpu_util_pct": 12.0,
            "vram_used_mb": 1064.0,
            "vram_total_mb": 8151.0,
            "power_w": 23.0,
            "power_limit_w": 95.0,
            "sm_clock_mhz": 1800.0,
        },
        "host": {
            "cores": 16,
            "load_1m": 0.42,
            "load_5m": 0.38,
            "load_15m": 0.31,
            "ram_used_mb": 4200.0,
            "ram_total_mb": 32000.0,
            "ram_pct": 13.1,
            "uptime_hours": 500.0,
            "disks": [{"mount": "/", "used_gb": 120.0, "total_gb": 900.0, "used_pct": 13.3}],
        },
        "sentinel_db": {
            "cameras_online": 2,
            "cameras_total": 2,
            "alerts_last_1h": 12,
            "alerts_total": 1140,
            "faces_enrolled": 1,
            "face_scans_total": 220,
            "face_scans_recognized": 140,
            "face_distinct_since_checkin": 3,
            "patterns_total": 820,
            "merkle_seals_total": 1145,
            "incidents_total": 3,
        },
        "pipeline": {
            "live_stats": {"cameras": {"1": {"connected": True, "reader_fps": 15.0}}},
            "pattern_metrics": {"crops_posed_total": "24000", "crops_posed_per_s": "11.5", "pose_ms_p50": "5.5", "loop_p95_ms": "38.0", "suppressed_cooldown": "810"},
            "face_metrics": {"crops_consumed": "100", "recognized": "45", "uncertain": "20", "novel": "6"},
            "gpu_ledger": {"p2_face_kernels_total": 6000},
        },
        "checkin_baseline": {
            "saved_at": "2026-12-17T17:10:00+00:00",
            "counters": {"inference_poses": 18000, "face_scans_db": 190, "alerts_total": 1120},
        },
        "containers": [
            {"name": "sentinel-e2e-api-1", "cpu": "0.5%", "mem_usage": "120MiB / 512MiB", "status": "Up 10m (healthy)", "restarts": 0, "oom_killed": False},
        ],
        "probe_history": [
            {"ts": "2026-12-17T21:05:00Z", "total": 16, "checks": {"health": True, "acoustic_doa_fft": True}, "failed_checks": []},
        ],
        "log_error_hits": {"api": 0},
    }
    deltas = compute_checkin_deltas(sample)
    assert deltas["deltas"]["inference_poses"] == 6000
    assert deltas["deltas"]["face_scans_db"] == 30
    assert deltas["deltas"]["alerts_total"] == 20
    sample["checkin"] = deltas

    prompt = build_ai_prompt(sample, user_note="Checking 1h soak progress", focus="routine")
    assert "homeserv" in prompt
    assert "1.25h / 72.0h" in prompt
    assert "NVIDIA GeForce RTX 5060 Laptop GPU" in prompt
    assert "Checking 1h soak progress" in prompt
    assert "failed=none" in prompt
    assert "inference_poses=24000 (+6000)" in prompt
    assert "distinct_since_checkin=3" in prompt
