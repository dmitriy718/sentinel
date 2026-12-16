"""Public marketing lead-capture endpoints (/api/contact & /api/demo-requests)."""

from __future__ import annotations

import asyncio
from collections import deque
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import secrets
import threading
from typing import Any

from fastapi import APIRouter, Depends, Request, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_db_session
from sentinel.config import load_config
from sentinel.middleware.rate_limit import auth_limiter
from sentinel.models.tenant import Tenant
from sentinel.utils.audit import log_audit

logger = logging.getLogger("sentinel.api.marketing_leads")

router = APIRouter(prefix="/api", tags=["marketing"])

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EMAIL_RE = re.compile(r"^[^@\s\r\n]{1,128}@[^@\s\r\n]+\.[^@\s\r\n]{2,63}$")
_MAX_LEADS_JSONL_BYTES = 10 * 1024 * 1024
_lead_lock = threading.Lock()
_memory_leads_fallback: deque[dict[str, Any]] = deque(maxlen=1000)


def _clean_text(value: str) -> str:
    return _CONTROL_RE.sub("", value).strip()


def _validate_email_addr(value: str) -> str:
    cleaned = _clean_text(value).lower()
    if len(cleaned) > 254 or not _EMAIL_RE.match(cleaned):
        raise ValueError("Enter a valid email address")
    return cleaned


class ContactInquiryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    email: str = Field(..., min_length=3, max_length=254)
    message: str = Field(..., min_length=1, max_length=4000)
    organization: str | None = Field(default=None, max_length=160)
    company: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=40)
    inquiry_type: str | None = Field(default=None, max_length=64)
    subject: str | None = Field(default=None, max_length=200)
    consent_contact: str | bool | None = Field(default=None)
    source: str | None = Field(default=None, max_length=64)

    @field_validator("name", "message")
    @classmethod
    def _validate_required_text(cls, value: str) -> str:
        cleaned = _clean_text(value)
        if not cleaned:
            raise ValueError("Field cannot be blank")
        return cleaned

    @field_validator("organization", "company", "phone", "inquiry_type", "subject", "source")
    @classmethod
    def _validate_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _clean_text(value)
        return cleaned or None

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return _validate_email_addr(value)


class DemoRequestPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    email: str = Field(..., min_length=3, max_length=254)
    business: str | None = Field(default=None, max_length=160)
    company: str | None = Field(default=None, max_length=160)
    organization: str | None = Field(default=None, max_length=160)
    phone: str | None = Field(default=None, max_length=40)
    cameras: str | int | None = Field(default=None)
    camera_count: int | None = Field(default=None, ge=0, le=10000)
    plan: str | None = Field(default=None, max_length=64)
    message: str | None = Field(default=None, max_length=2000)
    notes: str | None = Field(default=None, max_length=2000)
    source: str | None = Field(default=None, max_length=64)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        cleaned = _clean_text(value)
        if not cleaned:
            raise ValueError("Name cannot be blank")
        return cleaned

    @field_validator("business", "company", "organization", "phone", "plan", "message", "notes", "source")
    @classmethod
    def _validate_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = _clean_text(value)
        return cleaned or None

    @field_validator("cameras")
    @classmethod
    def _validate_cameras(cls, value: str | int | None) -> str | None:
        if value is None:
            return None
        cleaned = _clean_text(str(value))
        if len(cleaned) > 32:
            raise ValueError("cameras field exceeds maximum length")
        return cleaned or None

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        return _validate_email_addr(value)


def _persist_lead_sync(record: dict[str, Any]) -> str:
    """Append lead JSONL row with bounded file size; fall back to bounded memory on RO fs."""
    exports_dir = Path(load_config().storage.exports_dir)
    leads_path = exports_dir / "leads.jsonl"
    line = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")

    with _lead_lock:
        try:
            exports_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            if leads_path.exists() and leads_path.stat().st_size + len(line) > _MAX_LEADS_JSONL_BYTES:
                rotated = exports_dir / "leads.jsonl.1"
                os.replace(leads_path, rotated)
            fd = os.open(leads_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "ab") as handle:
                handle.write(line)
            return "jsonl"
        except OSError:
            _memory_leads_fallback.append(record)
            return "memory_fallback"


async def _record_lead(
    db: AsyncSession,
    request: Request,
    *,
    lead_kind: str,
    email: str,
    payload_dict: dict[str, Any],
) -> dict[str, str]:
    lead_id = f"lead_{secrets.token_hex(10)}"
    client_ip = (request.client.host if request.client else "unknown")[:45]
    entry = {
        "id": lead_id,
        "kind": lead_kind,
        "received_at": datetime.now(timezone.utc).isoformat(),
        "ip_address": client_ip,
        **payload_dict,
    }
    storage_backend = await asyncio.to_thread(_persist_lead_sync, entry)
    logger.info(
        "Marketing lead received: id=%s kind=%s backend=%s",
        lead_id,
        lead_kind,
        storage_backend,
    )

    try:
        tenant_id = await db.scalar(select(Tenant.id).order_by(Tenant.id.asc()).limit(1))
        if tenant_id is not None:
            await log_audit(
                db,
                int(tenant_id),
                None,
                action=f"marketing.{lead_kind}",
                resource_type="marketing_lead",
                resource_id=lead_id,
                details={"email": email, "backend": storage_backend},
                ip_address=client_ip,
            )
            await db.commit()
    except Exception:
        await db.rollback()

    return {"status": "received", "id": lead_id}


@router.post("/contact", status_code=status.HTTP_201_CREATED, summary="Capture contact inquiry")
async def submit_contact_inquiry(
    payload: ContactInquiryRequest,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, str]:
    """Rate-limited, schema-validated contact lead capture."""
    await auth_limiter(request)
    return await _record_lead(
        db,
        request,
        lead_kind="contact_inquiry",
        email=payload.email,
        payload_dict=payload.model_dump(exclude_none=True),
    )


@router.post("/demo-requests", status_code=status.HTTP_201_CREATED, summary="Capture demo request")
async def submit_demo_request(
    payload: DemoRequestPayload,
    request: Request,
    db: AsyncSession = Depends(get_db_session),
) -> dict[str, str]:
    """Rate-limited, schema-validated demo request lead capture."""
    await auth_limiter(request)
    return await _record_lead(
        db,
        request,
        lead_kind="demo_request",
        email=payload.email,
        payload_dict=payload.model_dump(exclude_none=True),
    )
