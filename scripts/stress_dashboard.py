#!/usr/bin/env python3
"""Sentinel Live Node Vitals & 72h Stress Monitor Web Dashboard.

Collects real-time GPU, host CPU/RAM/disk, Docker container stats, 72-hour soak
telemetry, 16-subsystem API probe status, live Sentinel DB metrics, and container
log tails (either locally or over SSH, e.g. ``--host homeserv``), and serves a
self-contained local web dashboard with a one-click AI diagnostic prompt generator.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import shlex
import subprocess
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

REMOTE_COLLECTOR_SCRIPT = r"""
import json, os, pathlib, shutil, sqlite3, subprocess, time, urllib.request

stress_dir = pathlib.Path(os.path.expanduser(os.environ.get("STRESS_DIR", "~/sentinel-e2e/stress-72h")))
project = os.environ.get("COMPOSE_PROJECT", "sentinel-e2e")
out = {"collected_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "hostname": os.uname().nodename}

def run(cmd, timeout=6.0):
    try:
        return subprocess.check_output(cmd, stderr=subprocess.STDOUT, timeout=timeout, text=True)
    except Exception as exc:
        return f"__ERR__: {exc}"

# 1. Stress runner status, pid, metrics history, probes, verdict, faces watcher, checkin baseline
for name in ("status.json", "stress_verdict.json", "faces_watcher.json", "checkin_baseline.json", "runner.pid"):
    p = stress_dir / name
    if p.exists():
        raw = p.read_text(encoding="utf-8", errors="replace").strip()
        if name.endswith(".json"):
            try:
                out[name[:-5]] = json.loads(raw)
            except Exception:
                out[name[:-5]] = None
        else:
            out["runner_pid"] = raw

pid_s = out.get("runner_pid", "")
if pid_s.isdigit():
    out["runner_alive"] = pathlib.Path(f"/proc/{pid_s}").exists()
else:
    out["runner_alive"] = False

mp = stress_dir / "metrics.jsonl"
if mp.exists():
    lines = mp.read_text(encoding="utf-8", errors="replace").splitlines()
    out["metrics_total_rows"] = len(lines)
    hist = []
    for ln in lines[-90:]:
        try:
            hist.append(json.loads(ln))
        except Exception:
            pass
    out["metrics_history"] = hist

pp = stress_dir / "feature_probes.jsonl"
if pp.exists():
    plines = pp.read_text(encoding="utf-8", errors="replace").splitlines()
    out["probe_total_rows"] = len(plines)
    probes = []
    for ln in plines[-12:]:
        try:
            probes.append(json.loads(ln))
        except Exception:
            pass
    out["probe_history"] = probes

# 2. GPU vitals & compute apps
smi = shutil.which("nvidia-smi")
if smi:
    q = run([smi, "--query-gpu=name,driver_version,temperature.gpu,utilization.gpu,utilization.memory,memory.used,memory.total,power.draw,power.limit,clocks.current.sm,fan.speed", "--format=csv,noheader,nounits"])
    if not q.startswith("__ERR__") and q.strip():
        parts = [x.strip() for x in q.splitlines()[0].split(",")]
        def flt(idx):
            try:
                return float(parts[idx])
            except Exception:
                return None
        out["gpu"] = {
            "name": parts[0],
            "driver": parts[1],
            "temp_c": flt(2),
            "gpu_util_pct": flt(3),
            "mem_util_pct": flt(4),
            "vram_used_mb": flt(5),
            "vram_total_mb": flt(6),
            "power_w": flt(7),
            "power_limit_w": flt(8),
            "sm_clock_mhz": flt(9),
            "fan_pct": flt(10),
        }
    apps_raw = run([smi, "--query-compute-apps=pid,process_name,used_memory", "--format=csv,noheader,nounits"])
    sentinel_pids = set()
    docker_bin = shutil.which("docker")
    if docker_bin:
        for cid in run([docker_bin, "ps", "-q", "--filter", f"label=com.docker.compose.project={project}"]).split():
            top_raw = run([docker_bin, "top", cid, "-eo", "pid"], timeout=3.0)
            for tln in top_raw.splitlines()[1:]:
                if tln.strip().isdigit():
                    sentinel_pids.add(tln.strip())
    apps = []
    sentinel_vram_sum = 0.0
    if not apps_raw.startswith("__ERR__"):
        for ln in apps_raw.splitlines():
            if ln.strip():
                p = [x.strip() for x in ln.split(",")]
                if len(p) >= 3:
                    is_sentinel = p[0] in sentinel_pids
                    if is_sentinel:
                        try:
                            sentinel_vram_sum += float(p[2])
                        except ValueError:
                            pass
                    apps.append({"pid": p[0], "process": p[1], "vram_mb": p[2], "owner": "sentinel" if is_sentinel else "host/other"})
    out["gpu_apps"] = apps
    if "gpu" in out and sentinel_pids:
        out["gpu"]["sentinel_vram_mb"] = round(sentinel_vram_sum, 1)

# 3. Host CPU, RAM, Uptime, Disk
with open("/proc/loadavg", encoding="utf-8") as fh:
    l1, l5, l15 = fh.read().split()[:3]
with open("/proc/uptime", encoding="utf-8") as fh:
    up_s = float(fh.read().split()[0])
mem = {}
with open("/proc/meminfo", encoding="utf-8") as fh:
    for ln in fh:
        k, v = ln.split(":", 1)
        mem[k] = int(v.strip().split()[0])
ram_total_mb = round(mem.get("MemTotal", 0) / 1024.0, 1)
ram_avail_mb = round(mem.get("MemAvailable", 0) / 1024.0, 1)
ram_used_mb = round(max(0.0, ram_total_mb - ram_avail_mb), 1)
disks = []
for mount in ("/", "/var/lib/docker", "/home"):
    if os.path.exists(mount):
        st = os.statvfs(mount)
        total_gb = (st.f_blocks * st.f_frsize) / (1024 ** 3)
        free_gb = (st.f_bavail * st.f_frsize) / (1024 ** 3)
        used_gb = total_gb - free_gb
        disks.append({
            "mount": mount,
            "used_gb": round(used_gb, 1),
            "total_gb": round(total_gb, 1),
            "used_pct": round((used_gb / max(total_gb, 0.01)) * 100.0, 1),
        })
out["host"] = {
    "cores": os.cpu_count() or 1,
    "load_1m": float(l1),
    "load_5m": float(l5),
    "load_15m": float(l15),
    "uptime_hours": round(up_s / 3600.0, 1),
    "ram_used_mb": ram_used_mb,
    "ram_total_mb": ram_total_mb,
    "ram_pct": round((ram_used_mb / max(ram_total_mb, 1.0)) * 100.0, 1),
    "disks": disks,
}

# 4. Local API /health + /api/ready + Prometheus /metrics snippet
t0 = time.perf_counter()
try:
    with urllib.request.urlopen("http://127.0.0.1:8000/api/health", timeout=3.0) as resp:
        hjson = json.loads(resp.read().decode("utf-8"))
        out["api_health"] = {"ok": resp.status == 200, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2), **hjson}
except Exception as exc:
    out["api_health"] = {"ok": False, "error": str(exc)}

