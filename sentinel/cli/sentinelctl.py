"""Unified Command-Line Interface (sentinelctl) for Sentinel AI."""

from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import platform
import shutil
import socket
import sys
import time
from typing import Any
from urllib.parse import urlsplit
import uuid

try:
    import cv2
except ImportError:
    cv2 = None  # type: ignore[assignment]
import numpy as np

from sentinel.version import __version__

_CONTRACT_ONLY_CAPABILITIES = frozenset({"plugins", "mesh"})
_EXPERIMENTAL_CAPABILITIES = frozenset({"multi_modal_sensors", "vlm_triage"})


def print_banner() -> None:
    print("=" * 60)
    print("  SENTINEL AI: Unified Edge Intelligence CLI (sentinelctl)")
    print(f"  Version: {__version__} | Edge Intelligence Diagnostics CLI")
    print("=" * 60)


def _capability_badge(cap: dict[str, Any]) -> str:
    """Return an honest status badge for a capability manifest entry."""
    if cap.get("ready"):
        return "READY"
    key = str(cap.get("key", ""))
    if key in _CONTRACT_ONLY_CAPABILITIES:
        return "CONTRACT_ONLY"
    if key in _EXPERIMENTAL_CAPABILITIES:
        return "EXPERIMENTAL"
    return "UNPROVISIONED"


def _query_key_vault_status() -> dict[str, Any]:
    """Query live KeyVault / HardwareRootOfTrust custody status without faking hardware."""
    try:
        from sentinel.security.hardware_rot import HardwareRootOfTrust  # noqa: PLC0415

        status = HardwareRootOfTrust().status()
        return {"available": True, **status}
    except Exception as exc:
        return {
            "available": False,
            "custody_assurance": "unavailable",
            "backend_type": "unavailable",
            "tpm_2_0_present": False,
            "tpm_sealed_active": False,
            "wrap_key_separated": False,
            "error": str(exc),
        }


def cmd_version(args: argparse.Namespace) -> int:
    """Print version, live capability manifest, and honest KeyVault custody telemetry."""
    from sentinel.capabilities import capability_manifest  # noqa: PLC0415
    from sentinel.config import load_config  # noqa: PLC0415

    config = load_config()
    manifest = capability_manifest(config)
    kv_status = _query_key_vault_status()

    badged_capabilities: list[dict[str, Any]] = []
    for cap in manifest.get("capabilities", []):
        badge = _capability_badge(cap)
        badged_capabilities.append(
            {
                "key": cap["key"],
                "label": cap["label"],
                "badge": badge,
                "available": bool(cap.get("available", False)),
                "ready": bool(cap.get("ready", False)),
                "reason": cap.get("reason"),
            }
        )

    payload = {
        "version": __version__,
        "architecture": platform.machine(),
        "system": platform.system(),
        "release": platform.release(),
        "python": sys.version.split()[0],
        "model": manifest.get("model"),
        "precision": manifest.get("precision"),
        "model_ready": bool(manifest.get("model_ready", False)),
        "hardware_acceleration": manifest.get("hardware_acceleration", {}),
        "key_vault": kv_status,
        "capabilities": badged_capabilities,
        "capability_manifest": manifest,
    }

    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2))
        return 0

    hw = payload["hardware_acceleration"]
    print(f"Sentinel AI Platform: v{__version__}")
    print(f"Architecture: {payload['architecture']} ({payload['system']} {payload['release']})")
    print(f"Python Runtime: {payload['python']}")
    print(
        f"Hardware Acceleration: backend={hw.get('backend', 'unknown')} "
        f"recommended={hw.get('recommended_backend', 'unknown')} "
        f"deepstream={bool(hw.get('has_deepstream', False))} "
        f"nvmm={bool(hw.get('has_nvmm', False))}"
    )
    print(
        f"KeyVault Custody: custody_assurance={kv_status.get('custody_assurance', 'unavailable')} "
        f"backend={kv_status.get('backend_type', 'unavailable')} "
        f"tpm_sealed={bool(kv_status.get('tpm_sealed_active', False))} "
        f"wrap_key_separated={bool(kv_status.get('wrap_key_separated', False))}"
    )
    print("\nCapability Matrix (live runtime probe):")
    for cap in badged_capabilities:
        reason_suffix = f" — {cap['reason']}" if cap.get("reason") else ""
        print(f"  [{cap['badge']}] {cap['label']} ({cap['key']}){reason_suffix}")
    return 0


def _probe_database_check(db_url: str) -> dict[str, Any]:
    """Verify database connectivity and post-migration postconditions."""
    from sqlalchemy import text  # noqa: PLC0415

    from sentinel.migrations.postconditions import (  # noqa: PLC0415
        verify_migration_postconditions,
    )
    from sentinel.models.base import get_engine  # noqa: PLC0415
    from sentinel.utils.network import redact_url_credentials  # noqa: PLC0415

    safe_url = redact_url_credentials(db_url)

    async def _run():
        engine = get_engine(db_url)
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            report = await verify_migration_postconditions(engine)
            return report
        finally:
            await engine.dispose()

    try:
        report = _run_async(_run())
        report_dict = report.to_dict()
        ok = bool(report.ok)
        failed = [c["name"] for c in report_dict.get("checks", []) if not c.get("ok")]
        msg = (
            "Connected and all migration postconditions passed"
            if ok
            else f"Migration postconditions failed: {', '.join(failed)}"
        )
        return {
            "name": "database",
            "status": "pass" if ok else "fail",
            "critical": True,
            "ok": ok,
            "message": msg,
            "details": {"url": safe_url, "postconditions": report_dict},
        }
    except Exception as exc:
        from sentinel.utils.camera_source import redact_credentials_in_text  # noqa: PLC0415

        return {
            "name": "database",
            "status": "fail",
            "critical": True,
            "ok": False,
            "message": f"Database check failed: {redact_credentials_in_text(str(exc))}",
            "details": {"url": safe_url},
        }


def _probe_redis_check(redis_url: str, timeout_s: float = 1.5) -> dict[str, Any]:
    """Ping the configured primary Redis instance with a bounded socket timeout."""
    from sentinel.utils.camera_source import redact_credentials_in_text  # noqa: PLC0415
    from sentinel.utils.network import redact_url_credentials  # noqa: PLC0415

    safe_url = redact_url_credentials(redis_url)
    t0 = time.perf_counter()
    try:
        import redis  # noqa: PLC0415

        client = redis.Redis.from_url(
            redis_url,
            socket_connect_timeout=timeout_s,
            socket_timeout=timeout_s,
            protocol=2,
        )
        try:
            pong = bool(client.ping())
        finally:
            client.close()
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "name": "redis",
            "status": "pass" if pong else "fail",
            "critical": True,
            "ok": pong,
            "message": f"Redis PING succeeded ({latency_ms} ms)" if pong else "Redis PING returned false",
            "details": {"url": safe_url, "latency_ms": latency_ms},
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "name": "redis",
            "status": "fail",
            "critical": True,
            "ok": False,
            "message": f"Redis unreachable: {redact_credentials_in_text(str(exc))}",
            "details": {"url": safe_url, "latency_ms": latency_ms},
        }


def _probe_gpu_check(config: Any) -> dict[str, Any]:
    """Probe real GPU/NVML availability and decode capabilities."""
    from dataclasses import asdict  # noqa: PLC0415

    from sentinel.inference.recommendation import probe_hardware  # noqa: PLC0415
    from sentinel.inference.zero_copy_decode import detect_decode_capabilities  # noqa: PLC0415

    hw = probe_hardware()
    decode_caps = detect_decode_capabilities()
    has_gpu = bool(hw.gpu_name or decode_caps.has_cuda or hw.is_jetson)
    requested_accel = str(getattr(config.inference, "hardware_acceleration", "auto")).lower()
    gpu_required = requested_accel in {"cuda", "deepstream", "gstreamer_nvmm"} or (
        str(getattr(config, "environment", "")).lower() == "production"
    )
    if has_gpu:
        status = "pass"
        ok = True
        label = hw.gpu_name or ("NVIDIA Jetson" if hw.is_jetson else "CUDA GPU")
        msg = f"GPU detected: {label} ({hw.gpu_memory_mb or 0} MB VRAM)"
    elif gpu_required:
        status = "fail"
        ok = False
        msg = f"No NVIDIA GPU/NVML detected (required by hardware_acceleration={requested_accel!r})"
    else:
        status = "warn"
        ok = True
        msg = "No NVIDIA GPU/NVML detected on host (non-production/auto mode)"
    return {
        "name": "gpu",
        "status": status,
        "critical": gpu_required,
        "ok": ok,
        "message": msg,
        "details": {
            "gpu_name": hw.gpu_name,
            "gpu_memory_mb": hw.gpu_memory_mb,
            "is_jetson": hw.is_jetson,
            "hardware_acceleration": requested_accel,
            "decode_capabilities": asdict(decode_caps),
        },
    }


