"""Clients for the non-persistent ``redis-transient`` instance.

Live video frames (``sentinel:live:*``, ``sentinel:frame:*``) and other
high-churn, disposable data live here so the persistent main Redis never holds
JPEGs. Nothing depends on this instance at startup: callers must treat every
operation as best effort and degrade (live view shows "unavailable",
detection continues).

The password, when configured, is injected into ``redis.transient_url`` by
:class:`sentinel.config.RedisConfig` from ``redis.transient_password_file``.
Never log the URL.
"""

from __future__ import annotations

import redis
import redis.asyncio as redis_async

from sentinel.config import SentinelConfig, load_config

# Short timeouts: a missing transient instance must never stall a request,
# the capture readers, or the inference loop.
CONNECT_TIMEOUT_S = 1.0
SOCKET_TIMEOUT_S = 2.0


def live_video_channel(camera_id: int, level: int = 0) -> str:
    """Pub/sub channel carrying binary frames for one quality level."""
    base = f"sentinel:live:{int(camera_id)}:v"
    return base if level == 0 else f"{base}:{int(level)}"


def live_meta_channel(camera_id: int) -> str:
    """Pub/sub channel carrying JSON perception, face, event and status packets."""
    return f"sentinel:live:{int(camera_id)}:m"


def live_demand_key(camera_id: int, level: int = 0) -> str:
    """Key that tells the capture reader someone is watching at ``level``."""
    base = f"sentinel:live:{int(camera_id)}:demand"
    return base if level == 0 else f"{base}:{int(level)}"


def whep_demand_key(camera_id: int) -> str:
    """Key that tells the live NVENC encoder a WHEP viewer is active."""
    return f"sentinel:whep:{int(camera_id)}:demand"


def legacy_frame_key(camera_id: int) -> str:
    """Latest still frame used by snapshots, setup previews and the zone editor."""
    return f"sentinel:frame:{int(camera_id)}"


def legacy_frame_demand_key(camera_id: int) -> str:
    """Set by setup MJPEG streams so the reader refreshes the still at 5 fps."""
    return f"sentinel:frame:{int(camera_id)}:demand"


LIVE_STATS_KEY = "sentinel:live:stats"


def get_transient_redis(
    config: SentinelConfig | None = None,
    *,
    socket_timeout: float = SOCKET_TIMEOUT_S,
) -> redis.Redis:
    """Return a synchronous client (bytes responses, short timeouts).

    Creating the client does not connect; the first command may raise
    :class:`redis.RedisError`, which callers must handle.
    """
    config = config or load_config()
    return redis.Redis.from_url(
        config.redis.transient_url,
        decode_responses=False,
        socket_connect_timeout=CONNECT_TIMEOUT_S,
        socket_timeout=socket_timeout,
        health_check_interval=30,
    )


def get_transient_redis_async(
    config: SentinelConfig | None = None,
    *,
    socket_timeout: float | None = SOCKET_TIMEOUT_S,
) -> redis_async.Redis:
    """Return an asyncio client (bytes responses, short timeouts).

    Pass ``socket_timeout=None`` for long-lived pub/sub listeners that block
    on reads; connection establishment still times out quickly.
    """
    config = config or load_config()
    return redis_async.Redis.from_url(
        config.redis.transient_url,
        decode_responses=False,
        socket_connect_timeout=CONNECT_TIMEOUT_S,
        socket_timeout=socket_timeout,
        health_check_interval=30,
    )
