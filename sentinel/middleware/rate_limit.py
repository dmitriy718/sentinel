"""Redis-backed API rate limiting.

Provides a FastAPI dependency that enforces per-IP request rate limits.
Limits are configurable per endpoint group:
  - auth:    5 requests/minute  (login, register — already strict)
  - search: 30 requests/minute  (search, nl-search — heavier queries)
  - general: 60 requests/minute (all other API endpoints)

Uses Redis INCR + EXPIRE for atomic, distributed counting.
Falls back to allowing requests if Redis is unavailable (fail-open)
so that a Redis outage never takes down the API.
"""

from __future__ import annotations

import logging
from typing import Callable

from fastapi import HTTPException, Request, status

logger = logging.getLogger("sentinel.middleware.rate_limit")

# Endpoint group definitions: prefix -> (max_requests, window_seconds)
_RATE_LIMITS: dict[str, tuple[int, int]] = {
    "/api/auth": (5, 60),
    "/api/search": (30, 60),
    "/api/nl-search": (30, 60),
}
_DEFAULT_LIMIT = (60, 60)  # 60 requests per 60 seconds


def _get_limit_for_path(path: str) -> tuple[str, int, int]:
    """Return (group_key, max_requests, window_seconds) for the given path."""
    for prefix, (max_req, window) in _RATE_LIMITS.items():
        if path.startswith(prefix):
            return prefix, max_req, window
    return "general", _DEFAULT_LIMIT[0], _DEFAULT_LIMIT[1]


def _get_redis():
    """Get a Redis client from the application config. Returns None on failure."""
    try:
        import redis as redis_lib
        from sentinel.config import load_config

        config = load_config()
        return redis_lib.Redis.from_url(config.redis.url, socket_connect_timeout=1)
    except Exception:
        return None


def rate_limit_dependency() -> Callable:
    """Create a FastAPI dependency that enforces rate limiting.

    Usage:
        router = APIRouter(dependencies=[Depends(rate_limit_dependency())])
    Or per-endpoint:
        @router.get("/foo", dependencies=[Depends(rate_limit_dependency())])
    """

    async def _check_rate_limit(request: Request) -> None:
        client_ip = request.client.host if request.client else "unknown"
        path = request.url.path
        group_key, max_requests, window_seconds = _get_limit_for_path(path)

        redis_key = f"sentinel:rate_limit:{group_key}:{client_ip}"

        r = _get_redis()
        if r is None:
            # Redis unavailable — fail open so API stays up
            return

        try:
            current = r.incr(redis_key)
            if current == 1:
                r.expire(redis_key, window_seconds)

            if current > max_requests:
                ttl = r.ttl(redis_key)
                retry_after = max(ttl, 1) if ttl and ttl > 0 else window_seconds
                logger.warning(
                    f"Rate limit exceeded: {client_ip} on {group_key} "
                    f"({current}/{max_requests} in {window_seconds}s)"
                )
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"Rate limit exceeded. Max {max_requests} requests per {window_seconds}s.",
                    headers={"Retry-After": str(retry_after)},
                )
        except HTTPException:
            raise
        except Exception as exc:
            # Redis error — fail open
            logger.warning(f"Rate limit check failed (allowing request): {exc}")
        finally:
            try:
                r.close()
            except Exception:
                pass

    return _check_rate_limit
