#!/usr/bin/env python3
"""Sentinel AI Diagnostic Tool

Checks all system components and outputs a clean report.
Run on the Jetson: sudo -u sentinel /opt/sentinel/venv/bin/python scripts/sentinel-diagnose.py

Or: sudo sentinel-diagnose (if symlinked to /usr/local/bin/)
"""

import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

# ANSI colors
GREEN = "\033[92m"
RED = "\033[91m"
YELLOW = "\033[93m"
CYAN = "\033[96m"
RESET = "\033[0m"
BOLD = "\033[1m"


def ok(msg: str) -> str:
    return f"  {GREEN}✓{RESET} {msg}"


def fail(msg: str) -> str:
    return f"  {RED}✗{RESET} {msg}"


def warn(msg: str) -> str:
    return f"  {YELLOW}!{RESET} {msg}"


def info(msg: str) -> str:
    return f"  {CYAN}i{RESET} {msg}"


def section(title: str) -> str:
    return f"\n{BOLD}{'=' * 50}\n  {title}\n{'=' * 50}{RESET}"


def run(cmd: list[str], timeout: int = 5) -> tuple[str, bool]:
    """Run an explicit argv command list (never a shell string), returning (output, success)."""
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, shell=False
        )
        return result.stdout.strip(), result.returncode == 0
    except subprocess.TimeoutExpired:
        return "timeout", False
    except Exception as e:
        return str(e), False


def run_combined(cmd: list[str], timeout: int = 5) -> tuple[str, bool]:
    """Run an explicit argv list and capture combined stdout+stderr."""
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, shell=False
        )
        combined = "\n".join(p for p in (result.stdout.strip(), result.stderr.strip()) if p)
        return combined, result.returncode == 0
    except subprocess.TimeoutExpired:
        return "timeout", False
    except Exception as e:
        return str(e), False


def check_service(name: str) -> str:
    output, _success = run(["systemctl", "is-active", name])
    if output == "active":
        return ok(f"{name}: running")
    elif output == "inactive":
        return fail(f"{name}: stopped")
    else:
        return warn(f"{name}: {output}")


