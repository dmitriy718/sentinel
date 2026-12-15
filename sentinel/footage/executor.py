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

import logging
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from sentinel.config import SentinelConfig
from sentinel.footage.actions import HANDLERS
from sentinel.footage.changes import (
    ACTIONS,
    APPROVED,
    EXECUTED,
    EXECUTING,
    EXPIRED,
    FAILED,
    PENDING,
    evaluate_quorum,
)
from sentinel.footage.policy import as_utc, utcnow
from sentinel.models.base import get_session
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.security.merkle_audit import global_merkle_engine

logger = logging.getLogger("sentinel.footage.executor")

_BATCH = 50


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
    request.status = FAILED
    request.failure_reason = reason[:300]
    request.resolved_at = now
    await _chain(session, request, "footage.change_failed", reason=reason[:300])
    await session.commit()


async def execute_approved_request(
    session: AsyncSession, request: FootageChangeRequest, config: SentinelConfig, now: datetime
) -> bool:
    request_id = request.id
    problem = await _quorum_problem(session, request)
    if problem:
        await _fail(session, request_id, problem, now)
        return False
    handler = HANDLERS.get(request.action)
    if handler is None:
        await _fail(session, request_id, "No executor for this action", now)
        return False

    # Mark the request as executing before any irreversible side effect. A
    # crash leaves it "executing", which is never retried automatically, so an
    # approved wipe cannot run twice.
    # Claim the request atomically: the API (inline) and the worker can both
    # see it as approved, and only one of them may run it.
    claimed = await session.execute(
        update(FootageChangeRequest)
        .where(FootageChangeRequest.id == request_id, FootageChangeRequest.status == APPROVED)
        .values(status=EXECUTING)
    )
    await session.commit()
    if claimed.rowcount != 1:
        return False
    await session.refresh(request)
    try:
        result = await handler(session, request, config)
        request = await session.get(FootageChangeRequest, request_id)
        request.status = EXECUTED
        request.result = result
        request.resolved_at = now
        await session.commit()
    except HTTPException as exc:
        # Validation failure while replaying an approved change (for example
        # the zone was deleted in the meantime). Nothing was committed.
        await session.rollback()
        await _fail(session, request_id, str(exc.detail), now, error_status=exc.status_code)
        return False
    except Exception as exc:
        logger.exception("Footage change %s failed", request_id)
        await session.rollback()
        await _fail(session, request_id, f"{type(exc).__name__}: {exc}", now)
        return False

    try:
        await global_merkle_engine.append_block(
            session,
            tenant_id=request.tenant_id,
            action="footage.change_executed",
            payload={
                "change_request_id": request.id,
                "change_action": request.action,
                "params": request.params,
                "status": request.status,
                "result": result,
            },
            actor_id=None,
            commit=True,
        )
    except Exception:
        logger.exception("Could not record execution of footage change %s", request_id)
        await session.rollback()
    return True


async def run_due_footage_changes(
    engine: AsyncEngine, config: SentinelConfig, *, now: datetime | None = None
) -> int:
    """Expire stale requests and execute approved ones whose delay has passed."""
    now = now or utcnow()
    executed = 0
    async for session in get_session(engine):
        await _expire_pending(session, now)
        # Filter on due time in SQL so requests still inside their delay can
        # never crowd due work out of the batch.
        result = await session.execute(
            select(FootageChangeRequest.id)
            .where(
                FootageChangeRequest.status == APPROVED,
                FootageChangeRequest.execute_after.isnot(None),
                FootageChangeRequest.execute_after <= now,
            )
            .order_by(FootageChangeRequest.execute_after, FootageChangeRequest.id)
            .limit(_BATCH)
        )
        due_ids = list(result.scalars().all())
        for request_id in due_ids:
            request = await session.get(FootageChangeRequest, request_id)
            if request is None or request.status != APPROVED:
                continue
            if await execute_approved_request(session, request, config, now):
                executed += 1
    return executed
