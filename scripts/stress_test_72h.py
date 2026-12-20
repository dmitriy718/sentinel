#!/usr/bin/env python3
"""Sentinel 4.0.0 Continuous 72-Hour Recorded Stress & All-Feature Verification Runner.

Monitors container health, GPU VRAM/thermals, live streams, and exercises every Sentinel 4.0
API & inference subsystem on a configurable cadence, recording full JSONL telemetry and a final
pass/fail readiness verdict before public release promotion.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sentinel.version import __version__ as _EXPECTED_VERSION  # noqa: E402



def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _atomic_write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _append_jsonl(path: Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")


def _sentinel_container_pids(prefix: str = "sentinel") -> set[str]:
    docker = shutil.which("docker")
    if not docker:
        return set()
    try:
        names = subprocess.check_output(
            [docker, "ps", "-q", "--filter", f"name={prefix}"],
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            text=True,
        ).split()
        if not names:
            return set()
        pids: set[str] = set()
        for cid in names:
            raw = subprocess.check_output(
                [docker, "top", cid, "-eo", "pid"],
                stderr=subprocess.DEVNULL,
                timeout=4.0,
                text=True,
            )
            for ln in raw.splitlines()[1:]:
                p = ln.strip()
                if p.isdigit():
                    pids.add(p)
        return pids
    except Exception:
        return set()


def sample_nvidia_smi() -> dict[str, Any] | None:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return None
    try:
        raw = subprocess.check_output(
            [
                smi,
                "--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw",
                "--format=csv,noheader,nounits",
            ],
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            text=True,
        ).strip()
        if not raw:
            return None
        parts = [p.strip() for p in raw.splitlines()[0].split(",")]
        sentinel_pids = _sentinel_container_pids("sentinel")
        sentinel_vram_mb: float | None = None
        if sentinel_pids:
            apps_raw = subprocess.check_output(
                [smi, "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                stderr=subprocess.DEVNULL,
                timeout=5.0,
                text=True,
            )
            total_s = 0.0
            matched = 0
            for ln in apps_raw.splitlines():
                ap = [x.strip() for x in ln.split(",")]
                if len(ap) >= 2 and ap[0] in sentinel_pids:
                    try:
                        total_s += float(ap[1])
                        matched += 1
                    except ValueError:
                        pass
            if matched > 0:
                sentinel_vram_mb = round(total_s, 1)
        return {
            "gpu_util_pct": float(parts[0]),
            "vram_used_mb": float(parts[1]),
            "vram_total_mb": float(parts[2]),
            "sentinel_vram_mb": sentinel_vram_mb,
            "temp_c": float(parts[3]),
            "power_w": float(parts[4]) if parts[4] not in {"[N/A]", ""} else None,
        }
    except Exception:
        return None


def sample_docker_containers(prefix: str = "sentinel") -> dict[str, Any]:
    docker = shutil.which("docker")
    if not docker:
        return {"available": False, "containers": []}
    try:
        raw = subprocess.check_output(
            [
                docker,
                "ps",
                "-a",
                "--filter",
                f"name={prefix}",
                "--format",
                "{{.Names}}|{{.Image}}|{{.Status}}",
            ],
            stderr=subprocess.DEVNULL,
            timeout=5.0,
            text=True,
        )
        containers = []
        unhealthy = []
        for line in raw.splitlines():
            if not line.strip():
                continue
            name, image, status_str = (line.split("|", 2) + ["", ""])[:3]
            if "data-init" in name:
                continue
            containers.append({"name": name, "image": image, "status": status_str})
            if not status_str.startswith("Up") or "unhealthy" in status_str.lower():
                unhealthy.append(name)
        return {
            "available": True,
            "count": len(containers),
            "unhealthy": unhealthy,
            "containers": containers,
        }
    except Exception:
        return {"available": False, "containers": []}


def login_token(client: httpx.Client, email: str, password: str) -> str:
    res = client.post("/api/auth/login", json={"email": email, "password": password})
    res.raise_for_status()
    return str(res.json()["access_token"])


def run_all_feature_probes(
    client: httpx.Client,
    *,
    camera_id: int | None = None,
    incident_id: int | None = None,
) -> dict[str, Any]:
    """Exercise all Sentinel 4.0 subsystems cleanly and return per-check booleans."""
    checks: dict[str, bool] = {}
    details: dict[str, str] = {}

    def _record(name: str, fn) -> None:
        try:
            ok, msg = fn()
            checks[name] = bool(ok)
            details[name] = str(msg)
        except Exception as exc:
            checks[name] = False
            details[name] = f"{exc.__class__.__name__}: {exc}"

    _record("health", lambda: ((r := client.get("/api/health")).status_code == 200, f"HTTP {r.status_code}"))
    _record(
        "version_match",
        lambda: (
            (r := client.get("/api/system/info")).status_code == 200 and r.json().get("version") == _EXPECTED_VERSION,
            f"version={r.json().get('version') if r.status_code == 200 else r.status_code}",
        ),
    )
    _record(
        "system_status_and_metrics",
        lambda: (
            client.get("/api/system/status").status_code == 200
            and client.get("/api/metrics/summary").status_code == 200,
            "metrics+status ok",
        ),
    )

    # Resolve an active camera ID if not supplied
    if camera_id is None:
        cams_res = client.get("/api/cameras")
        cams = cams_res.json() if cams_res.status_code == 200 and isinstance(cams_res.json(), list) else []
        camera_id = int(cams[0]["id"]) if cams else None

    if camera_id is not None:
        _record(
            "stream_config_and_live_ticket",
            lambda: (
                client.get("/api/stream/config").status_code == 200
                and client.post("/api/stream/ticket", json={"camera_id": camera_id, "purpose": "live"}).status_code == 200,
                f"cam={camera_id}",
            ),
        )
        _record(
            "inference_trace_and_faces",
            lambda: (
                client.get(f"/api/inference/trace/{camera_id}").status_code == 200
                and client.get("/api/faces/status").status_code == 200,
                "trace+faces ok",
            ),
        )
        _record(
            "acoustic_doa_fft",
            lambda: (
                client.post(
                    "/api/acoustic/doa",
                    json={
                        "camera_id": camera_id,
                        "stereo_pcm_base64": base64.b64encode((b"\x10\x27" * 512) * 2).decode("ascii"),
                        "sample_rate": 16000,
                        "mic_spacing_m": 0.12,
                    },
                ).status_code == 200,
                "gcc_phat_doa ok",
            ),
        )
        _record(
            "reid_handover_predictor",
            lambda: (
                client.post(
                    "/api/reid/predict-handover",
                    json={"camera_id": camera_id, "centroid_xy": [0.95, 0.5], "velocity_xy": [0.1, 0.0]},
                ).status_code == 200,
                "crosscam ok",
            ),
        )
    else:
        _record("stream_config", lambda: (client.get("/api/stream/config").status_code == 200, "no_cam"))

    _record(
        "early_warning_patterns_status",
        lambda: (client.get("/api/patterns/status").status_code == 200, "patterns status ok"),
    )
    _record(
        "pq_and_tpm_quote",
        lambda: (
            client.get("/api/trust/pq-status").status_code == 200
            and client.post("/api/trust/tpm-quote", json={"nonce_hex": os.urandom(16).hex()}).json().get("verified_nonce") is True,
            "pq+tpm ok",
        ),
    )
    _record(
        "federated_dp_status",
        lambda: (client.get("/api/federated/rounds").status_code == 200, "dp_fedavg ok"),
    )
    _record(
        "e2ee_envelopes_list",
        lambda: (client.get("/api/e2ee/envelopes").status_code == 200, "e2ee ok"),
    )
    _record(
        "fleet_ota_list",
        lambda: (client.get("/api/fleet/ota/bundles").status_code == 200, "ota ok"),
    )
    _record(
        "digital_twin_floor_plans",
        lambda: (client.get("/api/digital-twin/floor-plans").status_code == 200, "digital_twin ok"),
    )
    _record(
        "radar_sensors_list",
        lambda: (client.get("/api/sensors/radar").status_code == 200, "radar ok"),
    )
    _record(
        "sdk_v4_stats",
        lambda: (
            (sr := client.get("/api/sdk/stats")).status_code == 200 and sr.json().get("generator_version") == _EXPECTED_VERSION,
            f"sdk={sr.json().get('generator_version') if sr.status_code == 200 else sr.status_code}",
        ),
    )

    if incident_id is not None:
        _record(
            "replay_timeline_and_vlm_gate",
            lambda: (
                client.get(f"/api/incidents/{incident_id}/replay-timeline").status_code == 200
                and client.post(f"/api/incidents/{incident_id}/vlm-triage").status_code == 200,
                f"inc={incident_id}",
            ),
        )

    all_passed = all(checks.values()) and len(checks) >= 10
    return {
        "ts": _utc_iso(),
        "passed": all_passed,
        "total": len(checks),
        "failed_checks": [k for k, v in checks.items() if not v],
        "checks": checks,
        "details": details,
    }


def evaluate_stress_verdict(
    metrics_rows: list[dict[str, Any]],
    probe_rows: list[dict[str, Any]],
    *,
    max_vram_drift_mb: float = 512.0,
    max_vram_ceiling_mb: float = 3072.0,
) -> dict[str, Any]:
    """Compute final pass/fail verdict cleanly from recorded telemetry & feature probes."""
    if not metrics_rows or not probe_rows:
        return {"verdict": "FAILED", "reason": "Insufficient recorded telemetry or probes"}

    api_failures = sum(1 for r in metrics_rows if not r.get("health_ok"))
    unhealthy_events = sum(1 for r in metrics_rows if r.get("unhealthy_containers"))
    probe_failures = [r for r in probe_rows if not r.get("passed")]

    sentinel_vram_samples = [
        float(r["gpu"]["sentinel_vram_mb"])
        for r in metrics_rows
        if r.get("gpu") and r["gpu"].get("sentinel_vram_mb") is not None
    ]
    vram_samples = (
        sentinel_vram_samples
        if sentinel_vram_samples
        else [float(r["gpu"]["vram_used_mb"]) for r in metrics_rows if r.get("gpu") and r["gpu"].get("vram_used_mb") is not None]
    )
    raw_vram_drift = (max(vram_samples) - min(vram_samples)) if len(vram_samples) >= 2 else 0.0
    steady_window = vram_samples[len(vram_samples) // 2 :] if len(vram_samples) >= 10 else vram_samples
    steady_vram_drift = (max(steady_window) - min(steady_window)) if len(steady_window) >= 2 else 0.0
    max_vram_mb = max(vram_samples, default=0.0)
    max_temp = max((float(r["gpu"]["temp_c"]) for r in metrics_rows if r.get("gpu") and r["gpu"].get("temp_c") is not None), default=0.0)

    passed = (
        api_failures == 0
        and unhealthy_events == 0
        and len(probe_failures) == 0
        and steady_vram_drift <= max_vram_drift_mb
        and max_vram_mb <= max_vram_ceiling_mb
    )
    return {
        "verdict": "PASSED" if passed else "FAILED",
        "samples": len(metrics_rows),
        "feature_probe_runs": len(probe_rows),
        "api_failures": api_failures,
        "unhealthy_events": unhealthy_events,
        "failed_probe_runs": len(probe_failures),
        "vram_drift_mb": round(steady_vram_drift, 1),
        "raw_vram_drift_mb": round(raw_vram_drift, 1),
        "max_vram_mb": round(max_vram_mb, 1),
        "max_gpu_temp_c": round(max_temp, 1),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Sentinel 4.0.0 72h Stress & Monitoring Runner")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--email", default=os.getenv("SENTINEL_STRESS_EMAIL", "admin@sentinel.com"))
    parser.add_argument("--password", default=os.getenv("SENTINEL_STRESS_PASSWORD", ""))
    parser.add_argument("--duration-hours", type=float, default=72.0)
    parser.add_argument("--smoke-seconds", type=float, default=0.0)
    parser.add_argument("--sample-interval", type=float, default=60.0)
    parser.add_argument("--feature-interval", type=float, default=900.0)
    parser.add_argument("--out-dir", default="stress-72h")
    parser.add_argument("--resume", action="store_true", help="Resume from existing metrics/probes in out-dir")
    args = parser.parse_args()

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    metrics_path = out_dir / "metrics.jsonl"
    probes_path = out_dir / "feature_probes.jsonl"
    status_path = out_dir / "status.json"
    verdict_path = out_dir / "stress_verdict.json"

    password = args.password
    if not password and not sys.stdin.isatty():
        password = sys.stdin.read().strip()

    duration_s = float(args.smoke_seconds) if args.smoke_seconds > 0 else float(args.duration_hours) * 3600.0
    metrics_rows: list[dict[str, Any]] = []
    probe_rows: list[dict[str, Any]] = []
    prior_elapsed_s = 0.0
    if args.resume:
        if metrics_path.exists():
            metrics_rows = [json.loads(ln) for ln in metrics_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
            if metrics_rows:
                prior_elapsed_s = float(metrics_rows[-1].get("elapsed_h") or 0.0) * 3600.0
        if probes_path.exists():
            probe_rows = [json.loads(ln) for ln in probes_path.read_text(encoding="utf-8").splitlines() if ln.strip()]

    started = time.monotonic() - prior_elapsed_s
    deadline = started + duration_s
    last_probe = -1e9

    with httpx.Client(base_url=args.base_url, timeout=15.0) as client:
        if password:
            tok = login_token(client, args.email, password)
            client.headers["Authorization"] = f"Bearer {tok}"

        # Create one dedicated probe incident if authorized so replay/VLM checks have a real ID
        inc_id = None
        if password:
            ir = client.post(
                "/api/incidents",
                json={"title": "72h-stress-monitor-probe", "description": "Automated 4.0 soak probe", "alert_ids": []},
            )
            if ir.status_code in {200, 201}:
                inc_id = int(ir.json()["id"])

        while True:
            now = time.monotonic()
            t_start = time.perf_counter()
            health_ok = False
            try:
                hr = client.get("/api/health")
                health_ok = hr.status_code == 200
            except Exception:
                health_ok = False
            api_ms = (time.perf_counter() - t_start) * 1000.0

            gpu = sample_nvidia_smi()
            docker_info = sample_docker_containers("sentinel")
            m_row = {
                "ts": _utc_iso(),
                "elapsed_h": round((now - started) / 3600.0, 4),
                "health_ok": health_ok,
                "api_latency_ms": round(api_ms, 2),
                "gpu": gpu,
                "containers": docker_info.get("count", 0),
                "unhealthy_containers": docker_info.get("unhealthy", []),
            }
            metrics_rows.append(m_row)
            _append_jsonl(metrics_path, m_row)

            if (now - last_probe) >= args.feature_interval:
                if password:
                    try:
                        tok = login_token(client, args.email, password)
                        client.headers["Authorization"] = f"Bearer {tok}"
                    except Exception:
                        pass
                p_row = run_all_feature_probes(client, incident_id=inc_id)
                probe_rows.append(p_row)
                _append_jsonl(probes_path, p_row)
                last_probe = now

            verdict_preview = evaluate_stress_verdict(metrics_rows, probe_rows)
            _atomic_write_json(
                status_path,
                {
                    "running": True,
                    "started_at": metrics_rows[0]["ts"],
                    "updated_at": m_row["ts"],
                    "elapsed_hours": m_row["elapsed_h"],
                    "target_hours": round(duration_s / 3600.0, 4),
                    "latest_metrics": m_row,
                    "verdict_so_far": verdict_preview,
                    "log_sha256_preview": hashlib.sha256(json.dumps(m_row, sort_keys=True).encode()).hexdigest()[:16],
                },
            )

            if now >= deadline:
                break
            time.sleep(min(args.sample_interval, max(0.2, deadline - time.monotonic())))

    final_verdict = evaluate_stress_verdict(metrics_rows, probe_rows)
    final_verdict["finished_at"] = _utc_iso()
    final_verdict["duration_hours"] = round(duration_s / 3600.0, 4)
    _atomic_write_json(verdict_path, final_verdict)
    _atomic_write_json(status_path, {"running": False, **final_verdict})
    print(json.dumps(final_verdict, indent=2))
    return 0 if final_verdict["verdict"] == "PASSED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
