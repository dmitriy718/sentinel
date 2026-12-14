"""Prometheus gauges for the AI Vision live plane.

Relay counters (bytes, drops, viewers) are updated in-process by
:mod:`sentinel.services.live_relay`. This module samples the parts that live
elsewhere on each scrape: ``redis-transient`` memory and client counts, and
the per-camera capture-reader statistics the inference service publishes.
"""

from __future__ import annotations

import asyncio
import json
import logging

import redis as redis_lib

from sentinel.metrics.exporter import global_metrics_registry
from sentinel.utils.transient_redis import LIVE_STATS_KEY, get_transient_redis_async

logger = logging.getLogger(__name__)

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


async def _sample() -> None:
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


async def sample_live_metrics(timeout: float = 0.75) -> None:
    """Best effort: a missing transient instance is reported as down, never raised."""
    try:
        await asyncio.wait_for(_sample(), timeout)
    except (asyncio.TimeoutError, redis_lib.RedisError, OSError):
        global_metrics_registry.set_gauge("sentinel_transient_redis_up", 0.0)
