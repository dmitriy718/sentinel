"""Owner dual-control footage change requests: review, approve, reject."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.footage.changes import (
    EXECUTED_PENDING_FINALIZATION,
    approval_user_ids_for_requests,
    approve_change_request,
    create_change_request,
    reject_change_request,
    serialize_change_request,
)
from sentinel.footage.executor import (
    STUCK_EXECUTING_THRESHOLD_S,
    detect_stuck_executing_requests,
)
from sentinel.footage.inline import respond_after_approval, run_inline_if_ready
from sentinel.footage.policy import (
    active_owner_ids,
    approvals_required,
    is_footage_owner,
    require_footage_owner,
)
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.user import User

router = APIRouter(prefix="/api/footage/changes", tags=["footage"])


async def _tenant_finalization_health(
    session: AsyncSession, tenant_id: int
) -> tuple[int, list[dict[str, Any]]]:
    pending_finalization_count = int(
        await session.scalar(
            select(func.count(FootageChangeRequest.id)).where(
                FootageChangeRequest.tenant_id == tenant_id,
                FootageChangeRequest.status == EXECUTED_PENDING_FINALIZATION,
            )
        )
        or 0
    )
    stuck_executing = await detect_stuck_executing_requests(
        session,
        tenant_id=tenant_id,
        threshold_s=STUCK_EXECUTING_THRESHOLD_S,
        log_warnings=False,
    )
    return pending_finalization_count, stuck_executing


@router.get("", summary="List footage change requests for this tenant")
async def list_footage_changes(
    status_filter: str | None = Query(None, alias="status", max_length=40),
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Every tenant user may see requests (read-only); only owners may act."""
    query = select(FootageChangeRequest).where(
        FootageChangeRequest.tenant_id == user.tenant_id
    )
    if status_filter:
        query = query.where(FootageChangeRequest.status == status_filter)
    result = await session.execute(
        query.order_by(FootageChangeRequest.id.desc()).limit(limit)
    )
    requests = list(result.scalars().all())
    approvals_by_request = await approval_user_ids_for_requests(
        session, [req.id for req in requests]
    )
    owners = await active_owner_ids(session, user.tenant_id)
    pending_finalization_count, stuck_executing = await _tenant_finalization_health(
        session, user.tenant_id
    )
    return {
        "can_approve": is_footage_owner(user),
        "current_user_id": user.id,
        "owner_count": len(owners),
        "approvals_required": approvals_required(len(owners)),
        "pending_finalization_count": pending_finalization_count,
        "stuck_executing_count": len(stuck_executing),
        "stuck_executing_ids": [entry["id"] for entry in stuck_executing],
        "requests": [
            await serialize_change_request(
                session,
                request,
                approved_by=approvals_by_request.get(request.id, []),
                for_user_id=user.id,
            )
            for request in requests
        ],
    }


@router.get("/health", summary="Footage change finalization & stuck-execution health for this tenant")
async def footage_changes_health(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Return tenant-scoped counts of pending finalizations and stuck EXECUTING requests."""
    pending_finalization_count, stuck_executing = await _tenant_finalization_health(
        session, user.tenant_id
    )
    return {
        "tenant_id": user.tenant_id,
        "pending_finalization_count": pending_finalization_count,
        "stuck_executing_count": len(stuck_executing),
        "stuck_executing_ids": [entry["id"] for entry in stuck_executing],
        "stuck_executing": stuck_executing,
        "stuck_threshold_seconds": STUCK_EXECUTING_THRESHOLD_S,
    }


class ApproveFootageChangePayload(BaseModel):
    signature_b64: str | None = Field(
        default=None,
        description="Optional detached Ed25519 or WebAuthn-ES256 signature over canonical approval digest",
    )
    key_id: str | None = Field(
        default=None,
        description="Optional registered OwnerApprovalKey identifier",
    )


@router.post("/{request_id}/approve", summary="Approve a footage change (owner)")
async def approve_footage_change(
    request_id: int,
    payload: ApproveFootageChangePayload | None = Body(default=None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    request = await approve_change_request(
        session,
        user,
        request_id,
        signature_b64=payload.signature_b64 if payload else None,
        key_id=payload.key_id if payload else None,
    )
    await session.commit()
    # Database-only changes apply as soon as the last required owner approves.
    await run_inline_if_ready(session, request)
    return await serialize_change_request(session, request, for_user_id=user.id)


@router.post("/{request_id}/reject", summary="Reject or stop a footage change (owner)")
async def reject_footage_change(
    request_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    request = await reject_change_request(session, user, request_id)
    await session.commit()
    return await serialize_change_request(session, request, for_user_id=user.id)


owners_router = APIRouter(prefix="/api/footage/owners", tags=["footage"])


async def _tenant_user(session: AsyncSession, tenant_id: int, user_id: int) -> User:
    target = await session.get(User, user_id)
    if target is None or target.tenant_id != tenant_id or not target.is_active:
        raise HTTPException(status_code=404, detail="User not found")
    return target


@owners_router.get("", summary="List tenant users and their footage roles (owner)")
async def list_tenant_users(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_footage_owner(user)
    result = await session.execute(
        select(User)
        .where(User.tenant_id == user.tenant_id, User.is_active.is_(True))
        .order_by(User.email)
    )
    return {
        "users": [
            {"id": u.id, "email": u.email, "role": u.role, "is_owner": u.role == "owner"}
            for u in result.scalars().all()
            if not u.is_platform_admin
        ]
    }


@owners_router.post("/{user_id}/promote", summary="Request making a user an owner")
async def promote_owner(
    user_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Owners control footage, so adding one needs the existing owners' approval."""
    require_footage_owner(user)
    target = await _tenant_user(session, user.tenant_id, user_id)
    if target.role == "owner":
        raise HTTPException(status_code=409, detail="User is already an owner")
    if target.is_platform_admin:
        raise HTTPException(status_code=409, detail="Platform administrators cannot be owners")
    request = await create_change_request(session, user, "owner.promote", {"user_id": user_id})
    await session.commit()
    return await respond_after_approval(session, request)


@owners_router.post("/{user_id}/remove", summary="Request removing an owner")
async def remove_owner(
    user_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> Response:
    """Remove an owner (they keep read-only access).

    With the departing owner's consent it applies once the other required
    owners approve. Without consent the other owners must agree and it waits
    7 days, during which any owner, including the one being removed, can stop it.
    """
    require_footage_owner(user)
    target = await _tenant_user(session, user.tenant_id, user_id)
    if target.role != "owner":
        raise HTTPException(status_code=409, detail="User is not an owner")
    owners = await active_owner_ids(session, user.tenant_id)
    if owners == {user_id}:
        raise HTTPException(status_code=409, detail="A tenant must keep at least one owner")
    request = await create_change_request(session, user, "owner.remove", {"user_id": user_id})
    await session.commit()
    return await respond_after_approval(session, request)