# 5. Docker container states, restarts, and live resource stats
docker = shutil.which("docker")
containers = []
if docker:
    ps_raw = run([docker, "ps", "-a", "--filter", f"label=com.docker.compose.project={project}", "--format", "{{.Names}}|{{.Image}}|{{.Status}}"])
    stats_raw = run([docker, "stats", "--no-stream", "--format", "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}|{{.NetIO}}|{{.PIDs}}"])
    stats_map = {}
    if not stats_raw.startswith("__ERR__"):
        for ln in stats_raw.splitlines():
            parts = ln.split("|")
            if len(parts) >= 6:
                stats_map[parts[0]] = {"cpu": parts[1], "mem_usage": parts[2], "mem_pct": parts[3], "net_io": parts[4], "pids": parts[5]}
    if not ps_raw.startswith("__ERR__"):
        names = []
        for ln in ps_raw.splitlines():
            if not ln.strip():
                continue
            name, image, status_s = (ln.split("|", 2) + ["", ""])[:3]
            names.append(name)
            st = stats_map.get(name, {})
            containers.append({"name": name, "image": image, "status": status_s, **st})
        if names:
            insp_raw = run([docker, "inspect", "--format", "{{.Name}}|{{.RestartCount}}|{{.State.OOMKilled}}", *names])
            if not insp_raw.startswith("__ERR__"):
                rc_map = {}
                for ln in insp_raw.splitlines():
                    p = ln.split("|")
                    if len(p) >= 3:
                        rc_map[p[0].lstrip("/")] = (int(p[1]) if p[1].isdigit() else 0, p[2] == "true")
                for c in containers:
                    rc, oom = rc_map.get(c["name"], (0, False))
                    c["restarts"] = rc
                    c["oom_killed"] = oom
    out["containers"] = containers

    # 6. Service log tails + error count
    logs = {}
    err_counts = {}
    for svc in ("api", "inference", "faces", "worker", "watchdog"):
        cname = f"{project}-{svc}-1"
        raw = run([docker, "logs", "--tail", "30", cname], timeout=5.0)
        lines = [ln for ln in raw.splitlines() if ln.strip()] if not raw.startswith("__ERR__") else [raw]
        logs[svc] = lines[-20:]
        err_counts[svc] = sum(
            1
            for ln in lines
            if "error while decoding mb" not in ln.lower()
            and any(k in ln.lower() for k in ("traceback", "error", "exception", "unhealthy", "missinggreenlet"))
        )
    out["logs"] = logs
    out["log_error_hits"] = err_counts

    # 7. Read-only Sentinel SQLite + Redis SOC & inference telemetry snapshot via api container
    baseline_iso = ""
    if isinstance(out.get("checkin_baseline"), dict):
        baseline_iso = str(out["checkin_baseline"].get("saved_at_sqlite") or "")
    db_py = '''
import json, os, sqlite3, redis
con = sqlite3.connect("file:/mnt/sentinel-data/analytics/sentinel.db?mode=ro", uri=True)
con.row_factory = sqlite3.Row
res = {"baseline_sqlite_now": con.execute("SELECT datetime('now')").fetchone()[0]}
for qname, sql in (
    ("alerts_total", "SELECT COUNT(*) FROM alerts"),
    ("alerts_last_1h", "SELECT COUNT(*) FROM alerts WHERE created_at >= datetime('now', '-1 hour')"),
    ("alerts_open", "SELECT COUNT(*) FROM alerts WHERE COALESCE(status, 'new') != 'resolved'"),
    ("faces_enrolled", "SELECT COUNT(*) FROM known_faces"),
    ("face_samples_total", "SELECT COUNT(*) FROM known_face_samples"),
    ("face_scans_total", "SELECT COUNT(*) FROM face_recognition_log"),
    ("face_scans_recognized", "SELECT COUNT(*) FROM face_recognition_log WHERE is_recognized = 1"),
    ("face_scans_unknown", "SELECT COUNT(*) FROM face_recognition_log WHERE is_recognized = 0"),
    ("face_distinct_matched_ids", "SELECT COUNT(DISTINCT known_face_id) FROM face_recognition_log WHERE known_face_id IS NOT NULL"),
    ("patterns_total", "SELECT COUNT(*) FROM pattern_events"),
    ("patterns_high_sev", "SELECT COUNT(*) FROM pattern_events WHERE severity IN ('high', 'critical')"),
    ("incidents_total", "SELECT COUNT(*) FROM incidents"),
    ("merkle_seals_total", "SELECT COUNT(*) FROM merkle_audit_blocks"),
    ("audit_logs_total", "SELECT COUNT(*) FROM audit_logs"),
    ("tamper_events_total", "SELECT COUNT(*) FROM tamper_events"),
    ("plate_reads_total", "SELECT COUNT(*) FROM plate_reads"),
    ("global_tracks_total", "SELECT COUNT(*) FROM global_tracks"),
    ("acoustic_events_total", "SELECT COUNT(*) FROM acoustic_event_logs"),
    ("cameras_total", "SELECT COUNT(*) FROM cameras WHERE deleted_at IS NULL"),
    ("cameras_online", "SELECT COUNT(*) FROM cameras WHERE deleted_at IS NULL AND is_online = 1"),
):
    try:
        res[qname] = con.execute(sql).fetchone()[0]
    except Exception:
        res[qname] = None

since_ts = os.environ.get("BASELINE_SQLITE_TS", "").strip()
if since_ts:
    try:
        row = con.execute(
            "SELECT COUNT(*), COALESCE(SUM(CASE WHEN is_recognized=1 THEN 1 ELSE 0 END),0), COUNT(DISTINCT known_face_id) FROM face_recognition_log WHERE created_at >= ?",
            (since_ts,),
        ).fetchone()
        res["face_scans_since_checkin"] = int(row[0] or 0)
        res["face_recog_since_checkin"] = int(row[1] or 0)
        res["face_distinct_since_checkin"] = int(row[2] or 0)
    except Exception:
        pass
try:
    res["alerts_by_type"] = {str(r[0]): int(r[1]) for r in con.execute("SELECT alert_type, COUNT(*) FROM alerts GROUP BY alert_type ORDER BY COUNT(*) DESC LIMIT 8").fetchall()}
except Exception:
    res["alerts_by_type"] = {}
try:
    res["face_roster"] = [dict(r) for r in con.execute("SELECT id, name, label, sighting_count, last_seen_at FROM known_faces ORDER BY sighting_count DESC, id ASC LIMIT 12").fetchall()]
except Exception:
    res["face_roster"] = []
try:
    res["cameras"] = [dict(r) for r in con.execute("SELECT id, name, source_type, is_enabled, is_online, face_recognition_enabled, decode_backend, last_seen_at FROM cameras WHERE deleted_at IS NULL ORDER BY id").fetchall()]
except Exception:
    res["cameras"] = []
try:
    res["recent_alerts"] = [dict(r) for r in con.execute("SELECT id, camera_id, alert_type, severity, confidence, created_at FROM alerts ORDER BY id DESC LIMIT 8").fetchall()]
except Exception:
    res["recent_alerts"] = []

# Live Redis inference, face, pattern, risk, and stream stats
live_pipe = {}
try:
    pw = open("/mnt/sentinel-data/redis-secrets/redis.password").read().strip()
    r = redis.Redis.from_url("redis://redis:6379/0", password=pw, decode_responses=True, socket_timeout=2.0)
    def rget(k):
        t = r.type(k)
        if t == "string":
            raw = r.get(k)
            try:
                return json.loads(raw)
            except Exception:
                return raw
        if t == "hash":
            return r.hgetall(k)
        return None
    live_pipe["inference_status"] = rget("sentinel:inference:status")
    live_pipe["face_metrics"] = rget("sentinel:faces:metrics")
    live_pipe["face_live_status"] = rget("sentinel:faces:live:status")
    live_pipe["pattern_metrics"] = rget("sentinel:patterns:metrics")
    live_pipe["gpu_ledger"] = rget("sentinel:gpu_runtime:ledger")
    live_pipe["streams"] = {s: r.xlen(s) for s in ("sentinel:alerts", "sentinel:faces:events", "sentinel:patterns")}
except Exception as exc:
    live_pipe["redis_err"] = str(exc)

try:
    pw2 = open("/mnt/sentinel-data/redis-secrets/redis-transient.password").read().strip()
    rt = redis.Redis.from_url("redis://redis-transient:6379/0", password=pw2, decode_responses=True, socket_timeout=2.0)
    ls = rt.get("sentinel:live:stats")
    live_pipe["live_stats"] = json.loads(ls) if ls else {}
    risks = {}
    for rk in sorted(rt.keys("sentinel:risk:camera:*")):
        try:
            risks[rk.rsplit(":", 1)[-1]] = json.loads(rt.get(rk) or "{}")
        except Exception:
            pass
    live_pipe["camera_risk"] = risks
except Exception as exc:
    live_pipe["transient_err"] = str(exc)

res["pipeline"] = live_pipe
print(json.dumps(res))
'''
    db_raw = run([docker, "exec", "-e", f"BASELINE_SQLITE_TS={baseline_iso}", f"{project}-api-1", "python", "-c", db_py], timeout=7.0)
    try:
        db_obj = json.loads(db_raw)
        out["sentinel_db"] = db_obj
        out["pipeline"] = db_obj.pop("pipeline", {})
    except Exception:
        out["sentinel_db"] = {"error": db_raw[:300]}
        out["pipeline"] = {}