def _probe_models_check(config: Any) -> dict[str, Any]:
    """Verify pinned detector, face, and PAD model availability."""
    from sentinel.capabilities import (  # noqa: PLC0415
        face_models_provisioned,
        model_is_provisioned,
    )
    from sentinel.faces.model_manifest import pad_model_status  # noqa: PLC0415

    detector_ok = bool(model_is_provisioned(config))
    faces_enabled = bool(getattr(config.faces, "enabled", False))
    faces_ok = bool(face_models_provisioned(config))
    pad_policy = str(getattr(config.faces, "pad_policy", "required")).lower()
    pad_ok, pad_reason = pad_model_status(config)

    issues: list[str] = []
    if not detector_ok:
        issues.append(
            f"detector model {config.inference.model_name!r} ({config.inference.precision}) not provisioned"
        )
    if faces_enabled and not faces_ok:
        issues.append("face models (yunet/sface) not provisioned")
    if faces_enabled and pad_policy == "required" and not pad_ok:
        issues.append(f"PAD model unverified: {pad_reason}")

    ok = len(issues) == 0
    return {
        "name": "models",
        "status": "pass" if ok else "fail",
        "critical": True,
        "ok": ok,
        "message": "All required pinned models are provisioned" if ok else "; ".join(issues),
        "details": {
            "detector_model": config.inference.model_name,
            "detector_provisioned": detector_ok,
            "faces_enabled": faces_enabled,
            "face_models_provisioned": faces_ok,
            "pad_policy": pad_policy,
            "pad_verified": pad_ok,
            "pad_reason": pad_reason,
        },
    }


def _probe_key_vault_check(config: Any) -> dict[str, Any]:
    """Verify KeyVault custody mode and availability."""
    kv = _query_key_vault_status()
    available = bool(kv.get("available", False))
    custody = str(kv.get("custody_assurance", "unavailable"))
    is_prod = str(getattr(config, "environment", "")).lower() == "production"

    if not available:
        return {
            "name": "key_vault",
            "status": "fail",
            "critical": True,
            "ok": False,
            "message": f"KeyVault unavailable: {kv.get('error', 'unknown error')}",
            "details": kv,
        }
    if is_prod and custody == "host_bound_only":
        return {
            "name": "key_vault",
            "status": "warn",
            "critical": False,
            "ok": True,
            "message": "KeyVault active in host_bound_only custody mode (configure TPM 2.0 or external wrap key for production)",
            "details": kv,
        }
    return {
        "name": "key_vault",
        "status": "pass",
        "critical": True,
        "ok": True,
        "message": f"KeyVault active (custody_assurance={custody}, backend={kv.get('backend_type')})",
        "details": kv,
    }


def _probe_startup_config_check(config: Any) -> dict[str, Any]:
    """Run startup configuration validation."""
    from sentinel.startup_validation import validate_startup_config  # noqa: PLC0415

    report = validate_startup_config(config, role="api", check_models=False)
    summary = report.summary_dict()
    ok = bool(report.ok)
    return {
        "name": "startup_config",
        "status": "pass" if ok else "fail",
        "critical": True,
        "ok": ok,
        "message": (
            f"Startup config valid ({summary['warning_count']} warning(s))"
            if ok
            else f"Startup config has {summary['error_count']} error(s)"
        ),
        "details": summary,
    }


def _probe_disk_memory_check(config: Any, min_disk_gb: float = 2.0) -> dict[str, Any]:
    """Verify disk headroom and system memory thresholds."""
    import psutil  # noqa: PLC0415

    target_path = Path(getattr(config.storage, "data_dir", "/"))
    probe_path = target_path if target_path.exists() else Path("/")
    usage = shutil.disk_usage(probe_path)
    free_gb = usage.free / (1024**3)
    total_gb = usage.total / (1024**3)
    disk_ok = free_gb >= min_disk_gb

    vm = psutil.virtual_memory()
    avail_mb = vm.available / (1024**2)
    mem_ok = vm.percent < 95.0 and avail_mb >= 256.0

    issues: list[str] = []
    if not disk_ok:
        issues.append(f"free disk {free_gb:.2f} GB < {min_disk_gb:.2f} GB on {probe_path}")
    if not mem_ok:
        issues.append(f"memory pressure ({vm.percent:.1f}% used, {avail_mb:.0f} MB available)")

    ok = disk_ok and mem_ok
    return {
        "name": "disk_memory",
        "status": "pass" if ok else "fail",
        "critical": True,
        "ok": ok,
        "message": (
            f"Storage {free_gb:.2f}/{total_gb:.2f} GB free; RAM {avail_mb:.0f} MB available ({vm.percent:.1f}% used)"
            if ok
            else "; ".join(issues)
        ),
        "details": {
            "disk_path": str(probe_path),
            "disk_free_gb": round(free_gb, 2),
            "disk_total_gb": round(total_gb, 2),
            "min_disk_gb": min_disk_gb,
            "disk_ok": disk_ok,
            "memory_available_mb": round(avail_mb, 1),
            "memory_percent": round(float(vm.percent), 1),
            "memory_ok": mem_ok,
        },
    }


def cmd_doctor(args: argparse.Namespace) -> int:
    """Perform real operational diagnostics across DB, Redis, GPU, models, KeyVault, config, and host resources."""
    from sentinel.config import load_config  # noqa: PLC0415

    as_json = bool(getattr(args, "json", False))
    config = load_config()
    db_url = _resolve_database_url(args)
    redis_timeout = float(getattr(args, "redis_timeout", 1.5))
    min_disk_gb = float(getattr(args, "min_disk_gb", 2.0))

    arch = platform.machine()
    is_jetson = os.path.exists("/etc/nv_tegra_release") or arch in ("aarch64", "arm64")
    platform_check = {
        "name": "platform",
        "status": "pass",
        "critical": False,
        "ok": True,
        "message": f"Python {sys.version.split()[0]} on {arch} ({platform.system()} {platform.release()})",
        "details": {
            "python": sys.version.split()[0],
            "architecture": arch,
            "system": platform.system(),
            "release": platform.release(),
            "is_jetson": is_jetson,
            "environment": config.environment,
            "opencv_available": cv2 is not None and hasattr(cv2, "VideoCapture"),
        },
    }

    checks = [
        platform_check,
        _probe_startup_config_check(config),
        _probe_database_check(db_url),
        _probe_redis_check(config.redis.url, timeout_s=redis_timeout),
        _probe_gpu_check(config),
        _probe_models_check(config),
        _probe_key_vault_check(config),
        _probe_disk_memory_check(config, min_disk_gb=min_disk_gb),
    ]

    failed_critical = [c["name"] for c in checks if c["critical"] and not c["ok"]]
    warnings = [c["name"] for c in checks if c["status"] == "warn"]
    all_ok = len(failed_critical) == 0

    payload = {
        "ok": all_ok,
        "version": __version__,
        "environment": config.environment,
        "failed_critical": failed_critical,
        "warnings": warnings,
        "checks": checks,
    }

    if as_json:
        print(json.dumps(payload, indent=2))
        return 0 if all_ok else 1

    print_banner()
    print("\n[+] Running Operational System Diagnostics...\n")
    for idx, chk in enumerate(checks, start=1):
        tag = str(chk["status"]).upper()
        print(f"  [{idx}] {chk['name']}: [{tag}] {chk['message']}")

    print("\n" + ("=" * 60))
    if all_ok:
        print("  DIAGNOSTICS PASSED: All critical Sentinel AI dependencies are healthy.")
        print("=" * 60 + "\n")
        return 0
    print(f"  DIAGNOSTICS FAILED: Critical failures in {', '.join(failed_critical)}.")
    print("=" * 60 + "\n")
    return 1


def _run_model_benchmark(model_path: Path, num_frames: int) -> dict[str, Any]:
    """Execute a real neural model forward-pass benchmark when --model is supplied."""
    if not model_path.is_file():
        raise FileNotFoundError(f"Model file not found: {model_path}")
    suffix = model_path.suffix.lower()
    if suffix != ".onnx":
        raise RuntimeError(
            f"Unsupported model format {suffix!r} for CLI benchmark; supply an .onnx model"
        )
    try:
        import onnxruntime as ort  # noqa: PLC0415
    except ImportError as exc:
        raise RuntimeError(
            "onnxruntime is not installed; cannot execute neural model benchmark"
        ) from exc

    session = ort.InferenceSession(str(model_path))
    inp = session.get_inputs()[0]
    shape = [dim if isinstance(dim, int) and dim > 0 else 1 for dim in inp.shape]
    dummy = np.random.rand(*shape).astype(np.float32)

    latencies: list[float] = []
    start_time = time.perf_counter()
    for _ in range(num_frames):
        t0 = time.perf_counter()
        _ = session.run(None, {inp.name: dummy})
        latencies.append((time.perf_counter() - t0) * 1000.0)
    total_time = time.perf_counter() - start_time

    return {
        "benchmark_type": "Model Inference Benchmark",
        "neural_model_executed": True,
        "model_path": str(model_path),
        "providers": session.get_providers(),
        "input_shape": shape,
        "frames": num_frames,
        "total_duration_s": round(total_time, 4),
        "fps": round(num_frames / total_time, 2) if total_time > 0 else 0.0,
        "mean_latency_ms": round(float(np.mean(latencies)), 2),
        "p95_latency_ms": round(float(np.percentile(latencies, 95)), 2),
    }


