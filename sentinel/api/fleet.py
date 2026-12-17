"""Fleet OTA rollout and canary health API router (F4.17)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_owner
from sentinel.fleet.ota import (
    OTAVerificationError,
    evaluate_canary_rollout,
    verify_ota_manifest,
)
from sentinel.models.fleet import FleetOTABundle
from sentinel.models.user import User

router = APIRouter(prefix="/api/fleet/ota", tags=["fleet"])


class OTABundleCreateRequest(BaseModel):
    manifest: dict[str, Any]
    manifest_sha256: str = Field(..., min_length=64, max_length=64)
    signature_b64: str = Field(..., min_length=8, max_length=8192)


class CanaryReportRequest(BaseModel):
    healthy_nodes: int = Field(..., ge=0)
    total_nodes: int = Field(..., ge=1)
    crash_rate: float = Field(0.0, ge=0.0, le=1.0)


@router.post("/bundles", status_code=status.HTTP_201_CREATED)
async def create_ota_bundle(
    body: OTABundleCreateRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Verify signed OTA bundle + monotonic anti-rollback sequence and stage canary."""
    require_owner(user)
    max_seq_res = await session.scalar(
        select(func.max(FleetOTABundle.ota_sequence)).where(
            FleetOTABundle.tenant_id == user.tenant_id
        )
    )
    current_seq = int(max_seq_res or 0)
    try:
        verify_ota_manifest(
            body.manifest, body.signature_b64, current_sequence=current_seq
        )
    except OTAVerificationError as exc:
        code = 409 if "rollback" in str(exc).lower() else 422
        raise HTTPException(status_code=code, detail=str(exc)) from exc

    row = FleetOTABundle(
        tenant_id=user.tenant_id,
        bundle_id=str(body.manifest["bundle_id"]),
        ota_sequence=int(body.manifest["ota_sequence"]),
        target_version=str(body.manifest["target_version"]),
        manifest_sha256=body.manifest_sha256,
        signature_b64=body.signature_b64,
        status="canary_active",
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "bundle_id": row.bundle_id,
        "ota_sequence": row.ota_sequence,
        "target_version": row.target_version,
        "status": row.status,
    }


@router.post("/bundles/{bundle_id}/canary-report")
async def report_canary_health(
    bundle_id: str,
    body: CanaryReportRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner(user)
    row = (
        await session.execute(
            select(FleetOTABundle).where(
                FleetOTABundle.tenant_id == user.tenant_id,
                FleetOTABundle.bundle_id == bundle_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="OTA bundle not found")

    row.status = evaluate_canary_rollout(
        healthy_nodes=body.healthy_nodes,
        total_nodes=body.total_nodes,
        crash_rate=body.crash_rate,
    )
    await session.commit()
    return {
        "bundle_id": row.bundle_id,
        "ota_sequence": row.ota_sequence,
        "status": row.status,
    }


@router.get("/bundles")
async def list_ota_bundles(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(FleetOTABundle)
            .where(FleetOTABundle.tenant_id == user.tenant_id)
            .order_by(FleetOTABundle.ota_sequence.desc())
        )
    ).scalars().all()
    return {
        "bundles": [
            {
                "id": r.id,
                "bundle_id": r.bundle_id,
                "ota_sequence": r.ota_sequence,
                "target_version": r.target_version,
                "status": r.status,
            }
            for r in rows
        ]
    }
