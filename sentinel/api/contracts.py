"""Shared API operation result and durable job contracts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.outbox import DurableJob

OperationStatus = Literal[
    "queued",
    "running",
    "completed",
    "partial",
    "unavailable",
    "failed",
    "signed_only_not_probed",
]


class OperationResult(BaseModel):
    """Canonical result envelope for long-running, external, or privacy-sensitive operations."""

    status: OperationStatus
    message: str = ""
    job_id: int | None = None
    resource_type: str | None = None
    resource_id: str | None = None
    verified: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class DurableJobResponse(BaseModel):
    """Serialized representation of a persisted ``DurableJob`` record."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    tenant_id: int
    job_type: str
    resource_type: str
    resource_id: str
    status: OperationStatus
    attempts: int
    max_attempts: int
    next_attempt_at: datetime | None = None
    last_error: str | None = None
    result: dict[str, Any] | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None

    @classmethod
    def from_orm_job(cls, job: Any) -> DurableJobResponse:
        """Build a ``DurableJobResponse`` from a ``DurableJob`` ORM instance."""
        parsed_result: dict[str, Any] | None = None
        raw_result = getattr(job, "result_json", None)
        if raw_result:
            try:
                loaded = json.loads(raw_result)
                parsed_result = loaded if isinstance(loaded, dict) else {"value": loaded}
            except (TypeError, ValueError):
                parsed_result = {"raw": str(raw_result)}

        return cls(
            id=int(job.id),
            tenant_id=int(job.tenant_id),
            job_type=str(job.job_type),
            resource_type=str(job.resource_type),
            resource_id=str(job.resource_id),
            status=job.status,
            attempts=int(job.attempts),
            max_attempts=int(job.max_attempts),
            next_attempt_at=job.next_attempt_at,
            last_error=job.last_error,
            result=parsed_result,
            created_at=job.created_at,
            updated_at=job.updated_at,
            completed_at=job.completed_at,
        )


class DurableJobListResponse(BaseModel):
    """Paginated response envelope for ``GET /api/system/jobs``."""

    total: int
    limit: int
    offset: int
    jobs: list[DurableJobResponse]


async def record_durable_job_transition(
    db: AsyncSession,
    *,
    tenant_id: int,
    job_type: str,
    resource_id: str,
    status: OperationStatus,
    detail: dict[str, Any] | str | None = None,
    resource_type: str = "",
    payload: dict[str, Any] | None = None,
    last_error: str | None = None,
    job: DurableJob | None = None,
    max_attempts: int = 5,
    increment_attempts: bool = False,
) -> DurableJob:
    """Create or transition a persisted ``DurableJob`` record in ``outbox_jobs``.

    Flushes changes to the active SQLAlchemy session so ``job.id`` is populated
    while leaving transaction commit ownership with the caller.
    """
    now = datetime.now(timezone.utc)
    target = job
    if target is None:
        stmt = (
            select(DurableJob)
            .where(
                DurableJob.tenant_id == int(tenant_id),
                DurableJob.job_type == str(job_type),
                DurableJob.resource_id == str(resource_id),
            )
            .order_by(DurableJob.id.desc())
            .limit(1)
        )
        target = (await db.execute(stmt)).scalar_one_or_none()

    if target is None:
        initial_attempts = (
            1
            if (
                increment_attempts
                or status in {"running", "completed", "failed", "partial"}
            )
            else 0
        )
        target = DurableJob(
            tenant_id=int(tenant_id),
            job_type=str(job_type)[:64],
            resource_type=str(resource_type)[:64],
            resource_id=str(resource_id)[:128],
            status=status,
            attempts=initial_attempts,
            max_attempts=max(1, int(max_attempts)),
            payload_json=json.dumps(payload or {}, sort_keys=True, default=str),
            created_at=now,
            updated_at=now,
        )
        db.add(target)
    else:
        target.status = status
        if resource_type and not target.resource_type:
            target.resource_type = str(resource_type)[:64]
        if payload is not None:
            target.payload_json = json.dumps(payload, sort_keys=True, default=str)
        if increment_attempts:
            target.attempts = int(target.attempts or 0) + 1
        target.updated_at = now

    if detail is not None:
        if isinstance(detail, dict):
            target.result_json = json.dumps(detail, sort_keys=True, default=str)
        else:
            target.result_json = json.dumps({"message": str(detail)}, sort_keys=True)

    if status == "failed":
        error_text = last_error
        if error_text is None:
            if isinstance(detail, str):
                error_text = detail
            elif isinstance(detail, dict):
                error_text = str(
                    detail.get("error") or detail.get("message") or detail.get("code") or ""
                )
        target.last_error = str(error_text)[:1000] if error_text else None
        target.completed_at = None
    elif status in {"completed", "partial"}:
        target.last_error = None
        target.completed_at = now
    else:
        if last_error is not None:
            target.last_error = str(last_error)[:1000]
        if status in {"queued", "running"}:
            target.completed_at = None

    await db.flush()
    return target
