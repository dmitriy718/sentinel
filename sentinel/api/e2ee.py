"""Zero-knowledge E2EE wrapped key envelope storage endpoints (F4.16)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.fleet import E2EEKeyEnvelope
from sentinel.models.user import User
from sentinel.security.e2ee_relay import validate_zero_custody_envelope

router = APIRouter(prefix="/api/e2ee", tags=["e2ee"])

_MAX_WRAPPED_ENVELOPE_BYTES = 64 * 1024
_MAX_ENVELOPES_PER_USER = 50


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
        encoded = json.dumps(
            body.wrapped_envelope, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail="wrapped_envelope must be valid JSON"
        ) from exc
    if len(encoded) > _MAX_WRAPPED_ENVELOPE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=f"wrapped_envelope must not exceed {_MAX_WRAPPED_ENVELOPE_BYTES} bytes",
        )
    try:
        validate_zero_custody_envelope(body.wrapped_envelope)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    bind = session.bind
    if bind is not None and bind.dialect.name != "sqlite":
        await session.execute(
            select(User.id).where(User.id == user.id).with_for_update()
        )
    existing_count = int(
        (
            await session.scalar(
                select(func.count(E2EEKeyEnvelope.id)).where(
                    E2EEKeyEnvelope.tenant_id == user.tenant_id,
                    E2EEKeyEnvelope.user_id == user.id,
                )
            )
        )
        or 0
    )
    if existing_count >= _MAX_ENVELOPES_PER_USER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Maximum of {_MAX_ENVELOPES_PER_USER} E2EE envelopes per user reached",
        )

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
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    rows = (
        await session.execute(
            select(E2EEKeyEnvelope)
            .where(
                E2EEKeyEnvelope.tenant_id == user.tenant_id,
                E2EEKeyEnvelope.user_id == user.id,
            )
            .order_by(E2EEKeyEnvelope.id.desc())
            .limit(limit)
            .offset(offset)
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
