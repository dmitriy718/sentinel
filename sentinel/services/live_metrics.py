"""Prometheus gauges for the AI Vision live plane and cross-process telemetry.

Relay counters (bytes, drops, viewers) are updated in-process by
:mod:`sentinel.services.live_relay`. This module samples the parts that live
elsewhere on each scrape: ``redis-transient`` memory and client counts,
per-camera capture-reader statistics, main Redis inference GPU / pattern / face
summary telemetry (strictly PII-free), and bounded database outbox / migration
postcondition counts.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
from typing import Any

import redis as redis_lib
import redis.asyncio as redis_async

from sentinel.config import SentinelConfig, load_config
from sentinel.gpu_runtime.nvml_governor import NVML_PID_REDIS_KEY
from sentinel.gpu_runtime.vram_ledger import LEDGER_REDIS_KEY
from sentinel.inference.gpu import STATUS_KEY as INFERENCE_STATUS_KEY
from sentinel.metrics.exporter import PrometheusMetricsRegistry, global_metrics_registry
from sentinel.utils.transient_redis import LIVE_STATS_KEY, get_transient_redis_async

logger = logging.getLogger(__name__)

PATTERNS_METRICS_KEY = "sentinel:patterns:metrics"
PATTERNS_STATUS_KEY = "sentinel:patterns:status"
FACES_STATUS_KEY = "sentinel:faces:status"
FACES_LIVE_STATUS_KEY = "sentinel:faces:live:status"
FACES_METRICS_KEY = "sentinel:faces:metrics"

_BYTES_PER_MIB = 1024.0 * 1024.0

_READER_GAUGES = {
    "reader_fps": "sentinel_live_reader_fps",
    "encode_ms": "sentinel_live_encode_ms",
    "last_frame_age_s": "sentinel_live_reader_frame_age_seconds",
}
_READER_TOTALS = {
    "reader_drops": "sentinel_live_reader_drops_total",
    "encoded_frames": "sentinel_live_encoded_frames_total",
    "publish_failures": "sentinel_live_publish_failures_total",
}

# Strictly allowlisted numeric pattern counters (no PII, bounded cardinality).
_PATTERN_SCALAR_METRICS: dict[str, str] = {
    "pose_ms_p50": "sentinel_patterns_pose_ms_p50",
    "pose_ms_p95": "sentinel_patterns_pose_ms_p95",
    "crops_posed_per_s": "sentinel_patterns_crops_posed_per_second",
    "crops_posed_total": "sentinel_patterns_crops_posed_total",
    "cameras_in_burst": "sentinel_patterns_cameras_in_burst",
    "inactive_low_fps_count": "sentinel_patterns_inactive_low_fps_count",
    "events_per_min": "sentinel_patterns_events_per_min",
    "events_total": "sentinel_patterns_events_total",
    "suppressed_cooldown": "sentinel_patterns_suppressed_cooldown_total",
    "suppressed_shadow_cap": "sentinel_patterns_suppressed_shadow_cap_total",
    "loop_p95_ms": "sentinel_patterns_loop_p95_ms",
    "publish_errors": "sentinel_patterns_publish_errors_total",
    "spool_lines": "sentinel_patterns_spool_lines",
    "spool_overflow": "sentinel_patterns_spool_overflow_total",
    "spool_dropped_stale": "sentinel_patterns_spool_dropped_stale_total",
    "burst_preemptions": "sentinel_patterns_burst_preemptions_total",
}
_PATTERN_DROP_REASON_METRICS: dict[str, str] = {
    "crops_dropped_budget": "budget",
    "crops_dropped_queue": "queue",
    "crops_dropped_thermal": "thermal",
    "crops_dropped_error": "error",
    "crops_dropped_stale": "stale",
}

# Strictly allowlisted numeric face service summary metrics (zero PII).
_FACE_METRICS_MAP: dict[str, str] = {
    "crops_consumed": "sentinel_faces_service_crops_consumed_total",
    "recognized": "sentinel_faces_recognized_total",
    "unmatched": "sentinel_faces_unmatched_total",
    "suppressed": "sentinel_faces_suppressed_total",
    "errors": "sentinel_faces_errors_total",
}


def _parse_float(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        fval = float(value)
        return fval if math.isfinite(fval) else None
    if isinstance(value, (bytes, bytearray)):
        try:
            value = value.decode("utf-8", errors="ignore")
        except Exception:
            return None
    if isinstance(value, str):
        try:
            fval = float(value.strip())
            return fval if math.isfinite(fval) else None
        except ValueError:
            return None
    return None


def _decode_json(raw: Any) -> dict[str, Any] | None:
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = raw.decode("utf-8")
        except UnicodeDecodeError:
            return None
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else None
        except (TypeError, ValueError):
            return None
    return None


def _decode_mapping(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    decoded: dict[str, Any] = {}
    for k, v in raw.items():
        key = k.decode("utf-8", errors="ignore") if isinstance(k, (bytes, bytearray)) else str(k)
        val = v.decode("utf-8", errors="ignore") if isinstance(v, (bytes, bytearray)) else v
        decoded[key] = val
    return decoded


def _first_float(sources: tuple[dict[str, Any], ...], keys: tuple[str, ...]) -> float | None:
    for src in sources:
        for key in keys:
            if key in src:
                val = _parse_float(src.get(key))
                if val is not None:
                    return val
    return None


def get_main_redis_async(
    config: SentinelConfig | None = None,
    *,
    socket_timeout: float = 0.5,
) -> redis_async.Redis:
    """Return a short-timeout asyncio client for the main Sentinel Redis instance."""
    cfg = config or load_config()
    return redis_async.Redis.from_url(
        cfg.redis.url,
        decode_responses=False,
        socket_connect_timeout=min(0.5, float(socket_timeout)),
        socket_timeout=float(socket_timeout),
        health_check_interval=30,
    )


def apply_reader_stats(stats: dict) -> None:
    """Copy one inference stats snapshot into gauges (labelled by camera)."""
    for camera_id, values in (stats.get("cameras") or {}).items():
        if not isinstance(values, dict):
            continue
        labels = {"camera": str(camera_id)}
        for key, metric in {**_READER_GAUGES, **_READER_TOTALS}.items():
            value = values.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                global_metrics_registry.set_gauge(metric, float(value), labels=labels)
        global_metrics_registry.set_gauge(
            "sentinel_live_reader_connected", 1.0 if values.get("connected") else 0.0, labels=labels
        )
    for key, metric in (
        ("encode_budget_fps", "sentinel_live_encode_budget_fps"),
        ("encode_active_variants", "sentinel_live_encode_active_variants"),
    ):
        value = stats.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            global_metrics_registry.set_gauge(metric, float(value))


def apply_inference_status(
    status: dict[str, Any] | None,
    *,
    nvml_pid: dict[str, Any] | None = None,
    registry: PrometheusMetricsRegistry | None = None,
) -> None:
    """Ingest GPU stats from Redis ``sentinel:inference:status`` as NVML fallback."""
    reg = registry or global_metrics_registry
    if not isinstance(status, dict) and not isinstance(nvml_pid, dict):
        reg.clear_gpu_fallback()
        return

    if isinstance(status, dict):
        reg.set_gauge(
            "sentinel_inference_running",
            1.0 if str(status.get("state") or "").lower() == "running" else 0.0,
        )

    gpu_dict = (
        status.get("gpu")
        if isinstance(status, dict) and isinstance(status.get("gpu"), dict)
        else {}
    )
    top_dict = status if isinstance(status, dict) else {}
    pid_dict = nvml_pid if isinstance(nvml_pid, dict) else {}
    sources = (gpu_dict, top_dict, pid_dict)

    total_mb = _first_float(sources, ("total_memory_mb", "vram_total_mb", "memory_total_mb"))
    used_mb = _first_float(sources, ("used_memory_mb", "vram_used_mb", "memory_used_mb"))
    total_bytes = _first_float(sources, ("memory_total_bytes", "vram_total_bytes"))
    used_bytes = _first_float(sources, ("memory_used_bytes", "vram_used_bytes"))

    if total_bytes is None and total_mb is not None and total_mb >= 0.0:
        total_bytes = total_mb * _BYTES_PER_MIB
    if used_bytes is None and used_mb is not None and used_mb >= 0.0:
        used_bytes = used_mb * _BYTES_PER_MIB

    util_pct = _first_float(
        sources,
        (
            "utilization_percent",
            "gpu_utilization_percent",
            "utilization_pct",
            "gpu_util_pct",
            "gpu_utilization",
        ),
    )
    if util_pct is None and used_bytes is not None and total_bytes and total_bytes > 0.0:
        util_pct = round((used_bytes / total_bytes) * 100.0, 2)

    temp_c = _first_float(
        sources,
        ("temp_c", "temperature_c", "temperature_celsius", "gpu_temp_c"),
    )

    if any(v is not None for v in (util_pct, used_bytes, total_bytes, temp_c)):
        reg.apply_gpu_fallback(
            utilization_percent=util_pct,
            memory_used_bytes=used_bytes,
            memory_total_bytes=total_bytes,
            temperature_celsius=temp_c,
        )
    else:
        reg.clear_gpu_fallback()


def apply_pattern_metrics(
    raw_metrics: dict[str, Any] | None,
    *,
    registry: PrometheusMetricsRegistry | None = None,
) -> None:
    """Surface strictly allowlisted numeric counters from ``sentinel:patterns:metrics``."""
    if not isinstance(raw_metrics, dict):
        return
    reg = registry or global_metrics_registry
    metrics = _decode_mapping(raw_metrics)

    for key, metric_name in _PATTERN_SCALAR_METRICS.items():
        val = _parse_float(metrics.get(key))
        if val is not None:
            reg.set_gauge(metric_name, val)

    stream_len = _parse_float(metrics.get("stream_len"))
    if stream_len is not None and stream_len >= 0.0:
        reg.set_gauge("sentinel_patterns_stream_len", stream_len)

    for key, reason in _PATTERN_DROP_REASON_METRICS.items():
        val = _parse_float(metrics.get(key))
        if val is not None:
            reg.set_gauge(
                "sentinel_patterns_crops_dropped_total",
                val,
                labels={"reason": reason},
            )


def apply_face_status_metrics(
    status: dict[str, Any] | None,
    metrics_map: dict[str, Any] | None = None,
    *,
    registry: PrometheusMetricsRegistry | None = None,
) -> None:
    """Surface strictly PII-free numeric summary counters from face stage status/metrics."""
    reg = registry or global_metrics_registry

    if isinstance(status, dict):
        if "available" in status:
            reg.set_gauge(
                "sentinel_faces_stage_available",
                1.0 if bool(status.get("available")) else 0.0,
            )
        if "pad_degraded" in status:
            reg.set_gauge(
                "sentinel_faces_pad_degraded",
                1.0 if bool(status.get("pad_degraded")) else 0.0,
            )
        open_cams = status.get("open_cameras")
        if isinstance(open_cams, list):
            reg.set_gauge("sentinel_faces_open_cameras", float(len(open_cams)))
        else:
            open_cams_num = _parse_float(open_cams)
            if open_cams_num is not None:
                reg.set_gauge("sentinel_faces_open_cameras", open_cams_num)

        for key, metric_name in (
            ("crops_sent", "sentinel_faces_crops_sent_total"),
            ("crops_dropped", "sentinel_faces_crops_dropped_total"),
            ("recognized", "sentinel_faces_recognized_total"),
            ("crops_recognized", "sentinel_faces_recognized_total"),
            ("active_clusters", "sentinel_faces_active_clusters"),
            ("provisional_pending", "sentinel_faces_provisional_pending"),
        ):
            val = _parse_float(status.get(key))
            if val is not None:
                reg.set_gauge(metric_name, val)

    if isinstance(metrics_map, dict):
        decoded = _decode_mapping(metrics_map)
        for key, metric_name in _FACE_METRICS_MAP.items():
            val = _parse_float(decoded.get(key))
            if val is not None:
                reg.set_gauge(metric_name, val)


async def _read_hash_or_json(client: Any, key: str) -> dict[str, Any] | None:
    if hasattr(client, "hgetall"):
        try:
            raw_hash = await client.hgetall(key)
            if raw_hash:
                return _decode_mapping(raw_hash)
        except (redis_lib.ResponseError, TypeError, AttributeError):
            pass
    if hasattr(client, "get"):
        try:
            raw = await client.get(key)
            return _decode_json(raw)
        except (redis_lib.ResponseError, TypeError, AttributeError):
            return None
    return None


async def _sample_transient() -> None:
    client = get_transient_redis_async(socket_timeout=0.5)
    try:
        memory = await client.info("memory")
        clients = await client.info("clients")
        channels = await client.pubsub_channels("sentinel:live:*")
        raw = await client.get(LIVE_STATS_KEY)
    finally:
        try:
            await client.aclose()
        except Exception:
            pass
    global_metrics_registry.set_gauge("sentinel_transient_redis_up", 1.0)
    global_metrics_registry.set_gauge(
        "sentinel_transient_redis_memory_bytes", float(memory.get("used_memory", 0))
    )
    global_metrics_registry.set_gauge(
        "sentinel_transient_redis_pubsub_clients", float(clients.get("pubsub_clients", 0))
    )
    global_metrics_registry.set_gauge(
        "sentinel_transient_redis_connected_clients", float(clients.get("connected_clients", 0))
    )
    global_metrics_registry.set_gauge(
        "sentinel_transient_redis_live_channels", float(len(channels))
    )
    if raw:
        try:
            apply_reader_stats(json.loads(raw))
        except (TypeError, ValueError):
            logger.debug("Ignoring malformed live reader stats")


async def _sample_main_redis() -> None:
    client = get_main_redis_async(socket_timeout=0.5)
    try:
        inf_raw = await client.get(INFERENCE_STATUS_KEY)
        nvml_pid_raw = await client.get(NVML_PID_REDIS_KEY)
        ledger_raw = await client.get(LEDGER_REDIS_KEY)
        patterns_map = await _read_hash_or_json(client, PATTERNS_METRICS_KEY)
        patterns_status_raw = await client.get(PATTERNS_STATUS_KEY)
        faces_raw = await client.get(FACES_STATUS_KEY)
        if not faces_raw:
            faces_raw = await client.get(FACES_LIVE_STATUS_KEY)
        faces_metrics_map = await _read_hash_or_json(client, FACES_METRICS_KEY)
    finally:
        try:
            await client.aclose()
        except Exception:
            pass

    inf_status = _decode_json(inf_raw)
    nvml_pid = _decode_json(nvml_pid_raw)
    apply_inference_status(inf_status, nvml_pid=nvml_pid)

    ledger_snap = _decode_json(ledger_raw)
    global_metrics_registry.apply_remote_vram_ledger_snapshot(ledger_snap)

    if patterns_map:
        apply_pattern_metrics(patterns_map)

    patterns_status = _decode_json(patterns_status_raw)
    if isinstance(patterns_status, dict):
        drift_summary = patterns_status.get("drift_summary")
        if isinstance(drift_summary, dict):
            global_metrics_registry.apply_risk_drift_summary(drift_summary)

    faces_status = _decode_json(faces_raw)
    if faces_status or faces_metrics_map:
        apply_face_status_metrics(faces_status, faces_metrics_map)


# Keep backwards-compatible alias for any internal callers/tests referencing _sample.
_sample = _sample_transient


async def sample_live_metrics(timeout: float = 0.75) -> None:
    """Best effort: sample transient Redis and main Redis telemetry without raising."""
    try:
        await asyncio.wait_for(_sample_transient(), timeout)
    except (asyncio.TimeoutError, redis_lib.RedisError, OSError):
        global_metrics_registry.set_gauge("sentinel_transient_redis_up", 0.0)

    try:
        await asyncio.wait_for(_sample_main_redis(), timeout)
    except (asyncio.TimeoutError, redis_lib.RedisError, OSError):
        logger.debug("Main Redis telemetry unavailable during metrics scrape")


async def sample_database_observability_metrics(
    session_or_engine: Any,
    *,
    registry: PrometheusMetricsRegistry | None = None,
    timeout: float = 1.5,
) -> None:
    """Best-effort bounded sampling of cleanup outbox and migration postconditions."""
    if session_or_engine is None:
        return
    reg = registry or global_metrics_registry

    async def _collect() -> None:
        from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession  # noqa: PLC0415

        from sentinel.migrations.postconditions import (  # noqa: PLC0415
            verify_migration_postconditions,
        )
        from sentinel.models.base import get_session  # noqa: PLC0415
        from sentinel.storage.cleanup_outbox import outbox_health_counts  # noqa: PLC0415

        if isinstance(session_or_engine, AsyncSession):
            try:
                counts = await outbox_health_counts(session_or_engine)
                reg.apply_outbox_health_counts(counts)
            except Exception as exc:
                logger.debug("Failed to sample cleanup outbox health counts: %s", exc)
            try:
                report = await verify_migration_postconditions(session_or_engine)
                reg.apply_migration_postconditions(report)
            except Exception as exc:
                logger.debug("Failed to sample migration postconditions: %s", exc)
            return

        if isinstance(session_or_engine, AsyncEngine) or (
            hasattr(session_or_engine, "connect") and callable(session_or_engine.connect)
        ):
            try:
                async for session in get_session(session_or_engine):
                    counts = await outbox_health_counts(session)
                    reg.apply_outbox_health_counts(counts)
                    break
            except Exception as exc:
                logger.debug("Failed to sample cleanup outbox health counts: %s", exc)
            try:
                report = await verify_migration_postconditions(session_or_engine)
                reg.apply_migration_postconditions(report)
            except Exception as exc:
                logger.debug("Failed to sample migration postconditions: %s", exc)

    try:
        await asyncio.wait_for(_collect(), timeout=timeout)
    except (asyncio.TimeoutError, Exception) as exc:
        logger.debug("Database observability metric sampling skipped: %s", exc)