def cmd_benchmark(args: argparse.Namespace) -> int:
    """Run preprocess resize microbenchmark, or real neural inference benchmark when --model is supplied."""
    num_frames = max(1, int(getattr(args, "frames", 50)))
    model_arg = getattr(args, "model", None)
    as_json = bool(getattr(args, "json", False))

    if model_arg:
        try:
            result = _run_model_benchmark(Path(model_arg), num_frames)
        except Exception as exc:
            err_payload = {
                "ok": False,
                "benchmark_type": "Model Inference Benchmark",
                "neural_model_executed": False,
                "error": str(exc),
            }
            if as_json:
                print(json.dumps(err_payload, indent=2))
            else:
                print(f"Error: {exc}")
            return 1

        if as_json:
            print(json.dumps({"ok": True, **result}, indent=2))
            return 0

        print_banner()
        print(f"\n[+] Executing {result['benchmark_type']} ({num_frames} frames, model={result['model_path']})...")
        print(f"\nBenchmark Results ({num_frames} frames, providers={result['providers']}):")
        print(f"  Total Duration:     {result['total_duration_s']:.3f} s")
        print(f"  Average Throughput: {result['fps']:.1f} FPS")
        print(f"  Mean Latency:       {result['mean_latency_ms']:.2f} ms")
        print(f"  P95 Latency:        {result['p95_latency_ms']:.2f} ms")
        return 0

    # Honest resize/normalization microbenchmark (no neural model executed)
    frame = np.random.randint(0, 255, (1080, 1920, 3), dtype=np.uint8)
    start_time = time.perf_counter()
    latencies: list[float] = []

    for _ in range(num_frames):
        t0 = time.perf_counter()
        if cv2 is not None:
            resized = cv2.resize(frame, (640, 640), interpolation=cv2.INTER_LINEAR)
        else:
            resized = frame[::2, ::3][:540, :640]
        _ = resized.astype(np.float32) / 255.0
        _ = np.mean(resized)
        t1 = time.perf_counter()
        latencies.append((t1 - t0) * 1000.0)

    total_time = time.perf_counter() - start_time
    avg_latency = float(np.mean(latencies))
    p95_latency = float(np.percentile(latencies, 95))
    fps = num_frames / total_time if total_time > 0 else 0.0

    result = {
        "ok": True,
        "benchmark_type": "Preprocess Resize Microbenchmark",
        "neural_model_executed": False,
        "frames": num_frames,
        "total_duration_s": round(total_time, 4),
        "fps": round(fps, 2),
        "mean_latency_ms": round(avg_latency, 2),
        "p95_latency_ms": round(p95_latency, 2),
    }

    if as_json:
        print(json.dumps(result, indent=2))
        return 0

    print_banner()
    print(f"\n[+] Executing Preprocess Resize Microbenchmark ({num_frames} frames; no neural model executed)...")
    print(f"\nBenchmark Results ({num_frames} frames @ 1080p -> 640x640, resize+normalize only):")
    print(f"  Total Duration:     {total_time:.3f} s")
    print(f"  Average Throughput: {fps:.1f} FPS")
    print(f"  Mean Latency:       {avg_latency:.2f} ms")
    print(f"  P95 Latency:        {p95_latency:.2f} ms")
    return 0


def _build_rtsp_options_uri(uri: str) -> str:
    """Strip any embedded credentials before placing the URI on an RTSP OPTIONS line."""
    parts = urlsplit(uri)
    host = parts.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port_part = f":{parts.port}" if parts.port else ""
    path_part = parts.path or "/"
    query_part = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme}://{host}{port_part}{path_part}{query_part}"


def _redact_probe_uri(uri: str) -> str:
    """Redact ALL embedded credentials (both username and password) from a probe URI."""
    from sentinel.utils.camera_source import redact_camera_uri  # noqa: PLC0415

    parts = urlsplit(uri)
    if parts.scheme and (parts.username is not None or parts.password is not None):
        host = parts.hostname or ""
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port_part = f":{parts.port}" if parts.port else ""
        path_part = parts.path or ""
        query_part = f"?{parts.query}" if parts.query else ""
        return f"{parts.scheme}://<redacted>@{host}{port_part}{path_part}{query_part}"
    return redact_camera_uri(uri)


def cmd_camera_test(args: argparse.Namespace) -> int:
    """Perform a real bounded TCP/RTSP or local file/device reachability probe."""
    from sentinel.utils.camera_source import redact_credentials_in_text  # noqa: PLC0415

    uri = str(getattr(args, "uri", "") or "").strip()
    timeout_s = max(0.1, float(getattr(args, "timeout", 3.0)))
    as_json = bool(getattr(args, "json", False))

    if not uri:
        err = {"reachable": False, "uri": "", "error": "--uri is required for camera probe"}
        if as_json:
            print(json.dumps(err, indent=2))
        else:
            print("Error: --uri is required for camera probe.")
        return 1

    safe_uri = _redact_probe_uri(uri)
    parsed = urlsplit(uri)
    scheme = parsed.scheme.lower()
    t0 = time.perf_counter()

    if scheme in {"rtsp", "http", "https"}:
        default_port = {"rtsp": 554, "http": 80, "https": 443}[scheme]
        host = parsed.hostname
        try:
            port = parsed.port or default_port
        except ValueError as exc:
            result = {
                "uri": safe_uri,
                "scheme": scheme,
                "reachable": False,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "error": redact_credentials_in_text(f"Invalid port in URI: {exc}"),
            }
            if as_json:
                print(json.dumps(result, indent=2))
            else:
                print(f"[+] Probing camera stream at: {safe_uri} ...")
                print(f"  Stream probe status: UNREACHABLE ({result['error']})")
            return 1

        if not host:
            result = {
                "uri": safe_uri,
                "scheme": scheme,
                "reachable": False,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "error": "Missing host in stream URI",
            }
            if as_json:
                print(json.dumps(result, indent=2))
            else:
                print(f"[+] Probing camera stream at: {safe_uri} ...")
                print("  Stream probe status: UNREACHABLE (Missing host in stream URI)")
            return 1

        try:
            with socket.create_connection((host, port), timeout=timeout_s) as sock:
                sock.settimeout(timeout_s)
                rtsp_status_code: int | None = None
                rtsp_status_line: str | None = None
                if scheme == "rtsp":
                    clean_target = _build_rtsp_options_uri(uri)
                    request = (
                        f"OPTIONS {clean_target} RTSP/1.0\r\n"
                        "CSeq: 1\r\n"
                        "User-Agent: sentinelctl\r\n"
                        "\r\n"
                    ).encode("ascii")
                    sock.sendall(request)
                    raw = sock.recv(1024)
                    if not raw:
                        raise OSError("RTSP peer closed connection without a response")
                    first_line = raw.decode("latin-1", errors="replace").splitlines()[0].strip()
                    rtsp_status_line = redact_credentials_in_text(first_line)
                    parts = first_line.split()
                    if len(parts) < 2 or not parts[0].upper().startswith("RTSP/1."):
                        raise OSError(f"Invalid RTSP response: {rtsp_status_line}")
                    try:
                        rtsp_status_code = int(parts[1])
                    except ValueError as exc:
                        raise OSError(f"Unparseable RTSP status code in: {rtsp_status_line}") from exc
                    if rtsp_status_code >= 500:
                        raise OSError(f"RTSP server returned error: {rtsp_status_line}")

            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            result: dict[str, Any] = {
                "uri": safe_uri,
                "scheme": scheme,
                "host": host,
                "port": port,
                "reachable": True,
                "latency_ms": latency_ms,
            }
            if scheme == "rtsp":
                result["rtsp_status_code"] = rtsp_status_code
                result["rtsp_status_line"] = rtsp_status_line
                result["auth_required"] = rtsp_status_code == 401
            if as_json:
                print(json.dumps(result, indent=2))
            else:
                print(f"[+] Probing camera stream at: {safe_uri} ...")
                extra = f" ({rtsp_status_line})" if rtsp_status_line else ""
                print(f"  Stream probe status: REACHABLE{extra} [{latency_ms} ms]")
            return 0
        except (OSError, ValueError) as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            safe_err = redact_credentials_in_text(str(exc))
            result = {
                "uri": safe_uri,
                "scheme": scheme,
                "host": host,
                "port": port,
                "reachable": False,
                "latency_ms": latency_ms,
                "error": safe_err,
            }
            if as_json:
                print(json.dumps(result, indent=2))
            else:
                print(f"[+] Probing camera stream at: {safe_uri} ...")
                print(f"  Stream probe status: UNREACHABLE ({safe_err})")
            return 1

    if scheme and scheme != "file":
        result = {
            "uri": safe_uri,
            "scheme": scheme,
            "reachable": False,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            "error": f"Unsupported URI scheme: {scheme}",
        }
        if as_json:
            print(json.dumps(result, indent=2))
        else:
            print(f"[+] Probing camera stream at: {safe_uri} ...")
            print(f"  Stream probe status: UNREACHABLE (Unsupported URI scheme: {scheme})")
        return 1

    local_path = Path(parsed.path if scheme == "file" else uri)
    exists = local_path.exists()
    readable = exists and os.access(local_path, os.R_OK)
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if readable:
        size_bytes = local_path.stat().st_size if local_path.is_file() else None
        result = {
            "uri": safe_uri,
            "scheme": "local",
            "path": str(local_path),
            "reachable": True,
            "readable": True,
            "size_bytes": size_bytes,
            "latency_ms": latency_ms,
        }
        if as_json:
            print(json.dumps(result, indent=2))
        else:
            print(f"[+] Probing camera stream at: {safe_uri} ...")
            size_info = f" ({size_bytes} bytes)" if size_bytes is not None else ""
            print(f"  Local Media Source: REACHABLE{size_info}")
        return 0

    err_msg = "Local file or device does not exist" if not exists else "Local file or device is not readable"
    result = {
        "uri": safe_uri,
        "scheme": "local",
        "path": str(local_path),
        "reachable": False,
        "readable": False,
        "latency_ms": latency_ms,
        "error": err_msg,
    }
    if as_json:
        print(json.dumps(result, indent=2))
    else:
        print(f"[+] Probing camera stream at: {safe_uri} ...")
        print(f"  Local Media Source: UNREACHABLE ({err_msg})")
    return 1


