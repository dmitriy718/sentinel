"""Shared API operation result and durable job contracts."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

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