print(json.dumps(out))
"""


def _as_int(val: Any) -> int:
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return 0


def extract_counter_snapshot(data: dict[str, Any]) -> dict[str, int]:
    """Extract cumulative SOC & inference counters for delta tracking between check-ins."""
    db = data.get("sentinel_db") or {}
    pipe = data.get("pipeline") or {}
    pm = pipe.get("pattern_metrics") or {}
    fm = pipe.get("face_metrics") or {}
    fl = pipe.get("face_live_status") or {}
    gl = pipe.get("gpu_ledger") or {}
    return {
        "inference_poses": _as_int(pm.get("crops_posed_total")),
        "face_kernels": _as_int(gl.get("p2_face_kernels_total")),
        "face_crops_sent": _as_int(fl.get("crops_sent")),
        "face_crops_consumed": _as_int(fm.get("crops_consumed")),
        "face_recognized": _as_int(fm.get("recognized")),
        "face_uncertain": _as_int(fm.get("uncertain")),
        "face_novel": _as_int(fm.get("novel")),
        "face_scans_db": _as_int(db.get("face_scans_total")),
        "face_scans_db_recognized": _as_int(db.get("face_scans_recognized")),
        "alerts_total": _as_int(db.get("alerts_total")),
        "patterns_total": _as_int(db.get("patterns_total")),
        "suppressed_noise": _as_int(pm.get("suppressed_cooldown")),
        "merkle_seals_total": _as_int(db.get("merkle_seals_total")),
        "audit_logs_total": _as_int(db.get("audit_logs_total")),
        "incidents_total": _as_int(db.get("incidents_total")),
        "tamper_events_total": _as_int(db.get("tamper_events_total")),
        "plate_reads_total": _as_int(db.get("plate_reads_total")),
        "acoustic_events_total": _as_int(db.get("acoustic_events_total")),
    }


def compute_checkin_deltas(data: dict[str, Any]) -> dict[str, Any]:
    """Compute deltas since ``checkin_baseline`` (or zeros when no baseline exists yet)."""
    current = extract_counter_snapshot(data)
    base_wrap = data.get("checkin_baseline") or {}
    base_counters = base_wrap.get("counters") or {}
    deltas: dict[str, int] = {}
    for k, v in current.items():
        if k in base_counters:
            deltas[k] = max(0, v - _as_int(base_counters[k]))
        else:
            deltas[k] = 0
    saved_at = str(base_wrap.get("saved_at") or "")
    elapsed_min: float | None = None
    if saved_at:
        try:
            dt = datetime.fromisoformat(saved_at.replace("Z", "+00:00"))
            elapsed_min = round((datetime.now(timezone.utc) - dt).total_seconds() / 60.0, 1)
        except Exception:
            elapsed_min = None
    return {
        "has_baseline": bool(base_wrap),
        "saved_at": saved_at,
        "elapsed_minutes": elapsed_min,
        "current": current,
        "deltas": deltas,
    }


def save_remote_checkin_baseline(
    *,
    host: str,
    stress_dir: str,
    data: dict[str, Any],
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Persist current cumulative SOC counters as the check-in baseline on ``host``."""
    db = data.get("sentinel_db") or {}
    payload = {
        "saved_at": datetime.now(timezone.utc).isoformat(),
        "saved_at_sqlite": str(db.get("baseline_sqlite_now") or datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
        "counters": extract_counter_snapshot(data),
    }
    raw_json = json.dumps(payload, indent=2, sort_keys=True)
    writer = (
        "import os, pathlib, sys; "
        "p=pathlib.Path(os.path.expanduser(os.environ['STRESS_DIR']))/'checkin_baseline.json'; "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "t=p.with_suffix('.tmp'); t.write_text(sys.stdin.read(), encoding='utf-8'); t.replace(p)"
    )
    if host in {"local", "localhost", "127.0.0.1"}:
        subprocess.run(
            ["python3", "-c", writer],
            input=raw_json,
            env=dict(os.environ, STRESS_DIR=stress_dir),
            check=True,
            timeout=timeout_s,
            text=True,
        )
    else:
        subprocess.run(
            ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", host, f"STRESS_DIR={shlex.quote(stress_dir)} python3 -c {shlex.quote(writer)}"],
            input=raw_json,
            check=True,
            timeout=timeout_s,
            text=True,
        )
    return payload


def collect_telemetry(
    *,
    host: str,
    stress_dir: str,
    project: str,
    timeout_s: float = 12.0,
) -> dict[str, Any]:
    """Run the telemetry collector locally or via SSH against ``host``."""
    t0 = time.perf_counter()
    env_assign = f"STRESS_DIR={shlex.quote(stress_dir)} COMPOSE_PROJECT={shlex.quote(project)}"
    if host in {"local", "localhost", "127.0.0.1"}:
        cmd = ["python3", "-c", REMOTE_COLLECTOR_SCRIPT]
        env = dict(os.environ, STRESS_DIR=stress_dir, COMPOSE_PROJECT=project)
        raw = subprocess.check_output(cmd, env=env, stderr=subprocess.PIPE, timeout=timeout_s, text=True)
    else:
        remote_cmd = f"{env_assign} python3 -"
        raw = subprocess.check_output(
            ["ssh", "-o", "ConnectTimeout=5", "-o", "BatchMode=yes", host, remote_cmd],
            input=REMOTE_COLLECTOR_SCRIPT,
            stderr=subprocess.PIPE,
            timeout=timeout_s,
            text=True,
        )
    data = json.loads(raw)
    data["ssh_host"] = host
    data["collector_rtt_ms"] = round((time.perf_counter() - t0) * 1000.0, 1)
    data["collector_ok"] = True
    if not data.get("checkin_baseline"):
        try:
            data["checkin_baseline"] = save_remote_checkin_baseline(host=host, stress_dir=stress_dir, data=data)
        except Exception:
            pass
    data["checkin"] = compute_checkin_deltas(data)
    return data


def build_ai_prompt(data: dict[str, Any], user_note: str = "", focus: str = "routine") -> str:
    """Build a crisp, copy-ready status prompt summarizing everything visible to the user."""
    status = data.get("status") or {}
    verdict_obj = data.get("verdict") or status.get("verdict_so_far") or {}
    gpu = data.get("gpu") or {}
    host = data.get("host") or {}
    api_h = data.get("api_health") or {}
    db = data.get("sentinel_db") or {}
    probes = data.get("probe_history") or []
    latest_probe = probes[-1] if probes else {}
    containers = data.get("containers") or []
    unhealthy = [
        f"{c.get('name')} ({c.get('status')}, restarts={c.get('restarts', 0)})"
        for c in containers
        if not (
            ("data-init" in str(c.get("name", "")) and "Exited (0)" in str(c.get("status", "")))
            or (
                str(c.get("status", "")).startswith("Up")
                and "unhealthy" not in str(c.get("status", "")).lower()
                and not c.get("oom_killed")
                and int(c.get("restarts") or 0) == 0
            )
        )
    ]
    err_hits = {k: v for k, v in (data.get("log_error_hits") or {}).items() if v}

    lines = [
        f"Here is my live Sentinel {api_h.get('version') or '4.5.0'} vitals snapshot from `{data.get('hostname', 'homeserv')}` ({data.get('collected_at', 'now')}):",
        f"- **Focus Mode:** `{focus}`",
        f"- **72h Stress Runner:** alive={data.get('runner_alive')} (PID `{data.get('runner_pid', 'n/a')}`), elapsed={status.get('elapsed_hours', 0)}h / {status.get('target_hours', 72)}h, verdict={verdict_obj.get('verdict', 'UNKNOWN')}",
        f"- **API Health:** ok={api_h.get('ok')} version={api_h.get('version', 'n/a')} latency={api_h.get('latency_ms', 'n/a')}ms | collector RTT={data.get('collector_rtt_ms', 'n/a')}ms",
        f"- **Feature Probes:** runs={verdict_obj.get('feature_probe_runs', 0)}, failed_runs={verdict_obj.get('failed_probe_runs', 0)}, api_failures={verdict_obj.get('api_failures', 0)}, unhealthy_events={verdict_obj.get('unhealthy_events', 0)}",
    ]
    if latest_probe:
        lines.append(
            f"- **Latest Probe ({latest_probe.get('ts', 'n/a')}):** {sum(1 for v in (latest_probe.get('checks') or {}).values() if v)}/{latest_probe.get('total', 0)} passed | failed={latest_probe.get('failed_checks') or 'none'}"
        )
    if gpu:
        sv = f", Sentinel_VRAM={gpu.get('sentinel_vram_mb')} MiB" if gpu.get("sentinel_vram_mb") is not None else ""
        apps_s = ", ".join(f"{a['owner']}:{a['process'].split('/')[-1]}={a['vram_mb']}MiB" for a in (data.get("gpu_apps") or []))
        lines.append(
            f"- **GPU ({gpu.get('name', 'GPU')}):** temp={gpu.get('temp_c')}C, util={gpu.get('gpu_util_pct')}%, host_VRAM={gpu.get('vram_used_mb')}/{gpu.get('vram_total_mb')} MiB{sv} (sentinel_drift={verdict_obj.get('vram_drift_mb', 0)} MiB, max_temp={verdict_obj.get('max_gpu_temp_c', 0)}C), power={gpu.get('power_w')}W, SM={gpu.get('sm_clock_mhz')}MHz"
            + (f" | GPU procs: {apps_s}" if apps_s else "")
        )
    if host:
        disk_str = ", ".join(f"{d['mount']}:{d['used_gb']}/{d['total_gb']}GB({d['used_pct']}%)" for d in host.get("disks", []))
        lines.append(
            f"- **Host ({host.get('cores')} cores):** load={host.get('load_1m')}/{host.get('load_5m')}/{host.get('load_15m')}, RAM={host.get('ram_used_mb')}/{host.get('ram_total_mb')} MiB ({host.get('ram_pct')}%), uptime={host.get('uptime_hours')}h | disks: {disk_str}"
        )
    pipe = data.get("pipeline") or {}
    ls_cams = (pipe.get("live_stats") or {}).get("cameras") or {}
    cams_connected = sum(1 for c in ls_cams.values() if isinstance(c, dict) and c.get("connected"))
    cam_fps_str = ", ".join(
        f"cam{cid}:{c.get('reader_fps', '?')}fps({'live' if c.get('connected') else 'down'})"
        for cid, c in sorted(ls_cams.items())
    )
    chk = data.get("checkin") or compute_checkin_deltas(data)
    cur = chk.get("current") or {}
    dlt = chk.get("deltas") or {}
    pm = pipe.get("pattern_metrics") or {}
    cp = (pipe.get("live_stats") or {}).get("cpu_pool") or {}
    cp_str = f" | cpu_pool={cp.get('workers', '?')}w completed={cp.get('completed', '?')} dropped={cp.get('dropped_stale', '?')}" if cp else ""
    lines.append(
        f"- **Cameras & Live Streams:** connected={cams_connected}/{db.get('cameras_total')} ({cam_fps_str or 'n/a'}) | pose_throughput={pm.get('crops_posed_per_s', '?')}/s (pose_p50={pm.get('pose_ms_p50', '?')}ms, loop_p95={pm.get('loop_p95_ms', '?')}ms){cp_str}"
    )
    win_lbl = f"{chk['elapsed_minutes']}m ago" if chk.get("elapsed_minutes") is not None else "baseline"
    lines.append(
        f"- **SOC Events & Check-In Deltas (since {win_lbl}):** inference_poses={cur.get('inference_poses')} (+{dlt.get('inference_poses', 0)}), face_kernels_gpu={cur.get('face_kernels')} (+{dlt.get('face_kernels', 0)}), face_scans_db={cur.get('face_scans_db')} (+{dlt.get('face_scans_db', 0)}; recognized={cur.get('face_recognized')}/uncertain={cur.get('face_uncertain')}/novel={cur.get('face_novel')}, distinct_since_checkin={db.get('face_distinct_since_checkin', db.get('face_distinct_matched_ids'))}), alerts={cur.get('alerts_total')} (+{dlt.get('alerts_total', 0)}; 1h={db.get('alerts_last_1h')}), pattern_events={cur.get('patterns_total')} (+{dlt.get('patterns_total', 0)}), suppressed_noise={cur.get('suppressed_noise')} (+{dlt.get('suppressed_noise', 0)}), merkle_seals={cur.get('merkle_seals_total')} (+{dlt.get('merkle_seals_total', 0)}), tamper={cur.get('tamper_events_total')}, incidents={cur.get('incidents_total')}, enrolled_faces={db.get('faces_enrolled')}"
    )
    if containers:
        c_brief = "; ".join(f"{c['name'].replace('sentinel-e2e-', '')}:{c.get('cpu', '?')}/{c.get('mem_usage', '?')}({c.get('status', '?')})" for c in containers)
        lines.append(f"- **Containers ({len(containers)}):** {c_brief}")
    fw = data.get("faces_watcher") or {}
    if fw:
        lines.append(
            f"- **Faces Mem Watcher:** limit={fw.get('current_limit_mb')}MiB (threshold>={fw.get('threshold_pct')}%, window={fw.get('window_minutes')}m), alerts_in_window={fw.get('alerts_in_window')}/{int(fw.get('max_alerts_before_raise', 2)) + 1}, total_alerts={fw.get('total_alerts')}, escalations={len(fw.get('escalations') or [])}"
        )
    lines.append(f"- **Warnings/Restarts:** unhealthy_or_restarted={unhealthy or 'none'} | log_error_hits={err_hits or 'none'}")
    if err_hits:
        for svc in err_hits:
            tail = (data.get("logs") or {}).get(svc, [])[-4:]
            if tail:
                lines.append(f"  - `{svc}` tail: " + " | ".join(tail))
    if user_note.strip():
        lines.append(f"\n**What I'm seeing / asking:** {user_note.strip()}")
    else:
        lines.append("\n**Request:** Review these live vitals, flag anything subtle I should watch closely, and tell me the next step.")
    return "\n".join(lines)


DASHBOARD_HTML = r"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="color-scheme" content="light dark">
  <title>Sentinel 4.5.0 — Live Node Vitals & 72h Stress Monitor</title>
  <style>
    :root {
      color-scheme: light dark;
      --bg-light: #f4f6f9;
      --bg-dark: #0b0f17;
      --surface-light: #ffffff;
      --surface-dark: #131a26;
      --surface-alt-light: #eef2f6;
      --surface-alt-dark: #192233;
      --border-light: #d7dee8;
      --border-dark: #263248;
      --text-light: #0f172a;
      --text-dark: #e6edf7;
      --muted-light: #475569;
      --muted-dark: #94a3b8;
      --brand-light: #0f62fe;
      --brand-dark: #38bdf8;
      --ok-light: #0f7b45;
      --ok-dark: #34d399;
      --warn-light: #b45309;
      --warn-dark: #fbbf24;
      --bad-light: #be123c;
      --bad-dark: #fb7185;

      --bg: var(--bg-light);
      --surface: var(--surface-light);
      --surface-alt: var(--surface-alt-light);
      --border: var(--border-light);
      --text: var(--text-light);
      --muted: var(--muted-light);
      --brand: var(--brand-light);
      --ok: var(--ok-light);
      --warn: var(--warn-light);
      --bad: var(--bad-light);
      --radius: 12px;
      --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      --sans: system-ui, -apple-system, Segoe UI, Roboto, Helvetica, Arial, sans-serif;
    }
    @media (prefers-color-scheme: dark) {
      :root {
        --bg: var(--bg-dark);
        --surface: var(--surface-dark);
        --surface-alt: var(--surface-alt-dark);
        --border: var(--border-dark);
        --text: var(--text-dark);
        --muted: var(--muted-dark);
        --brand: var(--brand-dark);
        --ok: var(--ok-dark);
        --warn: var(--warn-dark);
        --bad: var(--bad-dark);
      }
    }
    @supports (color: light-dark(white, black)) {
      :root {
        --bg: light-dark(var(--bg-light), var(--bg-dark));
        --surface: light-dark(var(--surface-light), var(--surface-dark));
        --surface-alt: light-dark(var(--surface-alt-light), var(--surface-alt-dark));
        --border: light-dark(var(--border-light), var(--border-dark));
        --text: light-dark(var(--text-light), var(--text-dark));
        --muted: light-dark(var(--muted-light), var(--muted-dark));
        --brand: light-dark(var(--brand-light), var(--brand-dark));
        --ok: light-dark(var(--ok-light), var(--ok-dark));
        --warn: light-dark(var(--warn-light), var(--warn-dark));
        --bad: light-dark(var(--bad-light), var(--bad-dark));
        scrollbar-color: light-dark(#64748b, #475569) light-dark(#e2e8f0, #0f172a);
      }
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: var(--sans);
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
      accent-color: var(--brand);
    }
    .shell {
      max-width: 1460px;
      margin: 0 auto;
      padding: 1.25rem;
      display: grid;
      gap: 1rem;
    }
    header.topbar {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
      padding: 1rem 1.25rem;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
    }
    .title-group h1 {
      margin: 0;
      font-size: 1.2rem;
      display: flex;
      align-items: center;
      gap: .6rem;
    }
    .subtitle {
      font-size: .85rem;
      color: var(--muted);
      margin-top: .2rem;
      font-family: var(--mono);
    }
    .pulse {
      width: 10px;
      height: 10px;
      border-radius: 50%;
      background: var(--ok);
      box-shadow: 0 0 0 4px color-mix(in srgb, var(--ok) 25%, transparent);
      display: inline-block;
    }
    .pulse.bad { background: var(--bad); box-shadow: 0 0 0 4px color-mix(in srgb, var(--bad) 25%, transparent); }
    .controls {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: .6rem;
    }
    button, select, textarea {
      font: inherit;
      border-radius: 8px;
    }
    button {
      cursor: pointer;
      min-height: 38px;
      padding: .45rem .9rem;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      color: var(--text);
      font-weight: 600;
      font-size: .88rem;
      display: inline-flex;
      align-items: center;
      gap: .45rem;
    }
    button:hover { border-color: var(--brand); }
    button.primary {
      background: var(--brand);
      color: light-dark(#ffffff, #06121e);
      border-color: transparent;
      padding: .55rem 1.15rem;
    }
    button.primary:hover { filter: brightness(1.08); }
    .pill {
      display: inline-flex;
      align-items: center;
      gap: .35rem;
      padding: .2rem .6rem;
      border-radius: 999px;
      font-size: .78rem;
      font-weight: 700;
      font-family: var(--mono);
      border: 1px solid currentColor;
    }
    .pill.ok { color: var(--ok); background: color-mix(in srgb, var(--ok) 12%, transparent); }
    .pill.warn { color: var(--warn); background: color-mix(in srgb, var(--warn) 12%, transparent); }
    .pill.bad { color: var(--bad); background: color-mix(in srgb, var(--bad) 14%, transparent); }
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
      gap: .85rem;
    }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      padding: 1rem 1.1rem;
    }
    .kpi-label {
      font-size: .78rem;
      text-transform: uppercase;
      letter-spacing: .05em;
      color: var(--muted);
      font-weight: 600;
    }
    .kpi-value {
      font-size: 1.55rem;
      font-weight: 700;
      margin: .25rem 0;
      font-family: var(--mono);
    }
    .kpi-sub {
      font-size: .82rem;
      color: var(--muted);
      font-family: var(--mono);
    }
    .bar-track {
      height: 8px;
      background: var(--surface-alt);
      border-radius: 999px;
      overflow: hidden;
      margin-top: .5rem;
      border: 1px solid var(--border);
    }
    .bar-fill {
      height: 100%;
      background: var(--brand);
      transition: width .35s ease;
    }
    .charts-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      gap: .85rem;
    }
    .chart-box h2, .section-head h2 {
      margin: 0;
      font-size: .95rem;
      font-weight: 700;
    }
    .chart-head {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      margin-bottom: .5rem;
    }
    .chart-svg {
      width: 100%;
      height: 92px;
      display: block;
      background: var(--surface-alt);
      border-radius: 8px;
      border: 1px solid var(--border);
    }
    .two-col {
      display: grid;
      grid-template-columns: minmax(0, 1.3fr) minmax(0, 1fr);
      gap: 1rem;
    }
    @media (max-width: 1020px) {
      .two-col { grid-template-columns: 1fr; }
    }
    .probes-grid {
      display: grid;
      grid-template-columns: repeat(auto-fill, minmax(210px, 1fr));
      gap: .55rem;
      margin-top: .75rem;
    }
    .probe-item {
      padding: .55rem .7rem;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      border-radius: 8px;
      display: flex;
      flex-direction: column;
      gap: .2rem;
    }
    .probe-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: .4rem;
      font-size: .8rem;
      font-weight: 700;
      font-family: var(--mono);
    }
    .probe-detail {
      font-size: .75rem;
      color: var(--muted);
      font-family: var(--mono);
      white-space: nowrap;
      overflow: hidden;
      text-overflow: ellipsis;
    }
    .table-wrapper {
      overflow: auto;
      max-inline-size: 100%;
      max-block-size: min(440px, 65vh);
      container-type: inline-size;
      margin-top: .65rem;
      border: 1px solid var(--border);
      border-radius: 8px;
    }
    table {
      width: 100%;
      border-collapse: separate;
      border-spacing: 0;
      font-size: .83rem;
      font-family: var(--mono);
    }
    thead {
      position: sticky;
      inset-block-start: 0;
      z-index: 2;
      background: var(--surface-alt);
    }
    th, td {
      text-align: left;
      padding: .5rem .65rem;
      border-bottom: 1px solid var(--border);
      white-space: nowrap;
    }
    tbody th {
      position: sticky;
      inset-inline-start: 0;
      background: var(--surface);
      font-weight: 700;
      z-index: 1;
    }
    @container (width < 560px) {
      table, thead, tbody, tr, th, td { display: block; }
      thead { display: none; }
      tr { border-bottom: 2px solid var(--border); padding: .4rem 0; }
      tbody th { position: static; background: var(--surface-alt); }
      td::before { content: attr(data-label) ": "; font-weight: 700; color: var(--muted); }
    }
    .tabs {
      display: flex;
      flex-wrap: wrap;
      gap: .4rem;
      margin: .65rem 0;
    }
    .tab-btn[aria-pressed="true"] {
      background: var(--brand);
      color: light-dark(#ffffff, #06121e);
      border-color: transparent;
    }
    pre.log-view {
      margin: 0;
      padding: .75rem;
      background: light-dark(#0f172a, #070b11);
      color: #e2e8f0;
      border-radius: 8px;
      border: 1px solid var(--border);
      font-family: var(--mono);
      font-size: .77rem;
      max-height: 290px;
      overflow: auto;
      white-space: pre-wrap;
      word-break: break-word;
    }
    dialog {
      width: min(760px, 94vw);
      border: 1px solid var(--border);
      border-radius: var(--radius);
      background: var(--surface);
      color: var(--text);
      padding: 1.2rem;
      box-shadow: 0 24px 60px rgba(0, 0, 0, 0.45);
    }
    dialog:modal { overscroll-behavior: contain; }
    dialog::backdrop {
      background: rgba(5, 10, 18, 0.72);
      overflow: hidden;
      overscroll-behavior: contain;
    }
    .dialog-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 1rem;
      margin-bottom: .75rem;
    }
    .dialog-head h1 { margin: 0; font-size: 1.1rem; }
    .prompt-controls {
      display: flex;
      flex-wrap: wrap;
      gap: .5rem;
      margin-bottom: .7rem;
      align-items: center;
    }
    textarea#prompt-note {
      width: 100%;
      min-height: 62px;
      padding: .55rem .7rem;
      background: var(--surface-alt);
      color: var(--text);
      border: 1px solid var(--border);
      margin-bottom: .65rem;
    }
    pre#ai-prompt-box {
      margin: 0;
      padding: .8rem;
      background: var(--surface-alt);
      border: 1px solid var(--border);
      border-radius: 8px;
      font-family: var(--mono);
      font-size: .8rem;
      max-height: 290px;
      overflow: auto;
      white-space: pre-wrap;
    }
    .copy-wrap {
      display: inline-flex;
      align-items: center;
      gap: .5rem;
      margin-top: .75rem;
    }
    .tip {
      font-size: .82rem;
      font-family: var(--mono);
      color: var(--ok);
      opacity: 0;
      transition: opacity .15s ease;
    }
    button[data-copied] + .tip { opacity: 1; color: var(--ok); }
    button[data-failed] + .tip { opacity: 1; color: var(--bad); }
    .section-head {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: .75rem;
      flex-wrap: wrap;
    }
    .soc-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: .75rem;
      margin-top: .75rem;
    }
    .soc-tile {
      padding: .75rem .85rem;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      border-radius: 10px;
      display: flex;
      flex-direction: column;
      gap: .3rem;
    }
    .soc-top {
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: .5rem;
      font-size: .78rem;
      font-weight: 700;
      text-transform: uppercase;
      color: var(--muted);
    }
    .delta-badge {
      font-family: var(--mono);
      font-size: .76rem;
      font-weight: 700;
      padding: .1rem .45rem;
      border-radius: 999px;
      color: var(--ok);
      border: 1px solid color-mix(in srgb, var(--ok) 45%, transparent);
      background: color-mix(in srgb, var(--ok) 12%, transparent);
    }
    .soc-main {
      font-family: var(--mono);
      font-size: 1.28rem;
      font-weight: 700;
    }
    .soc-sub {
      font-family: var(--mono);
      font-size: .76rem;
      color: var(--muted);
    }
    .stream-strip {
      display: flex;
      flex-wrap: wrap;
      gap: .6rem;
      margin-top: .75rem;
      padding-top: .65rem;
      border-top: 1px solid var(--border);
      font-family: var(--mono);
      font-size: .78rem;
    }
  </style>