def _run_async(coro):
    """Run an async coroutine cleanly whether or not an event loop is already active."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


def _resolve_database_url(args: argparse.Namespace) -> str:
    explicit = getattr(args, "database_url", None)
    if explicit:
        return str(explicit)
    env_url = os.environ.get("SENTINEL_DATABASE__URL") or os.environ.get("SENTINEL_DATABASE_URL")
    if env_url:
        return env_url
    env_path = os.environ.get("SENTINEL_DB_PATH")
    if env_path:
        if "://" in env_path:
            return env_path
        return f"sqlite+aiosqlite:///{Path(env_path).expanduser().resolve().as_posix()}"
    from sentinel.config import load_config  # noqa: PLC0415

    return load_config().database.url


def _resolve_optional_audit_db_url(args: argparse.Namespace) -> str | None:
    """Resolve DB URL for CLI audit logging without creating a stray SQLite file."""
    explicit = getattr(args, "database_url", None)
    if explicit:
        return str(explicit)
    env_url = os.environ.get("SENTINEL_DATABASE__URL") or os.environ.get("SENTINEL_DATABASE_URL")
    if env_url:
        return env_url
    env_path = os.environ.get("SENTINEL_DB_PATH")
    if env_path:
        if "://" in env_path:
            return env_path
        return f"sqlite+aiosqlite:///{Path(env_path).expanduser().resolve().as_posix()}"
    try:
        from sentinel.config import load_config

        cfg_url = load_config().database.url
    except Exception:  # noqa: BLE001
        return None
    if cfg_url.startswith("sqlite"):
        if ":memory:" in cfg_url or cfg_url.endswith(":///"):
            return None
        db_file = Path(cfg_url.split("sqlite+aiosqlite:///")[-1].split("sqlite:///")[-1])
        if not db_file.is_file():
            return None
    return cfg_url


async def _find_cli_idempotent_audit(
    engine: Any,
    *,
    action: str,
    command: str,
    execution_id: str,
) -> dict[str, Any] | None:
    """Look up a previously committed AuditLog outcome for (action, command, execution_id)."""
    from sqlalchemy import select

    from sentinel.models.audit import AuditLog
    from sentinel.models.base import get_session

    try:
        async for session in get_session(engine):
            result = await session.execute(
                select(AuditLog)
                .where(AuditLog.action == action)
                .order_by(AuditLog.id.desc())
                .limit(500)
            )
            for row in result.scalars().all():
                details = row.details if isinstance(row.details, dict) else None
                if (
                    details is not None
                    and details.get("execution_id") == execution_id
                    and details.get("command") == command
                    and isinstance(details.get("outcome"), dict)
                ):
                    cached = dict(details["outcome"])
                    cached["audit_log_id"] = row.id
                    cached["execution_id"] = execution_id
                    cached["idempotent_replay"] = True
                    return cached
    except Exception:  # noqa: BLE001
        return None
    return None


async def _record_cli_audit_outcome(
    engine: Any,
    *,
    action: str,
    resource_type: str,
    resource_id: str | None,
    command: str,
    execution_id: str,
    outcome: dict[str, Any],
    postcondition_ok: bool,
) -> tuple[int | None, str | None]:
    """Persist an AuditLog-linked operator CLI outcome; returns (audit_log_id, warning)."""
    from sqlalchemy import text

    from sentinel.models.audit import AuditLog
    from sentinel.models.base import get_session

    try:
        async for session in get_session(engine):
            tenant_row = (
                await session.execute(text("SELECT id FROM tenants ORDER BY id ASC LIMIT 1"))
            ).first()
            if tenant_row is None:
                return None, "No tenant row exists in database; skipped AuditLog persistence"
            tenant_id = int(tenant_row[0])

            base_details: dict[str, Any] = {
                "command": command,
                "execution_id": execution_id,
                "postcondition_ok": bool(postcondition_ok),
            }
            entry = AuditLog(
                tenant_id=tenant_id,
                user_id=None,
                action=action,
                resource_type=resource_type,
                resource_id=resource_id,
                details=base_details,
                timestamp=datetime.now(UTC),
            )
            session.add(entry)
            await session.flush()

            persisted_outcome = dict(outcome)
            persisted_outcome["execution_id"] = execution_id
            persisted_outcome["audit_log_id"] = entry.id
            persisted_outcome["idempotent_replay"] = False
            persisted_outcome["postcondition_ok"] = bool(postcondition_ok)

            entry.details = {**base_details, "outcome": persisted_outcome}
            await session.commit()
            return entry.id, None
    except Exception as exc:  # noqa: BLE001
        return None, f"AuditLog persistence skipped: {exc}"
    return None, None


def _parse_pcr_indices(raw: str | None) -> tuple[int, ...]:
    if not raw:
        return (0, 7)
    parts = [part.strip() for part in str(raw).split(",") if part.strip()]
    if not parts:
        raise ValueError("PCR indices must contain at least one integer (e.g. '0,7')")
    indices = tuple(int(part) for part in parts)
    if any(idx < 0 or idx > 23 for idx in indices):
        raise ValueError(f"TPM 2.0 PCR indices must be in [0, 23], got {indices}")
    return indices


def _peek_sealed_vault_metadata(key_dir: Path) -> dict[str, Any] | None:
    from sentinel.provenance.key_vault import SEALED_STATE_FILENAME

    sealed_path = key_dir / SEALED_STATE_FILENAME
    if not sealed_path.is_file():
        return None
    try:
        data = json.loads(sealed_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def _resolve_current_wrap_provider(
    key_dir: Path,
    *,
    current_wrap_key_file: str | None = None,
    current_provider: str = "auto",
    pcr_indices: tuple[int, ...] = (0, 7),
    bind_machine_id: bool | None = None,
) -> Any:
    from sentinel.provenance.key_vault import (
        ExternalSecretWrapProvider,
        HostBoundSoftwareWrapProvider,
        TPM2WrapProvider,
        select_default_wrap_provider,
    )

    if current_wrap_key_file:
        return ExternalSecretWrapProvider(
            key_file=current_wrap_key_file,
            bind_machine_id=bind_machine_id,
            vault_dir=key_dir,
        )
    if current_provider == "host-bound":
        return HostBoundSoftwareWrapProvider()
    if current_provider == "tpm2":
        return TPM2WrapProvider(pcr_indices=pcr_indices)
    if current_provider == "external":
        return ExternalSecretWrapProvider(
            bind_machine_id=bind_machine_id,
            vault_dir=key_dir,
        )

    sealed = _peek_sealed_vault_metadata(key_dir)
    if sealed is not None:
        wb = str(sealed.get("wrap_backend") or sealed.get("backend_type") or "")
        if wb in {"host_bound_software_ratchet", "software_forward_ratchet"}:
            return HostBoundSoftwareWrapProvider()
        if wb == "tpm2_pcr_sealed":
            raw_pcrs = sealed.get("pcr_indices")
            eff_pcrs = (
                tuple(int(i) for i in raw_pcrs)
                if isinstance(raw_pcrs, list) and raw_pcrs
                else pcr_indices
            )
            return TPM2WrapProvider(pcr_indices=eff_pcrs)
        if wb == "external_secret_kek":
            mb = sealed.get("machine_bound") if bind_machine_id is None else bind_machine_id
            return ExternalSecretWrapProvider(
                bind_machine_id=mb,
                vault_dir=key_dir,
            )
    return select_default_wrap_provider(vault_dir=key_dir)


def _resolve_target_wrap_provider(
    key_dir: Path,
    *,
    new_wrap_key_file: str | None = None,
    target_provider: str = "auto",
    pcr_indices: tuple[int, ...] = (0, 7),
    bind_machine_id: bool | None = None,
) -> Any:
    from sentinel.provenance.key_vault import (
        ExternalSecretWrapProvider,
        HostBoundSoftwareWrapProvider,
        TPM2WrapProvider,
        select_default_wrap_provider,
    )

    env_mode = (
        os.environ.get("SENTINEL_ENVIRONMENT") or os.environ.get("SENTINEL_ENV") or ""
    ).strip().lower()
    if new_wrap_key_file:
        return ExternalSecretWrapProvider(
            key_file=new_wrap_key_file,
            bind_machine_id=bind_machine_id,
            vault_dir=key_dir,
            environment=env_mode,
        )
    if target_provider == "host-bound":
        return HostBoundSoftwareWrapProvider()
    if target_provider == "tpm2":
        return TPM2WrapProvider(pcr_indices=pcr_indices)
    if target_provider == "external":
        return ExternalSecretWrapProvider(
            bind_machine_id=bind_machine_id,
            vault_dir=key_dir,
            environment=env_mode,
        )
    return select_default_wrap_provider(vault_dir=key_dir, environment=env_mode)


def _resolve_recovery_wrap_provider(
    backup_dir: Path,
    *,
    wrap_key_file: str | None = None,
    provider: str = "auto",
    pcr_indices: tuple[int, ...] = (0, 7),
    bind_machine_id: bool | None = None,
) -> Any:
    from sentinel.provenance.key_vault import (
        ExternalSecretWrapProvider,
        HostBoundSoftwareWrapProvider,
        TPM2WrapProvider,
        select_default_wrap_provider,
    )

    if wrap_key_file:
        return ExternalSecretWrapProvider(
            key_file=wrap_key_file,
            bind_machine_id=bind_machine_id,
        )
    if provider == "host-bound":
        return HostBoundSoftwareWrapProvider()
    if provider == "tpm2":
        return TPM2WrapProvider(pcr_indices=pcr_indices)
    if provider == "external":
        return ExternalSecretWrapProvider(bind_machine_id=bind_machine_id)

    sealed = _peek_sealed_vault_metadata(backup_dir)
    env_file = (os.environ.get("SENTINEL_VAULT_WRAP_KEY_FILE") or "").strip()
    env_key = os.environ.get("SENTINEL_VAULT_WRAP_KEY") or ""
    if env_file or env_key:
        mb = (
            sealed.get("machine_bound")
            if (bind_machine_id is None and isinstance(sealed, dict) and "machine_bound" in sealed)
            else bind_machine_id
        )
        return ExternalSecretWrapProvider(bind_machine_id=mb)

    if sealed is not None:
        wb = str(sealed.get("wrap_backend") or sealed.get("backend_type") or "")
        if wb in {"host_bound_software_ratchet", "software_forward_ratchet"}:
            return HostBoundSoftwareWrapProvider()
        if wb == "tpm2_pcr_sealed":
            raw_pcrs = sealed.get("pcr_indices")
            eff_pcrs = (
                tuple(int(i) for i in raw_pcrs)
                if isinstance(raw_pcrs, list) and raw_pcrs
                else pcr_indices
            )
            return TPM2WrapProvider(pcr_indices=eff_pcrs)
        if wb == "external_secret_kek":
            return ExternalSecretWrapProvider(bind_machine_id=bind_machine_id)
    return select_default_wrap_provider()


def cmd_vault_status(args: argparse.Namespace) -> int:
    """Inspect live KeyVault / HardwareRootOfTrust custody tier and epoch status."""
    from sentinel.provenance.key_vault import default_key_vault_dir
    from sentinel.security.hardware_rot import HardwareRootOfTrust

    as_json = bool(getattr(args, "json", False))
    key_dir_arg = getattr(args, "key_dir", None)
    key_dir = Path(key_dir_arg).expanduser() if key_dir_arg else default_key_vault_dir()

    rot = None
    try:
        rot = HardwareRootOfTrust(key_dir=key_dir)
        kv_status = rot.vault.status()
        rot_status = rot.status()
        epochs = rot.vault.list_epochs()
        payload: dict[str, Any] = {
            "ok": True,
            "available": True,
            "key_dir": str(key_dir),
            "vault_id": kv_status["vault_id"],
            "epoch_count": len(epochs),
            "mlocked": bool(kv_status["mlocked"]),
            "persistent": bool(kv_status["persistent"]),
            **rot_status,
        }
    except Exception as exc:  # noqa: BLE001
        err_payload = {
            "ok": False,
            "available": False,
            "key_dir": str(key_dir),
            "custody_assurance": "unavailable",
            "backend_type": "unavailable",
            "tpm_sealed_active": False,
            "wrap_key_separated": False,
            "error": str(exc),
        }
        if as_json:
            print(json.dumps(err_payload, indent=2))
        else:
            print(f"KeyVault status: UNAVAILABLE ({exc})")
        return 1
    finally:
        if rot is not None:
            rot.vault.close()

    if as_json:
        print(json.dumps(payload, indent=2))
    else:
        print(
            f"KeyVault status: OK (vault_id={payload['vault_id']}, "
            f"custody_assurance={payload['custody_assurance']}, "
            f"backend={payload['backend_type']}, "
            f"tpm_sealed={payload['tpm_sealed_active']}, "
            f"wrap_key_separated={payload['wrap_key_separated']}, "
            f"epoch_id={payload['epoch_id']}, epochs={payload['epoch_count']})"
        )
    return 0


def cmd_vault_rewrap(args: argparse.Namespace) -> int:
    """Atomically re-seal KeyVault state under a target wrap provider with postcondition verification."""
    from sentinel.models.base import get_engine
    from sentinel.provenance.key_vault import (
        KeyVault,
        KeyVaultError,
        TPM2WrapProvider,
        default_key_vault_dir,
    )

    as_json = bool(getattr(args, "json", False))
    dry_run = bool(getattr(args, "dry_run", False))
    explicit_key = (getattr(args, "execution_id", None) or "").strip() or None
    exec_id = explicit_key or f"vault_rewrap_{uuid.uuid4().hex[:16]}"
    key_dir_arg = getattr(args, "key_dir", None)
    key_dir = Path(key_dir_arg).expanduser() if key_dir_arg else default_key_vault_dir()
    bind_machine_id: bool | None = (
        False if getattr(args, "no_bind_machine_id", False) else None
    )

    action = "cli.vault.rewrap"
    command = "sentinelctl vault rewrap"
    audit_db_url = _resolve_optional_audit_db_url(args)

    # Check idempotent replay before touching the vault when an explicit --execution-id is provided
    if not dry_run and explicit_key is not None and audit_db_url:
        async def _check_replay():
            engine = get_engine(audit_db_url)
            try:
                return await _find_cli_idempotent_audit(
                    engine,
                    action=action,
                    command=command,
                    execution_id=exec_id,
                )
            finally:
                await engine.dispose()

        cached = _run_async(_check_replay())
        if cached is not None:
            if as_json:
                print(json.dumps(cached, indent=2))
            else:
                print(
                    f"KeyVault rewrap [IDEMPOTENT REPLAY] [{exec_id}]: "
                    f"{cached.get('previous_backend')} -> {cached.get('new_backend')} "
                    f"(audit_log_id={cached.get('audit_log_id')})"
                )
            return 0 if cached.get("ok") else 1

    vault: KeyVault | None = None
    try:
        pcr_indices = _parse_pcr_indices(getattr(args, "pcr_indices", None))
        current_provider = _resolve_current_wrap_provider(
            key_dir,
            current_wrap_key_file=getattr(args, "current_wrap_key_file", None),
            current_provider=str(getattr(args, "current_provider", "auto") or "auto"),
            pcr_indices=pcr_indices,
            bind_machine_id=bind_machine_id,
        )
        target_provider = _resolve_target_wrap_provider(
            key_dir,
            new_wrap_key_file=getattr(args, "new_wrap_key_file", None),
            target_provider=str(getattr(args, "target_provider", "auto") or "auto"),
            pcr_indices=pcr_indices,
            bind_machine_id=bind_machine_id,
        )
        if isinstance(target_provider, TPM2WrapProvider) and not target_provider.is_available:
            raise KeyVaultError(
                "Target TPM 2.0 ESAPI backend is unavailable (requires /dev/tpmrm0 + tpm2_pytss)"
            )

        vault = KeyVault(key_dir=key_dir, wrap_provider=current_provider)

        if dry_run:
            target_status = target_provider.status()
            payload: dict[str, Any] = {
                "ok": True,
                "status": "dry_run",
                "dry_run": True,
                "execution_id": exec_id,
                "audit_log_id": None,
                "idempotent_replay": False,
                "key_dir": str(key_dir),
                "vault_id": vault.vault_id,
                "epoch_id": vault.current_epoch_id,
                "epochs_preserved": len(vault.list_epochs()),
                "current_backend": vault.backend_type,
                "current_custody_assurance": vault.custody_assurance,
                "target_backend": target_provider.backend_type,
                "target_custody_assurance": target_provider.custody_assurance,
                "target_wrap_key_separated": bool(target_status.get("wrap_key_separated", False)),
                "would_rewrap": True,
                "postcondition_ok": True,
            }
            if as_json:
                print(json.dumps(payload, indent=2))
            else:
                print(
                    f"KeyVault rewrap [DRY-RUN] [{exec_id}]: would rewrap vault {vault.vault_id} "
                    f"({vault.backend_type} -> {target_provider.backend_type}, "
                    f"epochs={payload['epochs_preserved']}; no files modified)"
                )
            return 0

        rewrap_res = vault.rewrap_sealed_state(target_provider)
        vault_id = vault.vault_id
        vault.close()
        vault = None

        # Postcondition check: fresh non-destructive recovery verification against persisted vault dir
        recovery_report = KeyVault.verify_recovery(key_dir, target_provider)
        postcondition_ok = bool(
            rewrap_res.get("ok")
            and rewrap_res.get("roundtrip_verified")
            and recovery_report.get("ok")
        )

        outcome: dict[str, Any] = {
            **rewrap_res,
            "ok": postcondition_ok,
            "status": "rewrapped" if postcondition_ok else "rewrapped_with_postcondition_failure",
            "dry_run": False,
            "execution_id": exec_id,
            "key_dir": str(key_dir),
            "postcondition_ok": postcondition_ok,
            "postcondition_recovery": recovery_report,
            "audit_log_id": None,
            "idempotent_replay": False,
        }

        audit_warning: str | None = None
        if audit_db_url:
            async def _persist_audit():
                engine = get_engine(audit_db_url)
                try:
                    return await _record_cli_audit_outcome(
                        engine,
                        action=action,
                        resource_type="key_vault",
                        resource_id=vault_id,
                        command=command,
                        execution_id=exec_id,
                        outcome=outcome,
                        postcondition_ok=postcondition_ok,
                    )
                finally:
                    await engine.dispose()

            audit_id, audit_warning = _run_async(_persist_audit())
            outcome["audit_log_id"] = audit_id
            if audit_warning:
                outcome["audit_warning"] = audit_warning

        if as_json:
            print(json.dumps(outcome, indent=2))
        else:
            print(
                f"KeyVault rewrap [APPLIED] [{exec_id}]: "
                f"{outcome['previous_backend']} -> {outcome['new_backend']} "
                f"(custody={outcome['new_custody_assurance']}, "
                f"epochs_preserved={outcome['epochs_preserved']}, "
                f"postcondition={'PASS' if postcondition_ok else 'FAIL'}, "
                f"audit_log_id={outcome['audit_log_id']})"
            )
        return 0 if postcondition_ok else 1
    except Exception as exc:  # noqa: BLE001
        err_payload = {
            "ok": False,
            "status": "failed",
            "dry_run": dry_run,
            "execution_id": exec_id,
            "key_dir": str(key_dir),
            "postcondition_ok": False,
            "audit_log_id": None,
            "idempotent_replay": False,
            "error": str(exc),
        }
        if as_json:
            print(json.dumps(err_payload, indent=2))
        else:
            print(f"KeyVault rewrap failed [{exec_id}]: {exc}")
        return 1
    finally:
        if vault is not None:
            vault.close()


def cmd_vault_verify_recovery(args: argparse.Namespace) -> int:
    """Verify a backed-up KeyVault directory unseals and passes sign/verify self-tests."""
    from sentinel.provenance.key_vault import KeyVault

    as_json = bool(getattr(args, "json", False))
    backup_dir = Path(str(args.backup_dir)).expanduser()
    bind_machine_id: bool | None = (
        False if getattr(args, "no_bind_machine_id", False) else None
    )

    try:
        pcr_indices = _parse_pcr_indices(getattr(args, "pcr_indices", None))
        provider = _resolve_recovery_wrap_provider(
            backup_dir,
            wrap_key_file=getattr(args, "wrap_key_file", None),
            provider=str(getattr(args, "provider", "auto") or "auto"),
            pcr_indices=pcr_indices,
            bind_machine_id=bind_machine_id,
        )
        report = KeyVault.verify_recovery(backup_dir, provider)
    except Exception as exc:  # noqa: BLE001
        err_payload = {
            "ok": False,
            "backup_dir": str(backup_dir),
            "error": str(exc),
        }
        if as_json:
            print(json.dumps(err_payload, indent=2))
        else:
            print(f"KeyVault recovery verification: FAIL ({exc})")
        return 1

    if as_json:
        print(json.dumps(report, indent=2))
    else:
        print(
            f"KeyVault recovery verification: PASS (vault_id={report['vault_id']}, "
            f"custody_assurance={report['custody_assurance']}, "
            f"backend={report['backend_type']}, "
            f"epoch_id={report['current_epoch_id']}, "
            f"epochs_verified={len(report['epochs_verified'])})"
        )
    return 0


def cmd_cameras_verify_credentials(args: argparse.Namespace) -> int:
    """Audit camera credential encryption/decryptability and optionally repair plaintext RTSP rows."""
    from sentinel.migrations.postconditions import (  # noqa: PLC0415
        verify_and_repair_camera_credentials,
    )
    from sentinel.models.base import get_engine  # noqa: PLC0415

    db_url = _resolve_database_url(args)
    repair = bool(getattr(args, "repair", False))
    dry_run = bool(getattr(args, "dry_run", False))
    explicit_key = (getattr(args, "execution_id", None) or "").strip() or None
    exec_id = explicit_key or f"cam_cred_repair_{uuid.uuid4().hex[:16]}"
    action = "cli.cameras.repair_credentials"
    command = "sentinelctl cameras verify-credentials --repair"

    async def _run():
        engine = get_engine(db_url)
        try:
            if repair and not dry_run and explicit_key is not None:
                cached = await _find_cli_idempotent_audit(
                    engine,
                    action=action,
                    command=command,
                    execution_id=exec_id,
                )
                if cached is not None:
                    return cached

            res = await verify_and_repair_camera_credentials(
                engine,
                repair=repair,
                dry_run=dry_run,
            )
            if repair:
                res["execution_id"] = exec_id
                res["idempotent_replay"] = False
                if dry_run:
                    res["audit_log_id"] = None
                else:
                    postcondition_ok = bool(res.get("ok", False))
                    res["postcondition_ok"] = postcondition_ok
                    audit_id, audit_warning = await _record_cli_audit_outcome(
                        engine,
                        action=action,
                        resource_type="camera_credentials",
                        resource_id="all",
                        command=command,
                        execution_id=exec_id,
                        outcome=res,
                        postcondition_ok=postcondition_ok,
                    )
                    res["audit_log_id"] = audit_id
                    if audit_warning:
                        res["audit_warning"] = audit_warning
            elif explicit_key is not None:
                res["execution_id"] = explicit_key
            return res
        finally:
            await engine.dispose()

    result = _run_async(_run())
    if getattr(args, "json", False):
        print(json.dumps(result, indent=2))
    else:
        if repair and result.get("idempotent_replay"):
            header = (
                f"Camera credentials repair [IDEMPOTENT REPLAY] [{result.get('execution_id')}]: "
                f"repaired={result['repaired']}, unresolved={result['unresolved_count']}, "
                f"audit_log_id={result.get('audit_log_id')}"
            )
        elif repair and dry_run:
            header = (
                f"Camera credentials repair [DRY-RUN] [{result.get('execution_id')}]: "
                f"would_repair={result['would_repair']}"
            )
        elif repair:
            header = (
                f"Camera credentials repair [APPLIED] [{result.get('execution_id')}]: "
                f"repaired={result['repaired']}, unresolved={result['unresolved_count']}, "
                f"audit_log_id={result.get('audit_log_id')}"
            )
        else:
            header = (
                f"Camera credentials verification: {'PASS' if result['ok'] else 'FAIL'} "
                f"(rtsp={result['rtsp_cameras']}, unresolved={result['unresolved_count']})"
            )
        print(header)
        for item in result["findings"]:
            reasons = ",".join(item.get("reasons", []))
            print(
                f"  [UNRESOLVED] camera_id={item['camera_id']} uri={item['redacted_uri']} "
                f"reasons={reasons}"
            )
        for cp in result["unresolved_checkpoints"]:
            print(
                f"  [CHECKPOINT] migration={cp['migration_version']} task={cp['task_name']} "
                f"status={cp['status']} failed_rows={cp['failed_rows']}"
            )

    if repair and dry_run:
        return 0
    return 0 if result["ok"] else 1


def cmd_db_verify(args: argparse.Namespace) -> int:
    """Verify post-migration database postconditions."""
    from sentinel.migrations.postconditions import (  # noqa: PLC0415
        verify_migration_postconditions,
    )
    from sentinel.models.base import get_engine  # noqa: PLC0415

    db_url = _resolve_database_url(args)

    async def _run():
        engine = get_engine(db_url)
        try:
            return await verify_migration_postconditions(engine)
        finally:
            await engine.dispose()

    report = _run_async(_run())
    if getattr(args, "json", False):
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(f"Database postconditions: {'PASS' if report.ok else 'FAIL'} ({report.checked_at})")
        for check in report.checks:
            tag = "PASS" if check.ok else "FAIL"
            print(
                f"  [{tag}] {check.name} (unresolved={check.unresolved_count}): {check.message}"
            )
    return 0 if report.ok else 1


def cmd_db_repair(args: argparse.Namespace) -> int:
    """Inspect or repair resumable database migration backfills."""
    from sentinel.migrations.postconditions import (  # noqa: PLC0415
        repair_migration_backfills,
    )
    from sentinel.models.base import get_engine  # noqa: PLC0415

    db_url = _resolve_database_url(args)
    dry_run = bool(getattr(args, "dry_run", False))
    explicit_key = (getattr(args, "execution_id", None) or "").strip() or None
    exec_id = explicit_key or f"db_repair_{uuid.uuid4().hex[:16]}"
    action = "cli.db.repair"
    command = "sentinelctl db repair"

    async def _run():
        engine = get_engine(db_url)
        try:
            if not dry_run and explicit_key is not None:
                cached = await _find_cli_idempotent_audit(
                    engine,
                    action=action,
                    command=command,
                    execution_id=exec_id,
                )
                if cached is not None:
                    return cached

            res = await repair_migration_backfills(engine, dry_run=dry_run)
            res["execution_id"] = exec_id
            res["idempotent_replay"] = False
            if dry_run:
                res["audit_log_id"] = None
            else:
                after = res.get("postconditions_after") or {}
                postcondition_ok = bool(after.get("ok", False))
                res["postcondition_ok"] = postcondition_ok
                audit_id, audit_warning = await _record_cli_audit_outcome(
                    engine,
                    action=action,
                    resource_type="database",
                    resource_id="migrations",
                    command=command,
                    execution_id=exec_id,
                    outcome=res,
                    postcondition_ok=postcondition_ok,
                )
                res["audit_log_id"] = audit_id
                if audit_warning:
                    res["audit_warning"] = audit_warning
            return res
        finally:
            await engine.dispose()

    result = _run_async(_run())
    if getattr(args, "json", False):
        print(json.dumps(result, indent=2))
    else:
        if result.get("idempotent_replay"):
            mode = "IDEMPOTENT REPLAY"
        else:
            mode = "DRY-RUN" if dry_run else "APPLIED"
        print(
            f"Database backfill repair [{mode}] [{result.get('execution_id')}]: "
            f"would_repair={result['would_repair']}, repaired={result['repaired']}, "
            f"audit_log_id={result.get('audit_log_id')}"
        )
        m006 = result["migration_006"]
        m007 = result["migration_007"]
        print(
            f"  [006] incident_alerts: would_repair={m006['would_repair']}, "
            f"repaired={m006['repaired']}, malformed={len(m006['malformed_incident_ids'])}"
        )
        print(
            f"  [007] camera_credentials: would_repair={m007['would_repair']}, "
            f"repaired={m007['repaired']}, failed={len(m007['failed_camera_ids'])}"
        )
        after = result.get("postconditions_after")
        if after is not None:
            print(f"  Postconditions after repair: {'PASS' if after['ok'] else 'FAIL'}")

    if dry_run:
        return 0
    return 1 if result["migration_007"]["failed_camera_ids"] else 0


def cmd_evidence_verify(args: argparse.Namespace) -> int:
    """Independently verify a packaged Sentinel evidence bundle (.zip or directory)."""
    from sentinel.provenance.verifier import (  # noqa: PLC0415
        EvidenceVerificationReport,
        verify_evidence_bundle,
    )

    pubkey_pem: bytes | None = None
    pubkey_arg = getattr(args, "pubkey", None)
    if pubkey_arg:
        pubkey_path = Path(pubkey_arg)
        try:
            pubkey_pem = pubkey_path.read_bytes()
        except OSError as exc:
            report = EvidenceVerificationReport(
                valid=False,
                clip_sha256_valid=False,
                receipt_signature_valid=False,
                block_hash_valid=None,
                merkle_inclusion_valid=None,
                seal_signature_valid=None,
                errors=[f"Unable to read public key PEM {pubkey_path}: {exc}"],
                details={"bundle_path": str(args.bundle_path), "pubkey_path": str(pubkey_path)},
            )
            if getattr(args, "json", False):
                print(json.dumps(report.to_dict(), indent=2))
            else:
                print(f"Evidence bundle verification: FAIL\n  - {report.errors[0]}")
            return 1

    report = verify_evidence_bundle(args.bundle_path, public_key_pem=pubkey_pem)
    if getattr(args, "json", False):
        print(json.dumps(report.to_dict(), indent=2))
    else:
        print(f"Evidence bundle verification: {'PASS' if report.valid else 'FAIL'}")
        checks = [
            ("clip_sha256_valid", report.clip_sha256_valid),
            ("receipt_signature_valid", report.receipt_signature_valid),
            ("block_hash_valid", report.block_hash_valid),
            ("merkle_inclusion_valid", report.merkle_inclusion_valid),
            ("seal_signature_valid", report.seal_signature_valid),
        ]
        for label, status_val in checks:
            tag = "N/A" if status_val is None else ("PASS" if status_val else "FAIL")
            print(f"  [{tag}] {label}")
        for err in report.errors:
            print(f"  - {err}")
    return 0 if report.valid else 1


def build_parser() -> argparse.ArgumentParser:
    """Build sentinelctl command-line arguments parser."""
    parser = argparse.ArgumentParser(
        prog="sentinelctl",
        description="Sentinel AI: Unified Edge Intelligence and Diagnostics CLI",
    )
    subparsers = parser.add_subparsers(dest="subcommand", help="Available subcommands")

    # version
    version_parser = subparsers.add_parser(
        "version", help="Show Sentinel AI version, live capabilities, and KeyVault custody"
    )
    version_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON version and capability manifest",
    )

    # doctor / diagnostics
    doctor_parser = subparsers.add_parser(
        "doctor", help="Run real operational dependency diagnostics and health checks"
    )
    doctor_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON diagnostics report",
    )
    doctor_parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="SQLAlchemy database URL (defaults to SENTINEL_DATABASE_URL / config)",
    )
    doctor_parser.add_argument(
        "--redis-timeout",
        type=float,
        default=1.5,
        help="Redis ping timeout in seconds (default: 1.5)",
    )
    doctor_parser.add_argument(
        "--min-disk-gb",
        type=float,
        default=2.0,
        help="Minimum required free disk headroom in GB (default: 2.0)",
    )

    # benchmark
    bench_parser = subparsers.add_parser(
        "benchmark", help="Run preprocess resize microbenchmark (or model benchmark with --model)"
    )
    bench_parser.add_argument(
        "--frames", type=int, default=50, help="Number of benchmark frames (default: 50)"
    )
    bench_parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Optional path to an ONNX model to execute a real neural inference benchmark",
    )
    bench_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON benchmark results",
    )

    # camera
    cam_parser = subparsers.add_parser("camera", help="Camera stream diagnostics")
    cam_sub = cam_parser.add_subparsers(dest="camera_action", help="Camera action")
    probe_parser = cam_sub.add_parser(
        "probe", help="Perform bounded TCP/RTSP or local file/device reachability probe"
    )
    probe_parser.add_argument(
        "--uri", type=str, required=True, help="Camera RTSP/HTTP URI or local file/device path"
    )
    probe_parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="Socket connection and RTSP response timeout in seconds (default: 3.0)",
    )
    probe_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON probe output (credentials redacted)",
    )

    # cameras
    cams_parser = subparsers.add_parser(
        "cameras", help="Camera credential verification and fleet administration"
    )
    cams_sub = cams_parser.add_subparsers(dest="cameras_action", help="Cameras action")
    cams_verify_parser = cams_sub.add_parser(
        "verify-credentials",
        help="Verify all RTSP camera credentials are encrypted and decryptable (optionally repair)",
    )
    cams_verify_parser.add_argument(
        "--repair",
        action="store_true",
        help="Atomically encrypt unprotected plaintext RTSP credentials and clear 027 checkpoint",
    )
    cams_verify_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview repair counts without mutating the database",
    )
    cams_verify_parser.add_argument(
        "--execution-id",
        type=str,
        default=None,
        help="Operator execution identifier for audit-linked repair outcome and idempotent replay",
    )
    cams_verify_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output",
    )
    cams_verify_parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="SQLAlchemy database URL (defaults to SENTINEL_DATABASE_URL / config)",
    )

    # db
    db_parser = subparsers.add_parser("db", help="Database migration verification and repair")
    db_sub = db_parser.add_subparsers(dest="db_action", help="Database action")

    db_verify_parser = db_sub.add_parser(
        "verify", help="Verify database migration postconditions"
    )
    db_verify_parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="SQLAlchemy database URL (defaults to SENTINEL_DATABASE_URL / config)",
    )
    db_verify_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output",
    )

    db_repair_parser = db_sub.add_parser(
        "repair", help="Repair resumable migration backfills (006/007)"
    )
    db_repair_parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="SQLAlchemy database URL (defaults to SENTINEL_DATABASE_URL / config)",
    )
    db_repair_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report exact would-repair counts without mutating the database",
    )
    db_repair_parser.add_argument(
        "--execution-id",
        type=str,
        default=None,
        help="Operator execution identifier for audit-linked outcome and idempotent replay",
    )
    db_repair_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON output",
    )

    # vault
    vault_parser = subparsers.add_parser(
        "vault", help="KeyVault custody inspection, wrap-key rotation, and recovery drills"
    )
    vault_sub = vault_parser.add_subparsers(dest="vault_action", help="KeyVault action")

    vault_status_parser = vault_sub.add_parser(
        "status", help="Inspect live KeyVault custody tier, backend, and epoch status"
    )
    vault_status_parser.add_argument(
        "--key-dir",
        type=str,
        default=None,
        help="KeyVault directory path (defaults to SENTINEL_KEY_VAULT_DIR)",
    )
    vault_status_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON KeyVault status",
    )

    vault_rewrap_parser = vault_sub.add_parser(
        "rewrap", help="Atomically re-seal KeyVault state under a new wrap provider"
    )
    vault_rewrap_parser.add_argument(
        "--key-dir",
        type=str,
        default=None,
        help="KeyVault directory path (defaults to SENTINEL_KEY_VAULT_DIR)",
    )
    vault_rewrap_parser.add_argument(
        "--current-wrap-key-file",
        type=str,
        default=None,
        help="Path to the currently active external wrap key file (for key-to-key rotation)",
    )
    vault_rewrap_parser.add_argument(
        "--current-provider",
        choices=("auto", "external", "tpm2", "host-bound"),
        default="auto",
        help="Wrap provider used to unseal current vault state (default: auto)",
    )
    vault_rewrap_parser.add_argument(
        "--new-wrap-key-file",
        "--wrap-key-file",
        dest="new_wrap_key_file",
        type=str,
        default=None,
        help="Path to the target external wrap key file (must be outside sentinel-data)",
    )
    vault_rewrap_parser.add_argument(
        "--target-provider",
        choices=("auto", "external", "tpm2", "host-bound"),
        default="auto",
        help="Target wrap provider to re-seal vault state under (default: auto)",
    )
    vault_rewrap_parser.add_argument(
        "--pcr-indices",
        type=str,
        default="0,7",
        help="Comma-separated TPM 2.0 PCR indices when targeting tpm2 (default: 0,7)",
    )
    vault_rewrap_parser.add_argument(
        "--no-bind-machine-id",
        action="store_true",
        help="Disable host machine-id mixing for portable KMS/external wrap keys",
    )
    vault_rewrap_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate unseal and target custody provider without mutating sealed vault state",
    )
    vault_rewrap_parser.add_argument(
        "--execution-id",
        type=str,
        default=None,
        help="Operator execution identifier for audit-linked outcome and idempotent replay",
    )
    vault_rewrap_parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="Optional SQLAlchemy database URL for AuditLog outcome persistence",
    )
    vault_rewrap_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON rewrap outcome",
    )

    vault_verify_parser = vault_sub.add_parser(
        "verify-recovery",
        help="Non-destructively verify a backed-up KeyVault directory unseals and signs cleanly",
    )
    vault_verify_parser.add_argument(
        "--backup-dir",
        type=str,
        required=True,
        help="Path to the backed-up KeyVault directory to verify",
    )
    vault_verify_parser.add_argument(
        "--wrap-key-file",
        type=str,
        default=None,
        help="Path to external wrap key file used to unseal the backup",
    )
    vault_verify_parser.add_argument(
        "--provider",
        choices=("auto", "external", "tpm2", "host-bound"),
        default="auto",
        help="Wrap provider to verify recovery under (default: auto)",
    )
    vault_verify_parser.add_argument(
        "--pcr-indices",
        type=str,
        default="0,7",
        help="Comma-separated TPM 2.0 PCR indices when verifying tpm2 backups (default: 0,7)",
    )
    vault_verify_parser.add_argument(
        "--no-bind-machine-id",
        action="store_true",
        help="Verify portable KMS/external backup without host machine-id mixing",
    )
    vault_verify_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON recovery verification report",
    )

    # evidence
    ev_parser = subparsers.add_parser("evidence", help="Offline evidence bundle verification")
    ev_sub = ev_parser.add_subparsers(dest="evidence_action", help="Evidence action")
    ev_verify_parser = ev_sub.add_parser(
        "verify", help="Verify a packaged evidence bundle (.zip or directory) offline"
    )
    ev_verify_parser.add_argument(
        "bundle_path",
        type=str,
        help="Path to packaged evidence bundle (.zip archive or directory)",
    )
    ev_verify_parser.add_argument(
        "--pubkey",
        type=str,
        default=None,
        help="Path to pinned Ed25519 public key PEM file",
    )
    ev_verify_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit machine-readable JSON verification report",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    if argv is None:
        argv = sys.argv[1:]

    parser = build_parser()
    if not argv:
        parser.print_help()
        return 0

    args = parser.parse_args(argv)
    if args.subcommand == "version":
        return cmd_version(args)
    elif args.subcommand == "doctor":
        return cmd_doctor(args)
    elif args.subcommand == "benchmark":
        return cmd_benchmark(args)
    elif args.subcommand == "camera":
        if getattr(args, "camera_action", None) == "probe":
            return cmd_camera_test(args)
        else:
            print("Usage: sentinelctl camera probe --uri <stream_uri>")
            return 1
    elif args.subcommand == "cameras":
        if getattr(args, "cameras_action", None) == "verify-credentials":
            return cmd_cameras_verify_credentials(args)
        print(
            "Usage: sentinelctl cameras verify-credentials "
            "[--repair] [--dry-run] [--json] [--database-url URL]"
        )
        return 1
    elif args.subcommand == "db":
        db_action = getattr(args, "db_action", None)
        if db_action == "verify":
            return cmd_db_verify(args)
        if db_action == "repair":
            return cmd_db_repair(args)
        print("Usage: sentinelctl db {verify|repair} [--dry-run] [--json] [--database-url URL]")
        return 1
    elif args.subcommand == "evidence":
        ev_action = getattr(args, "evidence_action", None)
        if ev_action == "verify":
            return cmd_evidence_verify(args)
        print("Usage: sentinelctl evidence verify <bundle_path> [--pubkey <pem>] [--json]")
        return 1
    elif args.subcommand == "vault":
        vault_action = getattr(args, "vault_action", None)
        if vault_action == "status":
            return cmd_vault_status(args)
        if vault_action == "rewrap":
            return cmd_vault_rewrap(args)
        if vault_action == "verify-recovery":
            return cmd_vault_verify_recovery(args)
        print(
            "Usage: sentinelctl vault {status|rewrap|verify-recovery} "
            "[--key-dir DIR] [--dry-run] [--execution-id ID] [--json]"
        )
        return 1
    else:
        parser.print_help()
        return 0


if __name__ == "__main__":
    sys.exit(main())
