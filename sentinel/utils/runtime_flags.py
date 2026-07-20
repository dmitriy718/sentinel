"""Tenant-scoped runtime flags backed by Redis."""

from __future__ import annotations

import redis.asyncio as async_redis

from sentinel.config import SentinelConfig


def _key(tenant_id: int, name: str) -> str:
    if name not in {"save_clips", "detect_all"}:
        raise ValueError("Unknown runtime flag")
    return f"sentinel:tenant:{tenant_id}:config:{name}"


async def get_runtime_flags(
    config: SentinelConfig,
    tenant_id: int,
) -> dict[str, bool]:
    client = async_redis.Redis.from_url(
        config.redis.url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        save_clips, detect_all = await client.mget(
            _key(tenant_id, "save_clips"),
            _key(tenant_id, "detect_all"),
        )
        return {
            "save_clips": save_clips != b"0" if save_clips is not None else True,
            "detect_all": detect_all != b"0" if detect_all is not None else True,
        }
    finally:
        await client.aclose()


async def set_runtime_flag(
    config: SentinelConfig,
    tenant_id: int,
    name: str,
    enabled: bool,
) -> None:
    client = async_redis.Redis.from_url(
        config.redis.url,
        socket_connect_timeout=2,
        socket_timeout=2,
    )
    try:
        await client.set(_key(tenant_id, name), "1" if enabled else "0")
    finally:
        await client.aclose()