</head>
<body>
  <div class="shell">
    <header class="topbar">
      <div class="title-group">
        <h1>
          <span id="conn-pulse" class="pulse"></span>
          <span>Sentinel 4.5.0 — Node Vitals &amp; 72h Stress Monitor</span>
          <span id="verdict-pill" class="pill ok">LOADING</span>
        </h1>
        <div id="subtitle" class="subtitle">Connecting to collector...</div>
      </div>
      <div class="controls">
        <label style="font-size:.85rem;display:inline-flex;align-items:center;gap:.35rem;">
          <input id="auto-refresh" type="checkbox" checked> Auto (10s)
        </label>
        <button id="refresh-btn" type="button">Refresh Now</button>
        <button id="open-prompt-btn" type="button" class="primary">Generate &amp; Copy AI Prompt</button>
      </div>
    </header>

    <section class="kpi-grid" aria-label="Primary node and soak vitals">
      <article class="card">
        <div class="kpi-label">72h Soak Progress</div>
        <div id="kpi-soak" class="kpi-value">-- / 72h</div>
        <div id="kpi-soak-sub" class="kpi-sub">PID: --</div>
        <div class="bar-track"><div id="soak-bar" class="bar-fill" style="width:0%"></div></div>
      </article>
      <article class="card">
        <div class="kpi-label">RTX GPU Temp &amp; Util</div>
        <div id="kpi-gpu" class="kpi-value">-- °C · --%</div>
        <div id="kpi-gpu-sub" class="kpi-sub">Power: -- · Clock: --</div>
      </article>
      <article class="card">
        <div class="kpi-label">GPU VRAM &amp; Drift</div>
        <div id="kpi-vram" class="kpi-value">-- / -- MiB</div>
        <div id="kpi-vram-sub" class="kpi-sub">Drift: -- MiB</div>
        <div class="bar-track"><div id="vram-bar" class="bar-fill" style="width:0%"></div></div>
      </article>
      <article class="card">
        <div class="kpi-label">Host CPU &amp; RAM</div>
        <div id="kpi-host" class="kpi-value">-- load · --% RAM</div>
        <div id="kpi-host-sub" class="kpi-sub">Uptime: --</div>
        <div class="bar-track"><div id="ram-bar" class="bar-fill" style="width:0%"></div></div>
      </article>
      <article class="card">
        <div class="kpi-label">API Health &amp; Probes</div>
        <div id="kpi-api" class="kpi-value">-- ms</div>
        <div id="kpi-api-sub" class="kpi-sub">Probes: --</div>
      </article>
      <article class="card">
        <div class="kpi-label">Live Vision Pipeline</div>
        <div id="kpi-cam" class="kpi-value">--/-- cams</div>
        <div id="kpi-cam-sub" class="kpi-sub">Alerts (1h): -- · Faces: --</div>
      </article>
    </section>

    <section class="card" aria-label="Security Operations &amp; Check-In Event Counters">
      <div class="section-head">
        <div>
          <h2>Security Operations &amp; Check-In Event Counters</h2>
          <div id="checkin-meta" class="kpi-sub">Loading check-in baseline...</div>
        </div>
        <div class="controls">
          <button id="checkin-btn" type="button">Mark Check-In Checkpoint</button>
        </div>
      </div>
      <div id="soc-grid" class="soc-grid"></div>
      <div id="stream-strip" class="stream-strip"></div>
    </section>

    <section class="charts-grid" aria-label="Time-series charts">
      <article class="card chart-box">
        <div class="chart-head"><h2>VRAM Used (MiB)</h2><span id="chart-vram-val" class="kpi-sub">--</span></div>
        <svg id="svg-vram" class="chart-svg" viewBox="0 0 320 92" preserveAspectRatio="none"></svg>
      </article>
      <article class="card chart-box">
        <div class="chart-head"><h2>GPU Temperature (°C)</h2><span id="chart-temp-val" class="kpi-sub">--</span></div>
        <svg id="svg-temp" class="chart-svg" viewBox="0 0 320 92" preserveAspectRatio="none"></svg>
      </article>
      <article class="card chart-box">
        <div class="chart-head"><h2>GPU Utilization (%)</h2><span id="chart-util-val" class="kpi-sub">--</span></div>
        <svg id="svg-util" class="chart-svg" viewBox="0 0 320 92" preserveAspectRatio="none"></svg>
      </article>
      <article class="card chart-box">
        <div class="chart-head"><h2>API Health Latency (ms)</h2><span id="chart-lat-val" class="kpi-sub">--</span></div>
        <svg id="svg-lat" class="chart-svg" viewBox="0 0 320 92" preserveAspectRatio="none"></svg>
      </article>
    </section>

    <section class="card">
      <div class="section-head">
        <h2>Sentinel 4.5.0 All-Subsystem Probe Matrix</h2>
        <span id="probe-meta" class="kpi-sub">Waiting for probe data...</span>
      </div>
      <div id="probes-grid" class="probes-grid"></div>
    </section>

    <div class="two-col">
      <section class="card">
        <div class="section-head">
          <h2>Docker Containers &amp; Live Resource Usage</h2>
          <span id="container-summary" class="kpi-sub">--</span>
        </div>
        <div tabindex="0" role="region" aria-labelledby="tbl-containers-cap" class="table-wrapper">
          <table>
            <caption id="tbl-containers-cap" style="text-align:left;padding:.45rem .65rem;font-weight:700;">Sentinel Stack Containers</caption>
            <thead>
              <tr><th>Service</th><th>CPU</th><th>Memory</th><th>Net I/O</th><th>Restarts</th><th>Status</th></tr>
            </thead>
            <tbody id="containers-tbody"></tbody>
          </table>
        </div>
      </section>

      <section class="card">
        <div class="section-head">
          <h2>Cameras, Disks &amp; Recent Alerts</h2>
          <span id="disk-summary" class="kpi-sub">--</span>
        </div>
        <div id="disks-list" class="kpi-sub" style="margin:.5rem 0;"></div>
        <div tabindex="0" role="region" aria-labelledby="tbl-alerts-cap" class="table-wrapper">
          <table>
            <caption id="tbl-alerts-cap" style="text-align:left;padding:.45rem .65rem;font-weight:700;">Latest Camera Alerts &amp; GPU Apps</caption>
            <thead>
              <tr><th>ID</th><th>Cam</th><th>Type</th><th>Severity</th><th>Conf</th><th>Timestamp</th></tr>
            </thead>
            <tbody id="alerts-tbody"></tbody>
          </table>
        </div>
      </section>
    </div>

    <section class="card">
      <div class="section-head">
        <h2>Live Service Log Tail</h2>
        <span id="log-errors-badge" class="kpi-sub">--</span>
      </div>
      <div class="tabs" role="group" aria-label="Service log filter">
        <button type="button" class="tab-btn" data-svc="inference" aria-pressed="true">inference</button>
        <button type="button" class="tab-btn" data-svc="api" aria-pressed="false">api</button>
        <button type="button" class="tab-btn" data-svc="faces" aria-pressed="false">faces</button>
        <button type="button" class="tab-btn" data-svc="worker" aria-pressed="false">worker</button>
        <button type="button" class="tab-btn" data-svc="watchdog" aria-pressed="false">watchdog</button>
      </div>
      <pre id="log-view" class="log-view">Loading container logs...</pre>
    </section>
  </div>

  <dialog id="prompt-dialog" closedby="any" aria-labelledby="prompt-dialog-title">
    <div class="dialog-head">
      <h1 id="prompt-dialog-title">AI Assistant Handoff Prompt</h1>
      <button type="button" id="close-prompt-btn" aria-label="Close prompt dialog">Close</button>
    </div>
    <div class="prompt-controls">
      <label for="prompt-focus">Mode:</label>
      <select id="prompt-focus">
        <option value="routine">Routine Vitals Check-In</option>
        <option value="investigate">Investigate Anomaly / Warning</option>
        <option value="signoff_72h">72-Hour Sign-Off &amp; Go Public</option>
      </select>
    </div>
    <label for="prompt-note" style="font-size:.85rem;font-weight:600;display:block;margin-bottom:.25rem;">Optional observation or question to include:</label>
    <textarea id="prompt-note" placeholder="e.g., Temp spiked briefly around 14:00, or Camera 2 looks quiet — is everything still healthy?"></textarea>
    <pre id="ai-prompt-box" tabindex="0"></pre>
    <div class="copy-wrap">
      <button type="button" id="copy-prompt-btn" class="primary" command="--copy" commandfor="ai-prompt-box" autofocus>Copy Prompt to Clipboard</button>
      <span class="tip" role="status"></span>
    </div>
  </dialog>

  <script>
    let latestData = null;
    let activeLogSvc = 'inference';
    let lastCopyMsg = '';
    const copyTimers = new WeakMap();

    async function copyTargetText(button, target) {
      const text = target.innerText.trim();
      if (!text) return;
      try {
        await navigator.clipboard.writeText(text);
        reportCopy(button, true);
      } catch {
        try {
          const prev = document.activeElement;
          const ta = Object.assign(document.createElement('textarea'), { value: text });
          ta.setAttribute('readonly', '');
          ta.style.cssText = 'position:fixed;inset-block-start:0;opacity:0';
          document.body.append(ta);
          ta.select();
          const ok = document.execCommand('copy');
          ta.remove();
          prev?.focus({ preventScroll: true });
          reportCopy(button, ok);
        } catch {
          reportCopy(button, false);
        }
      }
    }

    function reportCopy(button, ok) {
      const tip = button.nextElementSibling;
      clearTimeout(copyTimers.get(button));
      button.removeAttribute('data-copied');
      button.removeAttribute('data-failed');
      let msg = ok ? 'Copied to clipboard' : 'Copy failed';
      if (msg === lastCopyMsg) msg += '\u00A0';
      lastCopyMsg = msg;
      tip.textContent = '';
      void button.offsetWidth;
      button.setAttribute(ok ? 'data-copied' : 'data-failed', '');
      requestAnimationFrame(() => { tip.textContent = msg; });
      copyTimers.set(button, setTimeout(() => {
        button.removeAttribute('data-copied');
        button.removeAttribute('data-failed');
        tip.textContent = '';
      }, 2400));
    }

    document.addEventListener('command', (ev) => {
      if (ev.command === '--copy') copyTargetText(ev.source, ev.target);
    }, true);
    if (!('CommandEvent' in window)) {
      document.addEventListener('click', (ev) => {
        if (ev.defaultPrevented) return;
        const btn = ev.target.closest('button[command^="--copy"]');
        if (!btn) return;
        const tgt = document.getElementById(btn.getAttribute('commandfor'));
        if (tgt) copyTargetText(btn, tgt);
      });
    }

    function drawSparkline(svgId, values, strokeColor, unit, fixedMin, fixedMax) {
      const svg = document.getElementById(svgId);
      while (svg.firstChild) svg.removeChild(svg.firstChild);
      const valid = values.filter((v) => typeof v === 'number' && Number.isFinite(v));
      if (valid.length < 2) {
        const t = document.createElementNS('http://www.w3.org/2000/svg', 'text');
        t.setAttribute('x', '12'); t.setAttribute('y', '52');
        t.setAttribute('fill', 'currentColor'); t.setAttribute('opacity', '0.55');
        t.setAttribute('font-size', '12');
        t.textContent = valid.length === 1 ? `Latest: ${valid[0]}${unit} (waiting for 2nd sample)` : 'Collecting samples...';
        svg.appendChild(t);
        return;
      }
      const lo = fixedMin !== undefined ? fixedMin : Math.min(...valid);
      const hi = fixedMax !== undefined ? fixedMax : Math.max(...valid);
      const span = Math.max(hi - lo, 0.5);
      const w = 320, h = 92, pad = 10;
      const pts = valid.map((v, i) => {
        const x = pad + (i / (valid.length - 1)) * (w - 2 * pad);
        const y = h - pad - ((v - lo) / span) * (h - 2 * pad);
        return `${x.toFixed(1)},${y.toFixed(1)}`;
      }).join(' ');
      const poly = document.createElementNS('http://www.w3.org/2000/svg', 'polyline');
      poly.setAttribute('fill', 'none');
      poly.setAttribute('stroke', strokeColor);
      poly.setAttribute('stroke-width', '2.5');
      poly.setAttribute('points', pts);
      svg.appendChild(poly);
    }

    function setCell(tr, tag, text, label) {
      const el = document.createElement(tag);
      el.textContent = text;
      if (label) el.setAttribute('data-label', label);
      tr.appendChild(el);
    }

    function renderDashboard(data) {
      latestData = data;
      const status = data.status || {};
      const vobj = data.verdict || status.verdict_so_far || {};
      const gpu = data.gpu || {};
      const host = data.host || {};
      const apiH = data.api_health || {};
      const db = data.sentinel_db || {};
      const verdict = vobj.verdict || (data.collector_ok ? 'ACTIVE' : 'ERROR');

      const pill = document.getElementById('verdict-pill');
      const pulse = document.getElementById('conn-pulse');
      pill.textContent = `${status.running === false ? 'FINISHED' : 'RUNNING'} · ${verdict}`;
      const isOk = verdict === 'PASSED' && data.runner_alive && apiH.ok;
      pill.className = `pill ${isOk ? 'ok' : (verdict === 'FAILED' || !apiH.ok ? 'bad' : 'warn')}`;
      pulse.className = `pulse ${apiH.ok ? '' : 'bad'}`;

      document.getElementById('subtitle').textContent =
        `host=${data.hostname || data.ssh_host} · updated=${data.collected_at} · collector_rtt=${data.collector_rtt_ms}ms · runner_alive=${data.runner_alive}`;

      const elapsed = Number(status.elapsed_hours || 0);
      const target = Number(status.target_hours || 72);
      const pct = Math.min(100, Math.max(0, (elapsed / Math.max(target, 1)) * 100));
      document.getElementById('kpi-soak').textContent = `${elapsed.toFixed(2)} / ${target}h`;
      document.getElementById('kpi-soak-sub').textContent = `PID ${data.runner_pid || '?'} · samples=${data.metrics_total_rows || 0} · probes=${data.probe_total_rows || 0}`;
      document.getElementById('soak-bar').style.width = `${pct.toFixed(1)}%`;

      document.getElementById('kpi-gpu').textContent = `${gpu.temp_c ?? '--'} °C · ${gpu.gpu_util_pct ?? '--'}%`;
      document.getElementById('kpi-gpu-sub').textContent = `${gpu.name || 'GPU'} · ${gpu.power_w ?? '--'}W · ${gpu.sm_clock_mhz ?? '--'} MHz`;

      const vUsed = Number(gpu.sentinel_vram_mb ?? gpu.vram_used_mb ?? 0), vTot = Number(gpu.vram_total_mb || 1);
      document.getElementById('kpi-vram').textContent = `${vUsed} / ${gpu.vram_total_mb ?? '--'} MiB`;
      document.getElementById('kpi-vram-sub').textContent = `Host total: ${gpu.vram_used_mb ?? '--'} MiB · Drift: ${vobj.vram_drift_mb ?? 0} MiB · Max: ${vobj.max_gpu_temp_c ?? '--'}°C`;
      document.getElementById('vram-bar').style.width = `${Math.min(100, (vUsed / vTot) * 100).toFixed(1)}%`;

      document.getElementById('kpi-host').textContent = `${host.load_1m ?? '--'} load · ${host.ram_pct ?? '--'}% RAM`;
      document.getElementById('kpi-host-sub').textContent = `${host.cores || '--'} cores · ${host.ram_used_mb ?? '--'}/${host.ram_total_mb ?? '--'} MiB · up ${host.uptime_hours ?? '--'}h`;
      document.getElementById('ram-bar').style.width = `${Math.min(100, Number(host.ram_pct || 0)).toFixed(1)}%`;

      const probes = data.probe_history || [];
      const lp = probes[probes.length - 1] || {};
      document.getElementById('kpi-api').textContent = `${apiH.latency_ms ?? '--'} ms`;
      document.getElementById('kpi-api-sub').textContent = `v${apiH.version || '?'} · fails=${vobj.api_failures ?? 0} · probes_fail=${vobj.failed_probe_runs ?? 0}`;

      const pipe = data.pipeline || {};
      const lsCams = pipe.live_stats?.cameras || {};
      const camsConn = Object.values(lsCams).filter((c) => c && c.connected).length;
      const totalFps = Object.values(lsCams).reduce((acc, c) => acc + Number(c?.reader_fps || 0), 0);
      document.getElementById('kpi-cam').textContent = `${camsConn}/${db.cameras_total ?? '--'} live`;
      document.getElementById('kpi-cam-sub').textContent = `${totalFps.toFixed(1)} FPS · Alerts(1h): ${db.alerts_last_1h ?? '--'} · Faces: ${db.faces_enrolled ?? '--'}`;

      const chk = data.checkin || {};
      const cur = chk.current || {};
      const dlt = chk.deltas || {};
      const fm = pipe.face_metrics || {};
      const fl = pipe.face_live_status || {};
      const pm = pipe.pattern_metrics || {};
      const gl = pipe.gpu_ledger || {};
      const elMin = chk.elapsed_minutes;
      const elStr = elMin == null ? 'just initialized' : (elMin >= 60 ? `${(elMin / 60).toFixed(2)}h ago` : `${elMin.toFixed(1)}m ago`);
      document.getElementById('checkin-meta').textContent =
        chk.saved_at ? `Last check-in: ${chk.saved_at} (${elStr})` : 'Baseline initializing...';

      const socGrid = document.getElementById('soc-grid');
      while (socGrid.firstChild) socGrid.removeChild(socGrid.firstChild);
      const socCards = [
        {
          title: 'Inference Points (Pose Eval)',
          main: (cur.inference_poses ?? 0).toLocaleString(),
          delta: `+${(dlt.inference_poses ?? 0).toLocaleString()}`,
          sub: `${pm.crops_posed_per_s ?? '--'}/s · p50 ${pm.pose_ms_p50 ?? '--'}ms · p95 ${pm.pose_ms_p95 ?? '--'}ms`,
        },
        {
          title: 'Face Kernels & Privacy Gate',
          main: (cur.face_kernels ?? 0).toLocaleString(),
          delta: `+${(dlt.face_kernels ?? 0).toLocaleString()}`,
          sub: `P2 Open Cams: ${(fl.open_cameras || []).join(',') || 'none'} · Zeroizations: ${gl.p2_zeroizations_total ?? 0}`,
        },
        {
          title: 'Faces Detected & Matched (DB)',
          main: `${(cur.face_scans_db ?? 0).toLocaleString()} scans`,
          delta: `+${(dlt.face_scans_db ?? 0).toLocaleString()}`,
          sub: `Recog: ${cur.face_scans_db_recognized ?? 0} (+${dlt.face_scans_db_recognized ?? 0}) · Distinct since check-in: ${db.face_distinct_since_checkin ?? db.face_distinct_matched_ids ?? 0}`,
        },
        {
          title: 'Face Matcher (Redis SFace)',
          main: `${(cur.face_crops_consumed ?? 0).toLocaleString()} ran`,
          delta: `+${(dlt.face_crops_consumed ?? 0).toLocaleString()}`,
          sub: `Recog ${fm.recognized ?? 0} (+${dlt.face_recognized ?? 0}) · Unc ${fm.uncertain ?? 0} · Novel ${fm.novel ?? 0}`,
        },
        {
          title: 'Early Warning & Suppression',
          main: `${(cur.patterns_total ?? 0).toLocaleString()} events`,
          delta: `+${(dlt.patterns_total ?? 0).toLocaleString()}`,
          sub: `Suppressed noise: ${cur.suppressed_noise ?? 0} (+${dlt.suppressed_noise ?? 0}) · High sev: ${db.patterns_high_sev ?? 0}`,
        },
        {
          title: 'Alerts & Merkle Evidence Chain',
          main: `${(cur.alerts_total ?? 0).toLocaleString()} alerts`,
          delta: `+${(dlt.alerts_total ?? 0).toLocaleString()}`,
          sub: `Merkle seals: ${cur.merkle_seals_total ?? 0} (+${dlt.merkle_seals_total ?? 0}) · Audit: ${cur.audit_logs_total ?? 0} · Tamper: ${cur.tamper_events_total ?? 0}`,
        },
      ];
      for (const sc of socCards) {
        const tile = document.createElement('div');
        tile.className = 'soc-tile';
        const top = document.createElement('div');
        top.className = 'soc-top';
        const ttl = document.createElement('span');
        ttl.textContent = sc.title;
        const dbadge = document.createElement('span');
        dbadge.className = 'delta-badge';
        dbadge.textContent = `${sc.delta} Δ`;
        top.append(ttl, dbadge);
        const main = document.createElement('div');
        main.className = 'soc-main';
        main.textContent = sc.main;
        const sub = document.createElement('div');
        sub.className = 'soc-sub';
        sub.textContent = sc.sub;
        tile.append(top, main, sub);
        socGrid.appendChild(tile);
      }

      const strip = document.getElementById('stream-strip');
      while (strip.firstChild) strip.removeChild(strip.firstChild);
      const camSummary = (db.cameras || []).map((c) => {
        const ls = lsCams[String(c.id)] || {};
        const rk = (pipe.camera_risk || {})[String(c.id)] || {};
        return `Cam ${c.id} (${c.name}): ${ls.connected ? 'LIVE' : 'OFF'} @ ${ls.reader_fps ?? '--'} fps · face=${c.face_recognition_enabled ? 'ON' : 'OFF'} · logE=${rk.max_log_e ?? '--'}`;
      }).join('   |   ');
      const roster = (db.face_roster || []).map((f) => `${f.name || f.label || 'face#' + f.id} (${f.sighting_count ?? 0})`).join(', ');
      const cp = pipe.live_stats?.cpu_pool;
      const cpTxt = cp ? `   ||   CPU Pool: ${cp.workers}w · ${cp.completed} done · ${cp.dropped_stale} stale` : '';
      const camEl = document.createElement('div');
      camEl.textContent = (camSummary || 'No cameras configured') + (roster ? `   ||   Known Roster (${db.faces_enrolled ?? 0}): ${roster}` : '') + cpTxt;
      strip.appendChild(camEl);

      const hist = data.metrics_history || [];
      const vVals = hist.map((r) => r.gpu?.sentinel_vram_mb ?? r.gpu?.vram_used_mb);
      const tVals = hist.map((r) => r.gpu?.temp_c);
      const uVals = hist.map((r) => r.gpu?.gpu_util_pct);
      const lVals = hist.map((r) => r.api_latency_ms);
      document.getElementById('chart-vram-val').textContent = `Sentinel ${gpu.sentinel_vram_mb ?? '--'} MiB (Host ${gpu.vram_used_mb ?? '--'} MiB)`;
      document.getElementById('chart-temp-val').textContent = `${gpu.temp_c ?? '--'} °C`;
      document.getElementById('chart-util-val').textContent = `${gpu.gpu_util_pct ?? '--'} %`;
      document.getElementById('chart-lat-val').textContent = `${apiH.latency_ms ?? '--'} ms`;
      drawSparkline('svg-vram', vVals, '#38bdf8', ' MiB');
      drawSparkline('svg-temp', tVals, '#fbbf24', '°C');
      drawSparkline('svg-util', uVals, '#34d399', '%', 0, 100);
      drawSparkline('svg-lat', lVals, '#a78bfa', 'ms', 0);

      const pGrid = document.getElementById('probes-grid');
      while (pGrid.firstChild) pGrid.removeChild(pGrid.firstChild);
      const checks = lp.checks || {};
      const details = lp.details || {};
      document.getElementById('probe-meta').textContent = lp.ts ? `Last probe: ${lp.ts} (${lp.total} checks)` : 'No probe run yet';
      for (const [k, ok] of Object.entries(checks)) {
        const card = document.createElement('div');
        card.className = 'probe-item';
        const top = document.createElement('div');
        top.className = 'probe-top';
        const name = document.createElement('span');
        name.textContent = k;
        const st = document.createElement('span');
        st.className = `pill ${ok ? 'ok' : 'bad'}`;
        st.textContent = ok ? 'PASS' : 'FAIL';
        top.append(name, st);
        const det = document.createElement('div');
        det.className = 'probe-detail';
        det.textContent = details[k] || '';
        card.append(top, det);
        pGrid.appendChild(card);
      }

      const cBody = document.getElementById('containers-tbody');
      while (cBody.firstChild) cBody.removeChild(cBody.firstChild);
      const cList = data.containers || [];
      const fw = data.faces_watcher;
      const fwTxt = fw ? ` · faces-watcher: ${fw.current_limit_mb}MiB (${fw.alerts_in_window}/${Number(fw.max_alerts_before_raise || 2) + 1} in ${fw.window_minutes}m, escalations=${(fw.escalations || []).length})` : '';
      document.getElementById('container-summary').textContent = `${cList.length} containers${fwTxt}`;
      for (const c of cList) {
        const tr = document.createElement('tr');
        setCell(tr, 'th', (c.name || '').replace('sentinel-e2e-', ''));
        setCell(tr, 'td', c.cpu || '--', 'CPU');
        setCell(tr, 'td', c.mem_usage || '--', 'Memory');
        setCell(tr, 'td', c.net_io || '--', 'Net I/O');
        setCell(tr, 'td', String(c.restarts ?? 0), 'Restarts');
        setCell(tr, 'td', c.status || '--', 'Status');
        cBody.appendChild(tr);
      }

      const gpuApps = (data.gpu_apps || []).map((a) => `${a.owner}:${(a.process || '').split('/').pop()}=${a.vram_mb}MiB`).join(', ');
      document.getElementById('disks-list').textContent =
        'Disks: ' + (host.disks || []).map((d) => `${d.mount} ${d.used_gb}/${d.total_gb} GB (${d.used_pct}%)`).join(' · ')
        + (gpuApps ? ' | GPU Procs: ' + gpuApps : '');
      document.getElementById('disk-summary').textContent = `${(data.gpu_apps || []).length} CUDA procs`;

      const aBody = document.getElementById('alerts-tbody');
      while (aBody.firstChild) aBody.removeChild(aBody.firstChild);
      for (const a of (db.recent_alerts || [])) {
        const tr = document.createElement('tr');
        setCell(tr, 'th', String(a.id));
        setCell(tr, 'td', String(a.camera_id), 'Cam');
        setCell(tr, 'td', String(a.alert_type || ''), 'Type');
        setCell(tr, 'td', String(a.severity || ''), 'Severity');
        setCell(tr, 'td', a.confidence != null ? Number(a.confidence).toFixed(2) : '--', 'Conf');
        setCell(tr, 'td', String(a.created_at || ''), 'Timestamp');
        aBody.appendChild(tr);
      }

      renderLogs();
    }

    function renderLogs() {
      if (!latestData) return;
      const logs = (latestData.logs || {})[activeLogSvc] || [];
      document.getElementById('log-view').textContent = logs.join('\n') || '(no recent log lines)';
      const errs = Object.entries(latestData.log_error_hits || {}).filter(([, n]) => n > 0).map(([k, n]) => `${k}:${n}`);
      document.getElementById('log-errors-badge').textContent = errs.length ? `Error hits -> ${errs.join(', ')}` : '0 error/traceback hits in recent tails';
    }

    async function refreshNow(force = false) {
      try {
        const res = await fetch('/api/telemetry' + (force ? '?refresh=1' : ''));
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const data = await res.json();
        renderDashboard(data);
      } catch (err) {
        document.getElementById('subtitle').textContent = 'Collector error: ' + err.message;
        document.getElementById('conn-pulse').className = 'pulse bad';
      }
    }

    async function updatePromptPreview() {
      const note = document.getElementById('prompt-note').value;
      const focus = document.getElementById('prompt-focus').value;
      const res = await fetch('/api/prompt', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note, focus }),
      });
      const j = await res.json();
      document.getElementById('ai-prompt-box').textContent = j.prompt || '';
    }

    document.getElementById('refresh-btn').addEventListener('click', () => refreshNow(true));
    document.getElementById('checkin-btn').addEventListener('click', async () => {
      const btn = document.getElementById('checkin-btn');
      const prev = btn.textContent;
      btn.textContent = 'Saving checkpoint...';
      try {
        const res = await fetch('/api/checkin', { method: 'POST' });
        if (res.ok) {
          const j = await res.json();
          if (j.telemetry) renderDashboard(j.telemetry);
        }
      } finally {
        btn.textContent = prev;
      }
    });
    document.querySelectorAll('.tab-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        activeLogSvc = btn.dataset.svc;
        document.querySelectorAll('.tab-btn').forEach((b) => b.setAttribute('aria-pressed', String(b === btn)));
        renderLogs();
      });
    });

    const dialog = document.getElementById('prompt-dialog');
    document.getElementById('open-prompt-btn').addEventListener('click', async () => {
      await refreshNow(true);
      await updatePromptPreview();
      dialog.showModal();
      const copyBtn = document.getElementById('copy-prompt-btn');
      const box = document.getElementById('ai-prompt-box');
      await copyTargetText(copyBtn, box);
    });
    document.getElementById('close-prompt-btn').addEventListener('click', () => dialog.close());
    document.getElementById('prompt-note').addEventListener('input', updatePromptPreview);
    document.getElementById('prompt-focus').addEventListener('change', updatePromptPreview);

    refreshNow(true);
    setInterval(() => {
      if (document.getElementById('auto-refresh').checked) refreshNow(false);
    }, 10000);
  </script>
