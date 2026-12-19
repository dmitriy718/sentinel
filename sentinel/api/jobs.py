"""Tenant-scoped durable background jobs inspection API.

Mounted under ``/api/system/jobs`` via :mod:`sentinel.api.system`:

* ``GET /api/system/jobs``          — list durable jobs for the caller's tenant
* ``GET /api/system/jobs/{job_id}`` — inspect a single durable job in the caller's tenant
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.contracts import (
    DurableJobListResponse,
    DurableJobResponse,
    OperationStatus,
)
from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
)
from sentinel.models.outbox import DurableJob
from sentinel.models.user import User
from sentinel.utils.tenant_scope import TenantContext, get_tenant_entity

router = APIRouter(prefix="/jobs", tags=["system"])


@router.get(
    "",
    response_model=DurableJobListResponse,
    summary="List durable background jobs for the current tenant",
)
async def list_durable_jobs(
    status_filter: OperationStatus | None = Query(
        None, alias="status", description="Filter jobs by status"
    ),
    job_type: str | None = Query(
        None, min_length=1, max_length=64, description="Filter jobs by job_type"
    ),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> DurableJobListResponse:
    """List persisted durable job records strictly scoped to the caller's tenant."""
    require_owner_or_admin(current_user)
    ctx = TenantContext.from_user(current_user)

    criteria = []
    if status_filter is not None:
        criteria.append(DurableJob.status == status_filter)
    if job_type is not None:
        criteria.append(DurableJob.job_type == job_type)

    base_stmt = ctx.select(DurableJob, *criteria)
    total_stmt = select(func.count()).select_from(base_stmt.subquery())
    total = int((await db.execute(total_stmt)).scalar_one())

    rows_stmt = (
        base_stmt.order_by(DurableJob.created_at.desc(), DurableJob.id.desc())
        .offset(offset)
        .limit(limit)
    )
    jobs = (await db.execute(rows_stmt)).scalars().all()
    return DurableJobListResponse(
        total=total,
        limit=limit,
        offset=offset,
        jobs=[DurableJobResponse.from_orm_job(job) for job in jobs],
    )


@router.get(
    "/{job_id}",
    response_model=DurableJobResponse,
    summary="Get a single durable background job for the current tenant",
)
async def get_durable_job(
    job_id: int,
    db: AsyncSession = Depends(get_db_session),
    current_user: User = Depends(get_current_user),
) -> DurableJobResponse:
    """Inspect a single durable job strictly scoped to the caller's tenant."""
    require_owner_or_admin(current_user)
    job = await get_tenant_entity(db, DurableJob, job_id, current_user.tenant_id)
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Job not found",
        )
    return DurableJobResponse.from_orm_job(job)
