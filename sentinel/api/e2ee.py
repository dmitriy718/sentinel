"""Zero-knowledge E2EE wrapped key envelope storage endpoints (F4.16)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.fleet import E2EEKeyEnvelope
from sentinel.models.user import User
from sentinel.security.e2ee_relay import validate_zero_custody_envelope

router = APIRouter(prefix="/api/e2ee", tags=["e2ee"])


class EnvelopeUploadRequest(BaseModel):
    key_kind: str = Field(..., pattern=r"^(device_backup|shamir_share)$")
    public_key_b64: str = Field(..., min_length=4, max_length=4096)
    wrapped_envelope: dict[str, Any]


@router.post("/envelopes", status_code=status.HTTP_201_CREATED)
async def store_wrapped_envelope(
    body: EnvelopeUploadRequest,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Store opaque client-wrapped key share (zero plaintext server custody)."""
    try:
        validate_zero_custody_envelope(body.wrapped_envelope)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    row = E2EEKeyEnvelope(
        tenant_id=user.tenant_id,
        user_id=user.id,
        key_kind=body.key_kind,
        public_key_b64=body.public_key_b64,
        wrapped_envelope_json=body.wrapped_envelope,
    )
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "key_kind": row.key_kind,
        "key_version": row.key_version,
    }


@router.get("/envelopes")
async def list_my_envelopes(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(E2EEKeyEnvelope).where(
                E2EEKeyEnvelope.tenant_id == user.tenant_id,
                E2EEKeyEnvelope.user_id == user.id,
            )
        )
    ).scalars().all()
    return {
        "envelopes": [
            {
                "id": r.id,
                "key_kind": r.key_kind,
                "public_key_b64": r.public_key_b64,
                "wrapped_envelope": r.wrapped_envelope_json,
                "key_version": r.key_version,
            }
            for r in rows
        ]
    }
