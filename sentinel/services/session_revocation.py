"""Process-wide notifications when a user's live sessions must be re-checked.

Logout, password change, deactivation and role changes all go through the
ORM. A session listener collects affected user ids during flush and, after
the transaction commits, notifies in-process subscribers (the live relay)
immediately. The relay also forwards the ids over the main Redis channel so
other API processes re-check their sockets too. The 60 s periodic re-check
remains the backstop for bulk updates that bypass ORM events.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

REVOCATION_CHANNEL = "sentinel:auth:revocations"
_WATCHED_USER_FIELDS = ("token_version", "is_active", "role", "password_change_required", "tenant_id")
_PENDING_KEY = "sentinel_revoked_user_ids"

_subscribers: list[Callable[[set[int]], None]] = []
_lock = threading.Lock()
_installed = False
_publish_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="revocation-pub")
_sync_redis_client = None
_sync_redis_url = None


def subscribe(callback: Callable[[set[int]], None]) -> Callable[[], None]:
    """Register ``callback(user_ids)``; returns an unsubscribe function."""
    with _lock:
        _subscribers.append(callback)

    def unsubscribe() -> None:
        with _lock:
            if callback in _subscribers:
                _subscribers.remove(callback)

    return unsubscribe


def notify(user_ids: Iterable[int], *, remote: bool = True) -> None:
    """Wake local subscribers and tell other processes (best effort)."""
    ids = {int(user_id) for user_id in user_ids if user_id is not None}
    if not ids:
        return
    with _lock:
        callbacks = list(_subscribers)
    for callback in callbacks:
        try:
            callback(ids)
        except Exception:
            logger.debug("Revocation subscriber failed", exc_info=True)
    if remote:
        _publish_pool.submit(_publish_remote, ids)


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
