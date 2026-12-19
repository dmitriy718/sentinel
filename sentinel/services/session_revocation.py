"""Process-wide notifications when a user's live sessions must be re-checked.

Logout, password change, deactivation and role changes all go through the
ORM. A session listener collects affected user ids during flush and, after
the transaction commits, notifies in-process subscribers (the live relay)
immediately. The relay also forwards the ids over the main Redis channel so
other API processes re-check their sockets too. The 60 s periodic re-check
remains the backstop for bulk updates that bypass ORM events.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

REVOCATION_CHANNEL = "sentinel:auth:revocations"
_WATCHED_USER_FIELDS = ("token_version", "is_active", "role", "password_change_required", "tenant_id")
_PENDING_KEY = "sentinel_revoked_user_ids"

_lock = threading.Lock()
_installed = False
_publish_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="revocation-pub")
_sync_redis_client = None
_sync_redis_url = None


def _normalize_user_ids(user_ids: Iterable[int]) -> set[int]:
    return {
        int(user_id)
        for user_id in user_ids
        if user_id is not None and not isinstance(user_id, bool)
    }


def _default_async_redis():
    import redis.asyncio as redis_async

    from sentinel.config import load_config

    return redis_async.Redis.from_url(
        load_config().redis.url,
        socket_connect_timeout=1,
        socket_timeout=1,
    )


async def _close_async_client(client: Any) -> None:
    if client is None:
        return
    try:
        aclose = getattr(client, "aclose", None)
        if callable(aclose):
            await aclose()
            return
        close = getattr(client, "close", None)
        if callable(close):
            res = close()
            if asyncio.iscoroutine(res):
                await res
    except Exception:
        pass


class SessionRevocationHub:
    """In-process and cross-worker Redis pub/sub hub for session revocation wakeups.

    Each API process uses the default process-wide hub; independent hub instances
    can also be constructed to isolate or test multi-worker Redis pub/sub delivery.
    """

    def __init__(
        self,
        *,
        redis_client_factory: Callable[[], Any] | None = None,
        async_redis_client_factory: Callable[[], Any] | None = None,
        channel: str = REVOCATION_CHANNEL,
    ) -> None:
        self._redis_client_factory = redis_client_factory
        self._async_redis_client_factory = async_redis_client_factory
        self.channel = channel
        self._subscribers: list[Callable[[set[int]], None]] = []
        self._lock = threading.Lock()
        self._listener_task: asyncio.Task[None] | None = None

    @property
    def subscriber_count(self) -> int:
        with self._lock:
            return len(self._subscribers)

    def subscribe(self, callback: Callable[[set[int]], None]) -> Callable[[], None]:
        """Register ``callback(user_ids)``; returns an unsubscribe function."""
        with self._lock:
            self._subscribers.append(callback)

        def unsubscribe() -> None:
            with self._lock:
                if callback in self._subscribers:
                    self._subscribers.remove(callback)

        return unsubscribe

    def _notify_local(self, ids: set[int]) -> None:
        if not ids:
            return
        with self._lock:
            callbacks = list(self._subscribers)
        for callback in callbacks:
            try:
                callback(set(ids))
            except Exception:
                logger.debug("Revocation subscriber failed", exc_info=True)

    def _publish_to_redis(self, ids: set[int]) -> bool:
        if not ids:
            return False
        if self._redis_client_factory is None:
            _publish_remote(ids)
            return True
        client = None
        try:
            client = self._redis_client_factory()
            client.publish(self.channel, json.dumps(sorted(ids)))
            return True
        except Exception:
            logger.debug("Revocation broadcast failed; periodic re-checks still apply", exc_info=True)
            return False
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def notify(self, user_ids: Iterable[int], *, remote: bool = True) -> set[int]:
        """Wake local subscribers and broadcast to other workers (best effort)."""
        ids = _normalize_user_ids(user_ids)
        if not ids:
            return set()
        self._notify_local(ids)
        if remote:
            _publish_pool.submit(self._publish_to_redis, ids)
        return ids

    def notify_users(self, user_ids: Iterable[int], *, remote: bool = True) -> set[int]:
        """Public helper to wake local subscribers and notify remote workers."""
        return self.notify(user_ids, remote=remote)

    def publish_revocations(
        self, user_ids: Iterable[int], *, notify_local: bool = True
    ) -> set[int]:
        """Wake local subscribers (optional) and synchronously publish to Redis."""
        ids = _normalize_user_ids(user_ids)
        if not ids:
            return set()
        if notify_local:
            self._notify_local(ids)
        self._publish_to_redis(ids)
        return ids

    async def publish_revocations_async(
        self, user_ids: Iterable[int], *, notify_local: bool = True
    ) -> set[int]:
        """Async helper to wake local subscribers and publish to Redis."""
        ids = _normalize_user_ids(user_ids)
        if not ids:
            return set()
        if notify_local:
            self._notify_local(ids)
        await asyncio.to_thread(self._publish_to_redis, ids)
        return ids

    async def listen_remote(
        self,
        *,
        ready_event: asyncio.Event | None = None,
        poll_timeout_s: float = 0.25,
    ) -> None:
        """Subscribe to Redis pub/sub and wake local subscribers on remote revocations."""
        import redis as redis_lib

        backoff = 0.25
        while True:
            factory = self._async_redis_client_factory or _default_async_redis
            client = factory()
            pubsub = client.pubsub(ignore_subscribe_messages=True)
            try:
                await pubsub.subscribe(self.channel)
                backoff = 0.25
                if ready_event is not None and not ready_event.is_set():
                    ready_event.set()
                while True:
                    message = await pubsub.get_message(timeout=poll_timeout_s)
                    if message and message.get("type") == "message":
                        ids = parse_remote(message["data"])
                        if ids:
                            self._notify_local(ids)
                    elif message is None:
                        await asyncio.sleep(0.01)
            except asyncio.CancelledError:
                raise
            except (redis_lib.RedisError, OSError):
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
            finally:
                try:
                    await pubsub.aclose()
                except Exception:
                    pass
                await _close_async_client(client)

    async def start_remote_listener(
        self, *, wait_ready_timeout: float = 2.0
    ) -> asyncio.Task[None]:
        """Start the background Redis listener task on the current event loop."""
        if self._listener_task is not None and not self._listener_task.done():
            return self._listener_task
        ready = asyncio.Event()
        self._listener_task = asyncio.create_task(
            self.listen_remote(ready_event=ready),
            name=f"revocation-listener:{self.channel}",
        )
        if wait_ready_timeout > 0:
            try:
                await asyncio.wait_for(ready.wait(), timeout=wait_ready_timeout)
            except asyncio.TimeoutError:
                pass
        return self._listener_task

    async def stop_remote_listener(self) -> None:
        """Stop the background Redis listener task cleanly."""
        task = self._listener_task
        self._listener_task = None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


_default_hub = SessionRevocationHub()
_subscribers = _default_hub._subscribers


def get_hub() -> SessionRevocationHub:
    """Return the process-wide default session revocation hub."""
    return _default_hub


def subscribe(callback: Callable[[set[int]], None]) -> Callable[[], None]:
    """Register ``callback(user_ids)``; returns an unsubscribe function."""
    return _default_hub.subscribe(callback)


def notify(user_ids: Iterable[int], *, remote: bool = True) -> set[int]:
    """Wake local subscribers and tell other processes (best effort)."""
    return _default_hub.notify(user_ids, remote=remote)


def notify_users(user_ids: Iterable[int], *, remote: bool = True) -> set[int]:
    """Wake local subscribers and broadcast revocations to other workers."""
    return _default_hub.notify_users(user_ids, remote=remote)


def publish_revocations(
    user_ids: Iterable[int], *, notify_local: bool = True
) -> set[int]:
    """Wake local subscribers (optional) and synchronously publish to Redis."""
    return _default_hub.publish_revocations(user_ids, notify_local=notify_local)


async def publish_revocations_async(
    user_ids: Iterable[int], *, notify_local: bool = True
) -> set[int]:
    """Async helper for bulk SQL paths to wake local & remote workers immediately."""
    return await _default_hub.publish_revocations_async(
        user_ids, notify_local=notify_local
    )


def _publish_remote(ids: set[int]) -> None:
    global _sync_redis_client, _sync_redis_url
    try:
        import redis

        from sentinel.config import load_config

        url = load_config().redis.url
        client = _sync_redis_client
        if client is None or _sync_redis_url != url:
            client = redis.Redis.from_url(url, socket_connect_timeout=1, socket_timeout=1)
            _sync_redis_client = client
            _sync_redis_url = url
        client.publish(REVOCATION_CHANNEL, json.dumps(sorted(ids)))
    except Exception:
        _sync_redis_client = None
        logger.debug("Revocation broadcast failed; periodic re-checks still apply", exc_info=True)


def parse_remote(data: bytes | str) -> set[int]:
    """Parse a broadcast list of user ids; malformed input yields nothing."""
    try:
        values = json.loads(data)
    except (TypeError, ValueError):
        return set()
    if not isinstance(values, list):
        return set()
    return {v for v in values if isinstance(v, int) and not isinstance(v, bool)}


def _collect(session: Session, _flush_context, _instances) -> None:
    from sentinel.models.auth_session import AuthSession
    from sentinel.models.user import User

    pending: set[int] = session.info.setdefault(_PENDING_KEY, set())
    for obj in list(session.dirty) + list(session.deleted):
        if isinstance(obj, User):
            if obj in session.deleted:
                pending.add(obj.id)
                continue
            state = inspect(obj)
            if any(state.attrs[name].history.has_changes() for name in _WATCHED_USER_FIELDS):
                pending.add(obj.id)
        elif isinstance(obj, AuthSession):
            if obj in session.deleted or inspect(obj).attrs["revoked_at"].history.has_changes():
                pending.add(obj.user_id)


def _after_commit(session: Session) -> None:
    pending = session.info.pop(_PENDING_KEY, None)
    if pending:
        notify(pending)


def _after_rollback(session: Session) -> None:
    session.info.pop(_PENDING_KEY, None)


def install() -> None:
    """Install the ORM listeners once per process."""
    global _installed
    with _lock:
        if _installed:
            return
        event.listen(Session, "before_flush", _collect)
        event.listen(Session, "after_commit", _after_commit)
        event.listen(Session, "after_soft_rollback", lambda session, _tx: _after_rollback(session))
        _installed = True
