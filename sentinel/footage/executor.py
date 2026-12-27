"""Execute approved footage change requests.

Footage-file actions run only in the alert worker: the API process cannot write
footage storage (systemd ``ReadOnlyPaths`` / read-only Docker mounts). Database-
only actions flagged ``inline`` may also run in the API right after approval;
an atomic claim guarantees each request runs once. Replayed endpoints must
validate everything before their single final commit. Before acting, this executor re-checks
that enough *current* active owners approved, so a demoted or deactivated
approver, or a newly added owner, is accounted for at execution time.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any

from fastapi import HTTPException
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from sentinel.config import SentinelConfig
from sentinel.footage.actions import HANDLERS
from sentinel.footage.changes import (
    ACTIONS,
    APPROVED,
    EXECUTED,
    EXECUTED_PENDING_FINALIZATION,
    EXECUTING,
    EXPIRED,
    FAILED,
    PENDING,
    evaluate_quorum,
)
from sentinel.footage.policy import as_utc, utcnow
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_session
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.outbox import CleanupOutboxItem
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.storage.cleanup_outbox import (
    STATUS_COMPLETED,
    STATUS_DEAD_LETTER,
    STATUS_FAILED,
    STATUS_PENDING,
    cleanup_summary_for_action,
    enqueue_cleanup_items,
    process_cleanup_outbox,
)

logger = logging.getLogger("sentinel.footage.executor")

_BATCH = 50
STUCK_EXECUTING_THRESHOLD_S = 300
_MEDIA_CLEANUP_ACTIONS = frozenset(
    {"camera.purge_deleted", "storage.reclaim_archived", "tenant.wipe_footage"}
)


@dataclass
class _ExecutorTxContext:
    request_id: int
    before_commit: Callable[[AsyncSession, dict[str, Any]], Awaitable[None]]
    staged_for_finalization: bool = False


_EXECUTOR_TX_CONTEXT: ContextVar[_ExecutorTxContext | None] = ContextVar(
    "sentinel_footage_executor_tx_ctx", default=None
)


def current_executor_tx_context() -> _ExecutorTxContext | None:
    """Return the active executor transaction context when running inside execute_approved_request."""
    return _EXECUTOR_TX_CONTEXT.get()


def _merkle_target_ref(request_id: int) -> str:
    return f"footage.change_executed:{int(request_id)}"


async def _chain(
    session: AsyncSession, request: FootageChangeRequest, action: str, **extra: object
) -> None:
    await global_merkle_engine.append_block(
        session,
        tenant_id=request.tenant_id,
        action=action,
        payload={
            "change_request_id": request.id,
            "change_action": request.action,
            "params": request.params,
            "status": request.status,
            **extra,
        },
        actor_id=None,
        commit=False,
    )


async def _expire_pending(session: AsyncSession, now: datetime) -> None:
    result = await session.execute(
        select(FootageChangeRequest)
        .where(FootageChangeRequest.status == PENDING)
        .order_by(FootageChangeRequest.id)
        .limit(500)
    )
    changed = False
    for request in result.scalars().all():
        if as_utc(request.expires_at) <= now:
            request.status = EXPIRED
            request.resolved_at = now
            await _chain(session, request, "footage.change_expired")
            changed = True
    if changed:
        await session.commit()


async def _quorum_problem(session: AsyncSession, request: FootageChangeRequest) -> str | None:
    from sentinel.footage.changes import quorum_inputs  # noqa: PLC0415
    from sentinel.provenance.quorum_sig import (  # noqa: PLC0415
        verify_request_approval_signatures,
    )

    owners, approvers, admins, reconfirmed = await quorum_inputs(session, request)
    quorum = evaluate_quorum(
        request.action, request.params, owners, approvers, request.required_approvals,
        admins=admins, reconfirmed=reconfirmed,
    )
    if not quorum.reached:
        return (
            f"Approval no longer valid: {len(approvers & owners)} of "
            f"{quorum.required} current owners approved"
        )

    sigs_ok, verified_approvers, sig_problem = await verify_request_approval_signatures(
        session, request
    )
    if not sigs_ok:
        return f"Approval cryptographic attestation invalid: {sig_problem}"

    verified_quorum = evaluate_quorum(
        request.action,
        request.params,
        owners,
        verified_approvers,
        request.required_approvals,
        admins=admins,
        reconfirmed=reconfirmed,
    )
    if not verified_quorum.reached:
        return (
            f"Cryptographically verified quorum not met: "
            f"{len(verified_approvers & owners)} of {verified_quorum.required} current owners verified"
        )
    return None


async def _fail(
    session: AsyncSession,
    request_id: int,
    reason: str,
    now: datetime,
    *,
    error_status: int | None = None,
) -> None:
    request = await session.get(FootageChangeRequest, request_id)
    if request is None or request.status not in (APPROVED, EXECUTING):
        return
    spec = ACTIONS.get(request.action)
    if request.status == EXECUTING and not (spec and spec.inline):
        reason = f"Failed during execution; the change may be partially applied: {reason}"
    if error_status is not None:
        request.result = {"error_status": error_status}
    else:
        request.result = None
    request.status = FAILED
    request.failure_reason = reason[:300]
    request.resolved_at = now
    await _chain(session, request, "footage.change_failed", reason=reason[:300])
    await session.commit()


async def _ensure_merkle_append_outbox_item(
    session: AsyncSession,
    request: FootageChangeRequest,
    result_snapshot: dict[str, Any],
) -> None:
    merkle_target = _merkle_target_ref(request.id)
    existing_id = await session.scalar(
        select(CleanupOutboxItem.id)
        .where(
            CleanupOutboxItem.action_request_id == request.id,
            CleanupOutboxItem.media_kind == "merkle_append",
            CleanupOutboxItem.target_ref == merkle_target,
        )
        .limit(1)
    )
    if existing_id is not None:
        return
    await enqueue_cleanup_items(
        session,
        tenant_id=request.tenant_id,
        action_request_id=request.id,
        items=[
            {
                "media_kind": "merkle_append",
                "target_ref": merkle_target,
                "payload_json": {
                    "action": "footage.change_executed",
                    "actor_id": None,
                    "payload": {
                        "change_request_id": request.id,
                        "change_action": request.action,
                        "params": request.params,
                        "status": EXECUTED,
                        "result": dict(result_snapshot),
                    },
                },
            }
        ],
    )


async def _stage_pending_finalization(
    session: AsyncSession,
    request_id: int,
    result: dict[str, Any],
) -> FootageChangeRequest:
    request = await session.get(FootageChangeRequest, request_id)
    if request is None:
        raise RuntimeError(f"FootageChangeRequest {request_id} disappeared during execution")
    clean_result = dict(result or {})
    clean_result.pop("executing_started_at", None)
    clean_result["finalization_verified"] = False

    request.status = EXECUTED_PENDING_FINALIZATION
    request.result = clean_result
    await session.flush()
    await _ensure_merkle_append_outbox_item(session, request, clean_result)
    return request


async def _verify_merkle_block_persisted(
    session: AsyncSession,
    *,
    tenant_id: int,
    merkle_block_seq: int | None,
    merkle_block_hash: str | None,
) -> bool:
    if merkle_block_seq is None:
        return False
    row = await session.scalar(
        select(MerkleAuditBlock).where(
            MerkleAuditBlock.tenant_id == int(tenant_id),
            MerkleAuditBlock.sequence_number == int(merkle_block_seq),
            MerkleAuditBlock.action == "footage.change_executed",
        )
    )
    if row is None:
        return False
    if merkle_block_hash and row.block_hash != merkle_block_hash:
        return False
    return True


def _sync_media_result_fields(
    action: str,
    result: dict[str, Any],
    summary: dict[str, Any],
) -> dict[str, Any]:
    updated = dict(result)
    non_merkle = [
        item for item in summary["items"] if item["media_kind"] != "merkle_append"
    ]
    include_media = (
        action in _MEDIA_CLEANUP_ACTIONS
        or bool(non_merkle)
        or "media_cleanup_total" in updated
    )
    if include_media:
        media_completed = sum(
            1 for item in non_merkle if item["status"] == STATUS_COMPLETED
        )
        media_pending = sum(
            1 for item in non_merkle if item["status"] == STATUS_PENDING
        )
        media_failed = sum(
            1 for item in non_merkle if item["status"] == STATUS_FAILED
        )
        media_dead_letter = sum(
            1 for item in non_merkle if item["status"] == STATUS_DEAD_LETTER
        )
        updated["media_cleanup_total"] = len(non_merkle)
        updated["media_cleanup_completed"] = media_completed
        updated["media_cleanup_pending"] = media_pending
        updated["media_cleanup_failed"] = media_failed
        updated["media_cleanup_dead_letter"] = media_dead_letter
        if action == "tenant.wipe_footage":
            disk_items = [
                item for item in non_merkle if item["media_kind"] == "staged_dir"
            ]
            redis_items = [
                item for item in non_merkle if item["media_kind"] == "redis_tenant"
            ]
            updated["media_removed"] = all(
                item["status"] == STATUS_COMPLETED for item in disk_items
            )
            updated["redis_purged"] = all(
                item["status"] == STATUS_COMPLETED for item in redis_items
            )
            updated["cleanup_all_completed"] = bool(summary["all_completed"])
        else:
            updated["media_removed"] = all(
                item["status"] == STATUS_COMPLETED for item in non_merkle
            )
    updated["pending_cleanup"] = int(summary["pending"]) + int(summary["failed"])
    updated["dead_letter_cleanup"] = int(summary["dead_letter"])
    return updated


async def finalize_pending_request(
    session: AsyncSession,
    request_id: int,
    *,
    config: SentinelConfig,
    now: datetime | None = None,
    redis_client: Any = None,
) -> dict[str, Any]:
    """Process due cleanup & Merkle outbox items and finalize to EXECUTED iff all are verified."""
    now_utc = as_utc(now) or utcnow()
    request = await session.get(FootageChangeRequest, request_id)
    if request is None or request.status != EXECUTED_PENDING_FINALIZATION:
        return {
            "request_id": request_id,
            "finalized": False,
            "status": request.status if request is not None else None,
        }

    base_result = dict(request.result or {})
    await _ensure_merkle_append_outbox_item(session, request, base_result)

    await process_cleanup_outbox(
        session,
        config=config,
        redis_client=redis_client,
        action_request_id=request.id,
        limit=500,
        now=now_utc,
    )
    summary = await cleanup_summary_for_action(session, request.id)
    merkle_block_seq = summary.get("merkle_block_seq")
    merkle_block_hash = summary.get("merkle_block_hash")
    merkle_verified = await _verify_merkle_block_persisted(
        session,
        tenant_id=request.tenant_id,
        merkle_block_seq=merkle_block_seq,
        merkle_block_hash=merkle_block_hash,
    )

    updated_result = _sync_media_result_fields(request.action, base_result, summary)
    if merkle_block_seq is not None:
        updated_result["merkle_block_seq"] = int(merkle_block_seq)
    if merkle_block_hash is not None:
        updated_result["merkle_block_hash"] = str(merkle_block_hash)

    if summary["all_completed"] is True and merkle_verified:
        updated_result["finalization_verified"] = True
        updated_result["executed_at"] = now_utc.isoformat()
        request.status = EXECUTED
        request.resolved_at = now_utc
        request.result = updated_result
        await session.commit()
        return {
            "request_id": request.id,
            "finalized": True,
            "status": EXECUTED,
            "merkle_block_seq": int(merkle_block_seq),
            "merkle_block_hash": merkle_block_hash,
            "summary": summary,
        }

    updated_result["finalization_verified"] = False
    request.status = EXECUTED_PENDING_FINALIZATION
    request.result = updated_result
    await session.commit()
    logger.warning(
        "Footage change %s remains %s: pending=%s failed=%s dead_letter=%s merkle_verified=%s",
        request.id,
        EXECUTED_PENDING_FINALIZATION,
        summary["pending"],
        summary["failed"],
        summary["dead_letter"],
        merkle_verified,
    )
    return {
        "request_id": request.id,
        "finalized": False,
        "status": EXECUTED_PENDING_FINALIZATION,
        "merkle_block_seq": merkle_block_seq,
        "merkle_block_hash": merkle_block_hash,
        "summary": summary,
    }


async def execute_approved_request(
    session: AsyncSession, request: FootageChangeRequest, config: SentinelConfig, now: datetime
) -> bool:
    now_utc = as_utc(now) or utcnow()
    request_id = request.id
    handler = HANDLERS.get(request.action)
    if handler is None:
        await _fail(session, request_id, "No executor for this action", now_utc)
        return False

    # Lock the request row (FOR UPDATE on PostgreSQL) and re-verify quorum
    # inside the same claim transaction before marking it executing, so a
    # concurrent demotion/revocation or double claim cannot race an irreversible
    # side effect.
    locked = await session.scalar(
        select(FootageChangeRequest)
        .where(FootageChangeRequest.id == request_id)
        .with_for_update()
    )
    if locked is None or locked.status != APPROVED:
        await session.rollback()
        if locked is not None:
            await session.refresh(request)
        return False
    problem = await _quorum_problem(session, locked)
    if problem:
        await _fail(session, request_id, problem, now_utc)
        return False

    # Mark the request as executing before any irreversible side effect. A
    # crash leaves it "executing", which is never retried automatically, so an
    # approved wipe cannot run twice (and stuck EXECUTING rows are surfaced by
    # detect_stuck_executing_requests).
    claimed = await session.execute(
        update(FootageChangeRequest)
        .where(FootageChangeRequest.id == request_id, FootageChangeRequest.status == APPROVED)
        .values(
            status=EXECUTING,
            result={"executing_started_at": now_utc.isoformat()},
        )
    )
    if claimed.rowcount != 1:
        await session.rollback()
        await session.refresh(request)
        return False
    await session.commit()
    await session.refresh(request)

    async def _before_handler_commit(
        tx_session: AsyncSession, handler_result: dict[str, Any]
    ) -> None:
        await _stage_pending_finalization(tx_session, request_id, handler_result)
        tx_ctx.staged_for_finalization = True

    tx_ctx = _ExecutorTxContext(
        request_id=request_id,
        before_commit=_before_handler_commit,
    )
    token = _EXECUTOR_TX_CONTEXT.set(tx_ctx)
    try:
        result = await handler(session, request, config)
        if not tx_ctx.staged_for_finalization:
            await _stage_pending_finalization(session, request_id, result)
            tx_ctx.staged_for_finalization = True
            await session.commit()
    except HTTPException as exc:
        await session.rollback()
        current_req = await session.get(FootageChangeRequest, request_id)
        if current_req is None or current_req.status != EXECUTED_PENDING_FINALIZATION:
            # Validation failure while replaying an approved change (for example
            # the zone was deleted in the meantime). Nothing was committed.
            await _fail(
                session, request_id, str(exc.detail), now_utc, error_status=exc.status_code
            )
            return False
        logger.exception(
            "Post-commit error after staging footage change %s; continuing finalization",
            request_id,
        )
    except Exception as exc:
        await session.rollback()
        current_req = await session.get(FootageChangeRequest, request_id)
        if current_req is None or current_req.status != EXECUTED_PENDING_FINALIZATION:
            logger.exception("Footage change %s failed", request_id)
            await _fail(session, request_id, f"{type(exc).__name__}: {exc}", now_utc)
            return False
        logger.exception(
            "Post-commit error after staging footage change %s; continuing finalization",
            request_id,
        )
    finally:
        _EXECUTOR_TX_CONTEXT.reset(token)

    await finalize_pending_request(session, request_id, config=config, now=now_utc)
    refreshed = await session.get(FootageChangeRequest, request_id)
    if refreshed is not None:
        await session.refresh(refreshed)
    return True


def _executing_started_at(request: FootageChangeRequest) -> datetime | None:
    res = request.result if isinstance(request.result, dict) else {}
    raw_started = res.get("executing_started_at")
    if isinstance(raw_started, str) and raw_started.strip():
        try:
            return as_utc(datetime.fromisoformat(raw_started))
        except ValueError:
            pass
    return (
        as_utc(request.execute_after)
        or as_utc(request.approved_at)
        or as_utc(request.created_at)
    )


async def detect_stuck_executing_requests(
    session: AsyncSession,
    *,
    tenant_id: int | None = None,
    now: datetime | None = None,
    threshold_s: int = STUCK_EXECUTING_THRESHOLD_S,
    log_warnings: bool = True,
) -> list[dict[str, Any]]:
    """Find FootageChangeRequest rows stuck in EXECUTING longer than ``threshold_s``."""
    now_utc = as_utc(now) or utcnow()
    threshold = max(0, int(threshold_s))
    stmt = select(FootageChangeRequest).where(FootageChangeRequest.status == EXECUTING)
    if tenant_id is not None:
        stmt = stmt.where(FootageChangeRequest.tenant_id == int(tenant_id))
    stmt = stmt.order_by(FootageChangeRequest.id.asc())
    rows = list((await session.execute(stmt)).scalars().all())

    stuck: list[dict[str, Any]] = []
    for req in rows:
        started = _executing_started_at(req)
        if started is None:
            continue
        age_s = (now_utc - started).total_seconds()
        if age_s >= threshold:
            entry = {
                "id": req.id,
                "tenant_id": req.tenant_id,
                "action": req.action,
                "executing_started_at": started.isoformat(),
                "stuck_seconds": round(age_s, 1),
            }
            stuck.append(entry)
            if log_warnings:
                logger.warning(
                    "Footage change request %s (tenant=%s action=%s) stuck in EXECUTING for %.1fs (threshold=%ss)",
                    req.id,
                    req.tenant_id,
                    req.action,
                    age_s,
                    threshold,
                )
    return stuck


async def reconcile_pending_finalizations_in_session(
    session: AsyncSession,
    config: SentinelConfig,
    *,
    now: datetime | None = None,
    limit: int = _BATCH,
) -> dict[str, int]:
    """Retry due outbox items for EXECUTED_PENDING_FINALIZATION requests in ``session``."""
    now_utc = as_utc(now) or utcnow()
    # Avoid head-of-line starvation from requests whose outbox items are all
    # dead-lettered or still in exponential backoff by prioritizing rows with
    # at least one due non-dead-letter item (or missing merkle/outbox items).
    due_outbox_exists = (
        select(CleanupOutboxItem.id)
        .where(
            CleanupOutboxItem.action_request_id == FootageChangeRequest.id,
            CleanupOutboxItem.status.in_((STATUS_PENDING, STATUS_FAILED)),
            or_(
                CleanupOutboxItem.next_attempt_at.is_(None),
                CleanupOutboxItem.next_attempt_at <= now_utc,
            ),
        )
        .exists()
    )
    no_merkle_item_exists = (
        ~select(CleanupOutboxItem.id)
        .where(
            CleanupOutboxItem.action_request_id == FootageChangeRequest.id,
            CleanupOutboxItem.media_kind == "merkle_append",
        )
        .exists()
    )
    has_incomplete_outbox = (
        select(CleanupOutboxItem.id)
        .where(
            CleanupOutboxItem.action_request_id == FootageChangeRequest.id,
            CleanupOutboxItem.status.in_(
                (STATUS_PENDING, STATUS_FAILED, STATUS_DEAD_LETTER)
            ),
        )
        .exists()
    )
    pending_ids = list(
        (
            await session.execute(
                select(FootageChangeRequest.id)
                .where(
                    FootageChangeRequest.status == EXECUTED_PENDING_FINALIZATION,
                    or_(
                        due_outbox_exists,
                        no_merkle_item_exists,
                        ~has_incomplete_outbox,
                    ),
                )
                .order_by(FootageChangeRequest.id.asc())
                .limit(max(1, int(limit)))
            )
        )
        .scalars()
        .all()
    )
    finalized = 0
    for req_id in pending_ids:
        outcome = await finalize_pending_request(
            session, req_id, config=config, now=now_utc
        )
        if outcome["finalized"]:
            finalized += 1
    remaining = int(
        await session.scalar(
            select(func.count(FootageChangeRequest.id)).where(
                FootageChangeRequest.status == EXECUTED_PENDING_FINALIZATION
            )
        )
        or 0
    )
    return {
        "checked": len(pending_ids),
        "finalized": finalized,
        "remaining": remaining,
    }


async def reconcile_pending_finalizations(
    engine: AsyncEngine,
    config: SentinelConfig,
    *,
    now: datetime | None = None,
    limit: int = _BATCH,
) -> dict[str, int]:
    """Reconcile all EXECUTED_PENDING_FINALIZATION requests across a fresh session."""
    async for session in get_session(engine):
        return await reconcile_pending_finalizations_in_session(
            session, config, now=now, limit=limit
        )
    return {"checked": 0, "finalized": 0, "remaining": 0}


async def reconcile_footage_changes(
    engine: AsyncEngine,
    config: SentinelConfig,
    *,
    now: datetime | None = None,
    stuck_threshold_s: int = STUCK_EXECUTING_THRESHOLD_S,
) -> dict[str, Any]:
    """Expire stale requests, reconcile pending finalizations, execute due requests, and detect stuck EXECUTING rows."""
    now_utc = as_utc(now) or utcnow()
    executed = 0
    finalized = 0
    pending_remaining = 0
    stuck_executing: list[dict[str, Any]] = []

    async for session in get_session(engine):
        await _expire_pending(session, now_utc)

        # 1. Reconcile previously-staged EXECUTED_PENDING_FINALIZATION requests first
        # so newly executed requests in step 2 are never double-counted.
        reconciled = await reconcile_pending_finalizations_in_session(
            session, config, now=now_utc, limit=_BATCH
        )
        finalized = reconciled["finalized"]

        # 2. Filter on due time in SQL so requests still inside their delay can
        # never crowd due work out of the batch.
        result = await session.execute(
            select(FootageChangeRequest.id)
            .where(
                FootageChangeRequest.status == APPROVED,
                FootageChangeRequest.execute_after.isnot(None),
                FootageChangeRequest.execute_after <= now_utc,
            )
            .order_by(FootageChangeRequest.execute_after, FootageChangeRequest.id)
            .limit(_BATCH)
        )
        due_ids = list(result.scalars().all())
        for request_id in due_ids:
            request = await session.get(FootageChangeRequest, request_id)
            if request is None or request.status != APPROVED:
                continue
            if await execute_approved_request(session, request, config, now_utc):
                executed += 1

        pending_remaining = int(
            await session.scalar(
                select(func.count(FootageChangeRequest.id)).where(
                    FootageChangeRequest.status == EXECUTED_PENDING_FINALIZATION
                )
            )
            or 0
        )
        stuck_executing = await detect_stuck_executing_requests(
            session, now=now_utc, threshold_s=stuck_threshold_s, log_warnings=True
        )

    return {
        "executed": executed,
        "finalized": finalized,
        "pending_finalization_remaining": pending_remaining,
        "stuck_executing_ids": [entry["id"] for entry in stuck_executing],
        "stuck_executing": stuck_executing,
    }


async def run_due_footage_changes(
    engine: AsyncEngine,
    config: SentinelConfig,
    *,
    now: datetime | None = None,
    stuck_threshold_s: int = STUCK_EXECUTING_THRESHOLD_S,
) -> int:
    """Expire stale requests, reconcile pending finalizations, and execute approved ones whose delay has passed."""
    summary = await reconcile_footage_changes(
        engine, config, now=now, stuck_threshold_s=stuck_threshold_s
    )
    return int(summary["executed"]) + int(summary["finalized"])