</body>
</html>
"""


class DashboardState:
    def __init__(self, *, host: str, stress_dir: str, project: str) -> None:
        self.host = host
        self.stress_dir = stress_dir
        self.project = project
        self._lock = threading.Lock()
        self._cache: dict[str, Any] | None = None
        self._cache_ts = 0.0

    def get_telemetry(self, force: bool = False) -> dict[str, Any]:
        with self._lock:
            now = time.monotonic()
            if not force and self._cache is not None and (now - self._cache_ts) < 4.5:
                return self._cache
        try:
            fresh = collect_telemetry(host=self.host, stress_dir=self.stress_dir, project=self.project)
        except Exception as exc:
            fresh = {
                "collected_at": datetime.now(timezone.utc).isoformat(),
                "ssh_host": self.host,
                "collector_ok": False,
                "error": str(exc),
            }
        with self._lock:
            self._cache = fresh
            self._cache_ts = time.monotonic()
            return fresh


def make_handler(state: DashboardState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path in {"/", "/index.html"}:
                body = DASHBOARD_HTML.encode("utf-8")
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if parsed.path == "/api/telemetry":
                qs = parse_qs(parsed.query)
                force = qs.get("refresh", ["0"])[0] == "1"
                self._send_json(HTTPStatus.OK, state.get_telemetry(force=force))
                return
            if parsed.path == "/health":
                self._send_json(HTTPStatus.OK, {"status": "ok", "host": state.host})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/api/checkin":
                data = state.get_telemetry(force=True)
                try:
                    baseline = save_remote_checkin_baseline(
                        host=state.host,
                        stress_dir=state.stress_dir,
                        data=data,
                    )
                    data["checkin_baseline"] = baseline
                    data["checkin"] = compute_checkin_deltas(data)
                except Exception as exc:
                    self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "baseline": baseline, "telemetry": data})
                return
            if parsed.path == "/api/prompt":
                n = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(min(n, 65536)) if n > 0 else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8") or "{}")
                except Exception:
                    req = {}
                data = state.get_telemetry(force=False)
                prompt = build_ai_prompt(
                    data,
                    user_note=str(req.get("note") or ""),
                    focus=str(req.get("focus") or "routine"),
                )
                self._send_json(HTTPStatus.OK, {"prompt": prompt})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"detail": "Not found"})

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="Sentinel Live Node Vitals & 72h Stress Dashboard")
    parser.add_argument("--host", default=os.getenv("SENTINEL_MONITOR_HOST", "homeserv"))
    parser.add_argument("--stress-dir", default=os.getenv("SENTINEL_STRESS_DIR", "~/sentinel-e2e/stress-72h"))
    parser.add_argument("--project", default=os.getenv("SENTINEL_COMPOSE_PROJECT", "sentinel-e2e"))
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()

    state = DashboardState(host=args.host, stress_dir=args.stress_dir, project=args.project)
    server = ThreadingHTTPServer((args.bind, args.port), make_handler(state))
    print(f"Sentinel Vitals Dashboard listening on http://{args.bind}:{args.port} (monitoring host={args.host})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
