"""Distributed API rate limiting with a bounded outage fallback."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import os
import time
from collections import defaultdict

import redis.asyncio as redis_async
from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

from sentinel.config import load_config

logger = logging.getLogger("sentinel.middleware.rate_limit")

_AUTH_LIMIT: tuple[int, int] = (5, 60)
_RATE_LIMITS: dict[str, tuple[int, int]] = {
    "/api/auth": _AUTH_LIMIT,
    "/api/sso": _AUTH_LIMIT,
    "/api/contact": _AUTH_LIMIT,
    "/api/demo-requests": _AUTH_LIMIT,
    "/api/search": (30, 60),
    "/api/nl-search": (20, 60),
}
_DEFAULT_LIMIT = (300, 60)
_ENDPOINT_THROTTLED_PATHS = frozenset(
    {
        "/api/sso/callback",
        "/api/contact",
        "/api/demo-requests",
        "/api/settings/password/change",
    }
)
_local_attempts: dict[str, list[float]] = defaultdict(list)
_MAX_LOCAL_KEYS = 10_000


def _get_limit_for_path(path: str) -> tuple[str, int, int]:
    for prefix, (maximum, window) in _RATE_LIMITS.items():
        if path.startswith(prefix):
            return prefix, maximum, window
    return "general", *_DEFAULT_LIMIT


def _trusted_proxy_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    raw = os.environ.get("SENTINEL_TRUSTED_PROXY_IPS", "127.0.0.1")
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        try:
            nets.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            continue
    return nets


def _is_trusted_proxy(ip_str: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return False
    return any(addr in net for net in _trusted_proxy_networks())


def _client_ip(request: Request) -> str:
    peer = (request.client.host if request.client else "").strip()
    if not peer:
        return "unknown"
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded and _is_trusted_proxy(peer):
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        for hop in reversed(hops):
            if not _is_trusted_proxy(hop):
                return hop[:64]
        if hops:
            return hops[0][:64]
    return peer[:64]


def _local_enforce(key: str, maximum: int, window: int) -> tuple[int, int, int]:
    now = time.monotonic()
    cutoff = now - window
    attempts = [value for value in _local_attempts[key] if value > cutoff]
    if len(_local_attempts) >= _MAX_LOCAL_KEYS and key not in _local_attempts:
        oldest = min(
            _local_attempts,
            key=lambda candidate: (
                _local_attempts[candidate][-1]
                if _local_attempts[candidate]
                else 0
            ),
        )
        _local_attempts.pop(oldest, None)
    attempts.append(now)
    _local_attempts[key] = attempts
    count = len(attempts)
    remaining = max(0, maximum - count)
    retry_after = max(1, int(window - (now - attempts[0])))
    return count, remaining, retry_after


def _rate_key(
    request: Request, group: str, window: int, identity: str | None
) -> tuple[str, str]:
    identity_hash = hashlib.sha256(
        (identity or "").strip().lower().encode("utf-8")
    ).hexdigest()[:16]
    subject = (
        f"{_client_ip(request)}:{identity_hash}"
        if identity
        else _client_ip(request)
    )
    bucket = int(time.time()) // window
    return (
        f"sentinel:rate_limit:{group}:{subject}:{bucket}",
        f"{group}:{subject}",
    )


_last_redis_failure: float = 0.0
_REDIS_COOLDOWN_SEC: float = 2.0
_shared_redis_clients: dict[tuple[str, int], redis_async.Redis] = {}


def _get_rate_limit_redis(url: str) -> redis_async.Redis:
    loop_id = id(asyncio.get_running_loop())
    key = (url, loop_id)
    client = _shared_redis_clients.get(key)
    if client is None:
        if len(_shared_redis_clients) > 16:
            _shared_redis_clients.clear()
        client = redis_async.from_url(
            url,
            socket_connect_timeout=0.2,
            socket_timeout=0.2,
        )
        _shared_redis_clients[key] = client
    return client


async def enforce_rate_limit(
    request: Request,
    *,
    identity: str | None = None,
    group_override: str | None = None,
    limit_override: tuple[int, int] | None = None,
) -> tuple[int, int, int]:
    """Count a request and return (limit, remaining, retry_after)."""
    global _last_redis_failure
    if limit_override is not None:
        maximum, window = limit_override
        group = group_override or request.url.path
    else:
        group, maximum, window = _get_limit_for_path(request.url.path)
        if group_override is not None:
            group = group_override
    key, local_key = _rate_key(request, group, window, identity)

    now = time.monotonic()
    if now - _last_redis_failure < _REDIS_COOLDOWN_SEC:
        current, remaining, retry_after = _local_enforce(local_key, maximum, window)
    else:
        url = load_config().redis.url
        client = _get_rate_limit_redis(url)
        try:
            current = await client.incr(key)
            if current == 1:
                await client.expire(key, window + 1)
            remaining = max(0, maximum - current)
            retry_after = max(1, window - (int(time.time()) % window))
        except Exception:
            _last_redis_failure = time.monotonic()
            _shared_redis_clients.pop((url, id(asyncio.get_running_loop())), None)
            try:
                await client.aclose()
            except Exception:
                pass
            # Authentication must remain protected during a Redis outage. Other
            # paths also receive the bounded local fallback, preserving appliance
            # availability without becoming unlimited.
            current, remaining, retry_after = _local_enforce(local_key, maximum, window)
            logger.warning("Redis rate limiter unavailable; using local fallback")

    if current > maximum:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please retry shortly.",
            headers={"Retry-After": str(retry_after)},
        )
    return maximum, remaining, retry_after


async def auth_limiter(
    request: Request,
    *,
    identity: str | None = None,
    limit_override: tuple[int, int] | None = None,
) -> tuple[int, int, int]:
    """Strict 5-per-minute throttle for authentication, password, SSO, and lead-capture routes."""
    return await enforce_rate_limit(
        request,
        identity=identity,
        group_override=f"auth:{request.url.path}",
        limit_override=limit_override or _AUTH_LIMIT,
    )


async def clear_rate_limit(request: Request, *, identity: str) -> None:
    """Clear an authentication bucket after a successful login."""
    group, _maximum, window = _get_limit_for_path(request.url.path)
    key, local_key = _rate_key(request, group, window, identity)
    _local_attempts.pop(local_key, None)
    _, auth_local_key = _rate_key(request, f"auth:{request.url.path}", window, identity)
    _local_attempts.pop(auth_local_key, None)
    url = load_config().redis.url
    client = _get_rate_limit_redis(url)
    try:
        await client.delete(key)
    except Exception:
        _shared_redis_clients.pop((url, id(asyncio.get_running_loop())), None)


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Apply limits to all API traffic except low-cost liveness probes."""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if (
            path.startswith("/api/")
            and path not in {"/api/health", "/api/live", "/api/ready"}
            and not path.startswith("/api/auth/")
            and path not in _ENDPOINT_THROTTLED_PATHS
            and os.environ.get("SENTINEL_ENV") != "test"
        ):
            try:
                maximum, remaining, _retry_after = await enforce_rate_limit(
                    request
                )
            except HTTPException as exc:
                return JSONResponse(
                    status_code=exc.status_code,
                    content={"detail": exc.detail},
                    headers=exc.headers,
                )
            response = await call_next(request)
            response.headers["X-RateLimit-Limit"] = str(maximum)
            response.headers["X-RateLimit-Remaining"] = str(remaining)
            return response
        return await call_next(request)