def main():
    print(f"\n{BOLD}Sentinel AI Diagnostic Report{RESET}")
    print(f"Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}")

    # --- Services ---
    print(section("Services"))
    for svc in [
        "sentinel-inference", "sentinel-api", "sentinel-worker",
        "sentinel-watchdog", "redis-server", "nginx",
    ]:
        print(check_service(svc))

    # Also check for uvicorn if sentinel-api isn't a service yet
    uvicorn_out, _ = run(["pgrep", "-c", "uvicorn"])
    if uvicorn_out.isdigit() and int(uvicorn_out) > 0:
        print(ok(f"uvicorn: {uvicorn_out} worker(s) running"))
    else:
        svc_out, _ = run(["systemctl", "is-active", "sentinel-api"])
        if svc_out != "active":
            print(fail("uvicorn: not running"))

    # --- Cameras ---
    print(section("Cameras"))
    devices_out, _ = run_combined(["v4l2-ctl", "--list-devices"])
    if devices_out:
        for line in devices_out.split("\n"):
            if "/dev/video" in line:
                dev = line.strip()
                print(ok(f"Device found: {dev}"))
            elif line.strip() and not line.startswith("\t"):
                print(info(line.strip()))
    else:
        print(fail("No video devices detected"))

    # Check if pipeline is publishing frames
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
        from sentinel.utils.transient_redis import get_transient_redis

        r = get_transient_redis()
        keys = [
            key for key in r.scan_iter(match="sentinel:frame:*", count=100)
            if not key.endswith(b":demand")
        ]
        if keys:
            for key in keys:
                cam_id = key.decode().split(":")[-1]
                ttl = r.ttl(key)
                print(ok(f"Camera {cam_id}: capture reader publishing (TTL={ttl}s)"))
        else:
            print(warn("No camera stills in redis-transient (is inference running?)"))
    except Exception:
        print(warn("Cannot reach redis-transient to check camera streams"))

    # --- Memory ---
    print(section("Memory"))
    free_out, _ = run(["free", "-m"])
    mem_out = next((line for line in free_out.splitlines() if "Mem" in line), "")
    if mem_out:
        parts = mem_out.split()
        total, used = int(parts[1]), int(parts[2])
        pct = used / total * 100
        msg = f"RAM: {used}MB / {total}MB ({pct:.0f}% used)"
        if pct > 90:
            print(fail(msg + " — CRITICAL"))
        elif pct > 80:
            print(warn(msg + " — high"))
        else:
            print(ok(msg))

    # --- Disk ---
    print(section("Disk"))
    df_out, _ = run(["df", "-h", "/mnt/sentinel-data"])
    disk_lines = df_out.splitlines()
    disk_out = disk_lines[-1] if disk_lines else ""
    if disk_out:
        parts = disk_out.split()
        pct = int(parts[4].replace("%", ""))
        msg = f"Storage: {parts[2]} used / {parts[1]} total ({pct}%)"
        if pct > 95:
            print(fail(msg + " — CRITICAL"))
        elif pct > 80:
            print(warn(msg + " — getting full"))
        else:
            print(ok(msg))

    clips_out, _ = run(["du", "-sh", "/mnt/sentinel-data/clips/"])
    if clips_out:
        print(info(f"Clips: {clips_out.split()[0]}"))
    db_out, _ = run(["du", "-sh", "/mnt/sentinel-data/analytics/"])
    if db_out:
        print(info(f"Database: {db_out.split()[0]}"))

    # --- GPU ---
    print(section("GPU & Temperature"))
    for i, zone_path in enumerate(sorted(Path("/sys/devices/virtual/thermal").glob("thermal_zone*/temp"))):
        try:
            with open(zone_path, "rb") as f:
                raw = f.read()
            if not raw or not raw.strip():
                continue
            temp = int(raw.strip()) / 1000
            zone_name = zone_path.parent.name
            if temp > 85:
                print(fail(f"{zone_name}: {temp:.0f}°C — THROTTLING"))
            elif temp > 75:
                print(warn(f"{zone_name}: {temp:.0f}°C — warm"))
            elif temp > 0:
                print(ok(f"{zone_name}: {temp:.0f}°C"))
        except (ValueError, PermissionError):
            pass

    # Check CUDA
    try:
        cuda_out, cuda_ok = run(
            [
                "/opt/sentinel/venv/bin/python",
                "-c",
                "import torch; print(torch.cuda.is_available())",
            ],
            timeout=15,
        )
        if cuda_ok and "True" in cuda_out:
            print(ok("CUDA: available"))
        else:
            print(fail(f"CUDA: not available ({cuda_out})"))
    except Exception:
        print(warn("Cannot check CUDA"))

    # --- TensorRT Engine ---
    print(section("AI Models"))
    models_dir = Path("/mnt/sentinel-data/models")
    if models_dir.exists():
        for engine in models_dir.glob("*.engine"):
            size_mb = engine.stat().st_size / 1024 / 1024
            print(ok(f"{engine.name}: {size_mb:.1f} MB"))

        for pt in models_dir.glob("*.pt"):
            print(info(f"{pt.name}: PyTorch weights"))

        if not list(models_dir.glob("*.engine")):
            print(fail("No TensorRT engine files found — inference will be slow"))
    else:
        print(fail("Models directory not found"))

    # --- Network ---
    print(section("Network"))
    ip_out, _ = run(["hostname", "-I"])
    if ip_out:
        print(ok(f"IP: {ip_out.split()[0]}"))

    # Check API endpoint
    api_out, api_ok = run(["curl", "-s", "-k", "https://localhost:8443/health"])
    if api_ok and "ok" in api_out:
        print(ok("API: responding"))
    else:
        print(fail(f"API: not responding ({api_out[:50]})"))

    # Check external connectivity
    ext_out, ext_ok = run(
        [
            "curl",
            "-s",
            "--max-time",
            "3",
            "https://api.telegram.org/",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
        ]
    )
    if ext_ok and ext_out.strip() == "200":
        print(ok("Internet: connected (Telegram reachable)"))
    else:
        print(warn("Internet: cannot reach Telegram API"))

    redis_out, redis_ok = run(["redis-cli", "ping"])
    if redis_ok and "PONG" in redis_out:
        print(ok("Redis: responding"))
    else:
        print(fail("Redis: not responding"))

    # --- Recent Errors ---
    print(section("Recent Errors (last 20)"))
    err_pattern = re.compile(r"error|fail|exception|traceback", re.IGNORECASE)
    found_any_error = False
    for svc in ["sentinel-inference", "sentinel-api", "sentinel-worker", "sentinel-watchdog"]:
        raw_log, _ = run(["journalctl", "-u", svc, "--no-pager", "-n", "100"])
        matched = [line for line in raw_log.splitlines() if err_pattern.search(line)]
        if matched:
            found_any_error = True
            print(f"  {YELLOW}{svc}:{RESET}")
            for line in matched[-5:]:
                print(f"    {line.strip()[:120]}")

    if not found_any_error:
        print(ok("No recent errors found"))

    # --- License ---
    print(section("License"))
    try:
        from sentinel.license import validate_license
        lic = validate_license()
        if lic.expired and not lic.in_grace_period:
            print(fail(f"EXPIRED: {lic.message}"))
        elif lic.expired:
            print(warn(f"GRACE PERIOD: {lic.message}"))
        elif lic.days_until_expiry < 30:
            print(warn(f"Expiring soon: {lic.message}"))
        else:
            print(ok(f"{lic.message}"))
        print(info(f"Customer: {lic.customer_name}"))
        print(info(f"Device ID: {lic.device_id}"))
        print(info(f"Max cameras: {lic.max_cameras}"))
    except Exception as e:
        print(warn(f"Cannot check license: {e}"))

    # --- Summary ---
    print(section("Summary"))
    uptime_out, _ = run(["uptime", "-p"])
    print(info(f"Uptime: {uptime_out}"))

    print()


if __name__ == "__main__":
    main()
