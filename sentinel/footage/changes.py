"""Create, approve, and reject owner dual-control footage change requests.

API processes only record intent and approvals here. The alert worker executes
approved requests (``sentinel.footage.executor``) after re-verifying approvals.
Callers own the transaction and must commit.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.footage.policy import (
    PENDING_REQUEST_TTL,
    RETENTION_DECREASE_DELAY,
    RETENTION_MAX_DAYS,
    RETENTION_MIN_DAYS,
    OWNER_REMOVAL_DELAY,
    active_owner_ids,
    approvals_required,
    as_utc,
    require_footage_owner,
    utcnow,
)
from sentinel.models.footage_change import FootageChangeApproval, FootageChangeRequest
from sentinel.models.user import User
from sentinel.security.merkle_audit import global_merkle_engine

PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
EXPIRED = "expired"
EXECUTING = "executing"
EXECUTED = "executed"
FAILED = "failed"
OPEN_STATUSES = (PENDING, APPROVED)


def _no_params(params: dict[str, Any]) -> dict[str, Any]:
    if params:
        raise ValueError("This action takes no parameters")
    return {}


def _retention_params(params: dict[str, Any]) -> dict[str, Any]:
    days = params.get("retention_days")
    if not isinstance(days, int) or isinstance(days, bool):
        raise ValueError("retention_days must be an integer")
    if not RETENTION_MIN_DAYS <= days <= RETENTION_MAX_DAYS:
        raise ValueError(
            f"retention_days must be between {RETENTION_MIN_DAYS} and {RETENTION_MAX_DAYS}"
        )
    return {"retention_days": days}


def _incident_params(params: dict[str, Any]) -> dict[str, Any]:
    incident_id = params.get("incident_id")
    if not isinstance(incident_id, int) or isinstance(incident_id, bool) or incident_id < 1:
        raise ValueError("incident_id must be a positive integer")
    return {"incident_id": incident_id}


def _reclaim_params(params: dict[str, Any]) -> dict[str, Any]:
    days = params.get("older_than_days")
    if not isinstance(days, int) or isinstance(days, bool) or days < RETENTION_MIN_DAYS:
        raise ValueError(f"older_than_days must be at least {RETENTION_MIN_DAYS}")
    return {"older_than_days": days}


def _user_params(params: dict[str, Any]) -> dict[str, Any]:
    user_id = params.get("user_id")
    if not isinstance(user_id, int) or isinstance(user_id, bool) or user_id < 1:
        raise ValueError("user_id must be a positive integer")
    return {"user_id": user_id}


def _coverage_params(params: dict[str, Any]) -> dict[str, Any]:
    """Coverage changes carry the original request; handlers re-validate it."""
    if not isinstance(params.get("target"), dict) or not isinstance(params.get("body"), dict):
        raise ValueError("Coverage changes need a target and a body")
    return {"target": params["target"], "body": params["body"], "summary": str(params.get("summary", ""))[:200]}


@dataclass(frozen=True)
class ActionSpec:
    description: str
    validate: Callable[[dict[str, Any]], dict[str, Any]]
    delay: timedelta = timedelta(0)
    # Database-only changes are applied by the API as soon as they are
    # approved; footage file changes always run in the worker.
    inline: bool = False


ACTIONS: dict[str, ActionSpec] = {
    "retention.decrease": ActionSpec(
        "Shorten footage retention", _retention_params, RETENTION_DECREASE_DELAY
    ),
    "recording.disable_clip_saving": ActionSpec("Stop saving clips", _no_params),
    "tenant.wipe_footage": ActionSpec("Delete all tenant footage and data", _no_params),
    "incident.delete": ActionSpec("Delete an incident (removes evidence protection)", _incident_params),
    "camera.purge_deleted": ActionSpec("Permanently purge deleted cameras", _no_params),
    "storage.reclaim_archived": ActionSpec("Delete local copies of archived clips", _reclaim_params),
    "owner.promote": ActionSpec("Make a user an owner", _user_params, inline=True),
    "owner.remove": ActionSpec("Remove an owner", _user_params, OWNER_REMOVAL_DELAY, inline=True),
    "detect_all.disable": ActionSpec("Turn off detect-all alerts", _no_params, inline=True),
    "zone.update": ActionSpec("Change a detection zone", _coverage_params, inline=True),
    "zone.delete": ActionSpec("Delete a detection zone", _coverage_params, inline=True),
    "profile.update": ActionSpec("Change a camera profile", _coverage_params, inline=True),
    "profile.activate": ActionSpec("Switch a camera's active profile", _coverage_params, inline=True),
    "profile.apply": ActionSpec("Apply a profile template to a camera", _coverage_params, inline=True),
    "profile.replace_zones": ActionSpec("Replace a profile's zones", _coverage_params, inline=True),
    "profile.delete": ActionSpec("Delete a camera profile", _coverage_params, inline=True),
    "schedule.create": ActionSpec("Add a profile schedule", _coverage_params, inline=True),
    "schedule.update": ActionSpec("Change a profile schedule", _coverage_params, inline=True),
    "schedule.delete": ActionSpec("Delete a profile schedule", _coverage_params, inline=True),
    "camera.delete": ActionSpec("Remove a camera", _coverage_params, inline=True),
    "motion.update_config": ActionSpec("Change a camera's frame sampling", _coverage_params, inline=True),
    "hotkey.trigger": ActionSpec("Switch a camera profile with a hotkey", _coverage_params, inline=True),
}


@dataclass(frozen=True)
class Quorum:
    reached: bool
    required: int
    delay: timedelta


def evaluate_quorum(
    action: str,
    params: dict[str, Any],
    owners: set[int],
    approvers: set[int],
    snapshot_required: int = 1,
) -> Quorum:
    """Decide whether current owners' approvals are enough, and the delay.

    Removing an owner is special: the owner being removed never counts toward
    approving their own removal unless they consent. With consent it applies at
    once; without it the other owners must agree and it waits 7 days, during
    which any owner (including the one being removed) can stop it.
    """
    valid = approvers & owners
    if action == "owner.remove":
        target = params.get("user_id")
        others = owners - {target}
        others_approving = valid & others
        if target in valid:
            needed = max(1, approvals_required(len(owners)) - 1)
            return Quorum(len(others_approving) >= needed, needed + 1, timedelta(0))
        needed = approvals_required(len(others))
        return Quorum(len(others_approving) >= needed, needed, OWNER_REMOVAL_DELAY)
    needed = max(snapshot_required, approvals_required(len(owners)))
    return Quorum(len(valid) >= needed, needed, ACTIONS[action].delay)


async def _chain(
    session: AsyncSession, request: FootageChangeRequest, action: str, actor_id: int | None, **extra: Any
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
        actor_id=actor_id,
        commit=False,
    )


async def approval_user_ids(session: AsyncSession, request_id: int) -> list[int]:
    result = await session.execute(
        select(FootageChangeApproval.user_id)
        .where(
            FootageChangeApproval.request_id == request_id,
            FootageChangeApproval.decision == "approve",
        )
        .order_by(FootageChangeApproval.id)
    )
    return list(result.scalars().all())


async def _expire_if_due(
    session: AsyncSession, request: FootageChangeRequest, now: datetime
) -> bool:
    if request.status == PENDING and as_utc(request.expires_at) <= now:
        request.status = EXPIRED
        request.resolved_at = now
        await _chain(session, request, "footage.change_expired", None)
        return True
    return False


async def _get_tenant_request(
    session: AsyncSession, user: User, request_id: int
) -> FootageChangeRequest:
    result = await session.execute(
        select(FootageChangeRequest).where(
            FootageChangeRequest.id == request_id,
            FootageChangeRequest.tenant_id == user.tenant_id,
        )
    )
    request = result.scalar_one_or_none()
    if request is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Change request not found")
    return request


async def _record_approval(
    session: AsyncSession, request: FootageChangeRequest, user: User, now: datetime
) -> None:
    if user.id in await approval_user_ids(session, request.id):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="You have already approved this change; a different owner must approve it",
        )
    session.add(FootageChangeApproval(request_id=request.id, user_id=user.id, decision="approve"))
    await session.flush()
    owners = await active_owner_ids(session, request.tenant_id)
    approvers = set(await approval_user_ids(session, request.id))
    quorum = evaluate_quorum(
        request.action, request.params, owners, approvers, request.required_approvals
    )
    await _chain(
        session, request, "footage.change_approved", user.id, approvals=len(approvers & owners)
    )
    if quorum.reached:
        # Compare-and-set so two owners approving at once cannot both act on
        # the transition.
        result = await session.execute(
            update(FootageChangeRequest)
            .where(FootageChangeRequest.id == request.id, FootageChangeRequest.status == request.status)
            .values(status=APPROVED, approved_at=now, execute_after=now + quorum.delay)
        )
        if result.rowcount != 1:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This change request was updated by someone else; reload and retry",
            )
        await session.refresh(request)
        await _chain(session, request, "footage.change_quorum_reached", user.id)


async def create_change_request(
    session: AsyncSession,
    user: User,
    action: str,
    params: dict[str, Any] | None = None,
    *,
    now: datetime | None = None,
) -> FootageChangeRequest:
    """Record an owner's request. The requester counts as the first approval.

    If an identical request is already pending, a different owner's request
    counts as their approval of it, so two owners asking for the same change is
    a valid dual sign-off.
    """
    require_footage_owner(user)
    if action not in ACTIONS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Unknown footage action")
    try:
        clean = ACTIONS[action].validate(dict(params or {}))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    now = now or utcnow()

    existing_result = await session.execute(
        select(FootageChangeRequest).where(
            FootageChangeRequest.tenant_id == user.tenant_id,
            FootageChangeRequest.action == action,
            FootageChangeRequest.status == PENDING,
        )
    )
    for existing in existing_result.scalars().all():
        if await _expire_if_due(session, existing, now):
            continue
        if existing.params != clean:
            continue
        if user.id not in await approval_user_ids(session, existing.id):
            await _record_approval(session, existing, user, now)
        return existing

    if action == "owner.remove":
        # After an owner stops their removal, the same request cannot be
        # re-filed for 7 days, so it cannot be used to wear them down.
        rejected = await session.execute(
            select(FootageChangeRequest).where(
                FootageChangeRequest.tenant_id == user.tenant_id,
                FootageChangeRequest.action == action,
                FootageChangeRequest.status == REJECTED,
            )
        )
        for previous in rejected.scalars().all():
            resolved = as_utc(previous.resolved_at)
            if previous.params == clean and resolved and now - resolved < OWNER_REMOVAL_DELAY:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This owner removal was stopped recently; it can be requested again after 7 days",
                )

    if action == "retention.decrease":
        # One retention change at a time, so requests cannot pile up and the
        # owners always know which value they are approving.
        open_result = await session.execute(
            select(FootageChangeRequest).where(
                FootageChangeRequest.tenant_id == user.tenant_id,
                FootageChangeRequest.action == action,
                FootageChangeRequest.status.in_(OPEN_STATUSES),
            )
        )
        open_request = open_result.scalars().first()
        if open_request is not None and open_request.params == clean:
            return open_request
        if open_request is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A retention change is already waiting; reject it before requesting another",
            )

    owners = await active_owner_ids(session, user.tenant_id)
    request = FootageChangeRequest(
        tenant_id=user.tenant_id,
        action=action,
        params=clean,
        status=PENDING,
        requested_by=user.id,
        required_approvals=evaluate_quorum(action, clean, owners, set()).required,
        created_at=now,
        expires_at=now + PENDING_REQUEST_TTL,
    )
    session.add(request)
    await session.flush()
    await _chain(session, request, "footage.change_requested", user.id)
    await _record_approval(session, request, user, now)
    return request


async def approve_change_request(
    session: AsyncSession, user: User, request_id: int, *, now: datetime | None = None
) -> FootageChangeRequest:
    require_footage_owner(user)
    now = now or utcnow()
    request = await _get_tenant_request(session, user, request_id)
    if await _expire_if_due(session, request, now):
        await session.commit()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Change request has expired")
    consenting_target = (
        request.action == "owner.remove"
        and request.status == APPROVED
        and request.params.get("user_id") == user.id
    )
    if request.status != PENDING and not consenting_target:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Change request is {request.status}, not pending",
        )
    await _record_approval(session, request, user, now)
    return request


async def reject_change_request(
    session: AsyncSession, user: User, request_id: int, *, now: datetime | None = None
) -> FootageChangeRequest:
    """Any owner may stop a change that has not executed yet."""
    require_footage_owner(user)
    now = now or utcnow()
    request = await _get_tenant_request(session, user, request_id)
    if request.status not in OPEN_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Change request is {request.status} and can no longer be rejected",
        )
    decided = await session.scalar(
        select(FootageChangeApproval).where(
            FootageChangeApproval.request_id == request.id,
            FootageChangeApproval.user_id == user.id,
        )
    )
    if decided is None:
        session.add(
            FootageChangeApproval(request_id=request.id, user_id=user.id, decision="reject")
        )
    else:
        decided.decision = "reject"
    request.status = REJECTED
    request.resolved_at = now
    await session.flush()
    await _chain(session, request, "footage.change_rejected", user.id)
    return request


def _iso(value: datetime | None) -> str | None:
    value = as_utc(value)
    return value.isoformat() if value else None


async def serialize_change_request(
    session: AsyncSession, request: FootageChangeRequest
) -> dict[str, Any]:
    return {
        "id": request.id,
        "action": request.action,
        "description": ACTIONS[request.action].description if request.action in ACTIONS else request.action,
        "params": request.params,
        "status": request.status,
        "requested_by": request.requested_by,
        "required_approvals": request.required_approvals,
        "approved_by": await approval_user_ids(session, request.id),
        "created_at": _iso(request.created_at),
        "expires_at": _iso(request.expires_at),
        "approved_at": _iso(request.approved_at),
        "execute_after": _iso(request.execute_after),
        "resolved_at": _iso(request.resolved_at),
        "result": request.result,
        "failure_reason": request.failure_reason,
    }


async def change_request_response(
    session: AsyncSession, request: FootageChangeRequest
) -> JSONResponse:
    """202 response returned by endpoints that used to change footage directly."""
    body = {
        "status": "pending_approval" if request.status == PENDING else request.status,
        "detail": (
            "Awaiting approval from another owner"
            if request.status == PENDING
            else "Approved; Sentinel will apply this change"
        ),
        "change_request": await serialize_change_request(session, request),
    }
    return JSONResponse(status_code=status.HTTP_202_ACCEPTED, content=body)
