"""Federated DP calibration API endpoints (F4.15)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.federated.dp_fedavg import DPFedAvgCoordinator, SiteGradientUpdate
from sentinel.models.fleet import DPFederatedRound
from sentinel.models.user import User
from sentinel.patterns import catalog

router = APIRouter(prefix="/api/federated", tags=["federated"])

# Per-tenant isolated DP privacy budget coordinators
_tenant_coordinators: dict[int, DPFedAvgCoordinator] = {}


def _get_coordinator(tenant_id: int) -> DPFedAvgCoordinator:
    coord = _tenant_coordinators.get(tenant_id)
    if coord is None:
        coord = DPFedAvgCoordinator(max_epsilon_budget=16.0)
        _tenant_coordinators[tenant_id] = coord
    return coord


class SiteUpdateIn(BaseModel):
    site_id: str = Field(..., min_length=1, max_length=64)
    delta: dict[str, float]


class FederatedRoundCreate(BaseModel):
    pattern: str = Field(..., min_length=1, max_length=64)
    model_id: str = Field(catalog.MODEL_ID, max_length=64)
    scorer_version: str = Field(catalog.SCORER_VERSION, max_length=64)
    updates: list[SiteUpdateIn] = Field(..., min_length=1, max_length=128)


@router.post("/rounds", status_code=status.HTTP_201_CREATED)
async def create_federated_round(
    body: FederatedRoundCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_write_access(user)
    coord = _get_coordinator(user.tenant_id)
    try:
        res = coord.aggregate_round(
            pattern=body.pattern,
            model_id=body.model_id,
            scorer_version=body.scorer_version,
            updates=[SiteGradientUpdate(site_id=u.site_id, delta=u.delta) for u in body.updates],
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=429, detail=str(exc)) from exc

    row = DPFederatedRound(
        tenant_id=user.tenant_id,
        model_id=res.model_id,
        scorer_version=res.scorer_version,
        pattern=res.pattern,
        quorum_count=res.quorum_count,
        epsilon_spent=res.epsilon_spent,
        delta_target=res.delta_target,
        aggregated_payload_json=res.aggregated_delta,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "pattern": row.pattern,
        "quorum_count": row.quorum_count,
        "epsilon_spent": row.epsilon_spent,
        "remaining_epsilon": coord.remaining_epsilon,
        "delta_target": row.delta_target,
        "aggregated_delta": row.aggregated_payload_json,
    }


@router.get("/rounds")
async def list_federated_rounds(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(DPFederatedRound)
            .where(DPFederatedRound.tenant_id == user.tenant_id)
            .order_by(DPFederatedRound.id.desc())
            .limit(50)
        )
    ).scalars().all()
    coord = _get_coordinator(user.tenant_id)
    return {
        "remaining_epsilon": coord.remaining_epsilon,
        "rounds": [
            {
                "id": r.id,
                "pattern": r.pattern,
                "model_id": r.model_id,
                "quorum_count": r.quorum_count,
                "epsilon_spent": r.epsilon_spent,
                "delta_target": r.delta_target,
                "aggregated_delta": r.aggregated_payload_json,
            }
            for r in rows
        ],
    }
