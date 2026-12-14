"""Owner dual-control footage change requests: review, approve, reject."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.footage.changes import (
    approve_change_request,
    reject_change_request,
    serialize_change_request,
)
from sentinel.footage.policy import active_owner_ids, approvals_required, is_footage_owner
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.user import User

router = APIRouter(prefix="/api/footage/changes", tags=["footage"])


@router.get("", summary="List footage change requests for this tenant")
async def list_footage_changes(
    status_filter: str | None = Query(None, alias="status", max_length=20),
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
    owners = await active_owner_ids(session, user.tenant_id)
    return {
        "can_approve": is_footage_owner(user),
        "owner_count": len(owners),
        "approvals_required": approvals_required(len(owners)),
        "requests": [
            await serialize_change_request(session, request)
            for request in result.scalars().all()
        ],
    }


@router.post("/{request_id}/approve", summary="Approve a footage change (owner)")
async def approve_footage_change(
    request_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    request = await approve_change_request(session, user, request_id)
    await session.commit()
    return await serialize_change_request(session, request)


@router.post("/{request_id}/reject", summary="Reject or stop a footage change (owner)")
async def reject_footage_change(
    request_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    request = await reject_change_request(session, user, request_id)
    await session.commit()
    return await serialize_change_request(session, request)
