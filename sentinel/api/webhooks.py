"""Webhook CRUD API — manage external HTTP callback destinations for alert events."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.models.user import User
from sentinel.models.webhook import Webhook

logger = logging.getLogger("sentinel.api.webhooks")

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

VALID_EVENTS = {
    "alert.created",
    "alert.updated",
    "incident.created",
    "incident.closed",
}


class WebhookCreate(BaseModel):
    url: str
    events: list[str]
    secret: str | None = None


class WebhookResponse(BaseModel):
    id: int
    url: str
    events: list[str]
    active: bool
    failure_count: int
    last_triggered_at: str | None
    created_at: str

    model_config = ConfigDict(from_attributes=True)


def _to_response(wh: Webhook) -> dict:
    return {
        "id": wh.id,
        "url": wh.url,
        "events": wh.events or [],
        "active": wh.active,
        "failure_count": wh.failure_count,
        "last_triggered_at": wh.last_triggered_at.isoformat() if wh.last_triggered_at else None,
        "created_at": wh.created_at.isoformat() if wh.created_at else "",
    }


def sign_payload(payload: bytes, secret: str) -> str:
    """Generate HMAC-SHA256 signature for a webhook payload."""
    return hmac.new(
        secret.encode(), payload, hashlib.sha256
    ).hexdigest()


@router.get("", response_model=list[WebhookResponse])
async def list_webhooks(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """List all webhooks for the current tenant."""
    result = await session.execute(
        select(Webhook)
        .where(Webhook.tenant_id == user.tenant_id)
        .order_by(Webhook.created_at.desc())
    )
    return [_to_response(wh) for wh in result.scalars().all()]


@router.post("", response_model=WebhookResponse, status_code=status.HTTP_201_CREATED)
async def create_webhook(
    body: WebhookCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Create a new webhook endpoint."""
    require_write_access(user)

    # Validate events
    invalid = set(body.events) - VALID_EVENTS
    if invalid:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid events: {', '.join(sorted(invalid))}. "
            f"Valid events: {', '.join(sorted(VALID_EVENTS))}",
        )

    if not body.events:
        raise HTTPException(status_code=400, detail="At least one event is required")

    if not body.url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="URL must start with http:// or https://")

    # Generate a secret if not provided
    secret = body.secret or secrets.token_hex(32)

    webhook = Webhook(
        tenant_id=user.tenant_id,
        url=body.url,
        events=body.events,
        secret=secret,
    )
    session.add(webhook)
    await session.commit()
    await session.refresh(webhook)
    return _to_response(webhook)


@router.delete("/{webhook_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_webhook(
    webhook_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Delete a webhook."""
    require_write_access(user)

    result = await session.execute(
        select(Webhook).where(
            Webhook.id == webhook_id,
            Webhook.tenant_id == user.tenant_id,
        )
    )
    webhook = result.scalar_one_or_none()
    if webhook is None:
        raise HTTPException(status_code=404, detail="Webhook not found")

    await session.delete(webhook)
    await session.commit()


@router.post("/{webhook_id}/test")
async def test_webhook(
    webhook_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Send a test payload to a webhook endpoint."""
    require_write_access(user)

    result = await session.execute(
        select(Webhook).where(
            Webhook.id == webhook_id,
            Webhook.tenant_id == user.tenant_id,
        )
    )
    webhook = result.scalar_one_or_none()
    if webhook is None:
        raise HTTPException(status_code=404, detail="Webhook not found")

    delivery_id = str(uuid.uuid4())
    event = "webhook.test"
    payload = json.dumps({
        "event": event,
        "delivery_id": delivery_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": {
            "message": "This is a test webhook delivery from Sentinel.",
            "webhook_id": webhook.id,
        },
    }).encode()

    signature = sign_payload(payload, webhook.secret)
    headers = {
        "Content-Type": "application/json",
        "X-Sentinel-Signature": signature,
        "X-Sentinel-Event": event,
        "X-Sentinel-Delivery": delivery_id,
    }

    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(webhook.url, content=payload, headers=headers)
        return {
            "success": resp.status_code < 400,
            "status_code": resp.status_code,
            "delivery_id": delivery_id,
        }
    except httpx.HTTPError as exc:
        logger.warning(f"Webhook test failed for {webhook.url}: {exc}")
        return {
            "success": False,
            "error": str(exc),
            "delivery_id": delivery_id,
        }


async def deliver_webhook(
    session: AsyncSession,
    tenant_id: int,
    event: str,
    data: dict,
) -> None:
    """Deliver a webhook payload to all matching active webhooks for a tenant.

    Called from the alert/incident processing pipeline.
    """
    result = await session.execute(
        select(Webhook).where(
            Webhook.tenant_id == tenant_id,
            Webhook.active == True,  # noqa: E712
        )
    )
    webhooks = result.scalars().all()

    delivery_id = str(uuid.uuid4())
    payload = json.dumps({
        "event": event,
        "delivery_id": delivery_id,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "data": data,
    }).encode()

    for webhook in webhooks:
        if event not in (webhook.events or []):
            continue

        signature = sign_payload(payload, webhook.secret)
        headers = {
            "Content-Type": "application/json",
            "X-Sentinel-Signature": signature,
            "X-Sentinel-Event": event,
            "X-Sentinel-Delivery": delivery_id,
        }

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(webhook.url, content=payload, headers=headers)

            if resp.status_code >= 400:
                webhook.failure_count += 1
                logger.warning(
                    f"Webhook {webhook.id} delivery failed: HTTP {resp.status_code}"
                )
            else:
                webhook.failure_count = 0

            webhook.last_triggered_at = datetime.now(timezone.utc)

            # Disable webhooks with too many consecutive failures
            if webhook.failure_count >= 10:
                webhook.active = False
                logger.error(
                    f"Webhook {webhook.id} disabled after {webhook.failure_count} failures"
                )

        except httpx.HTTPError as exc:
            webhook.failure_count += 1
            webhook.last_triggered_at = datetime.now(timezone.utc)
            logger.warning(f"Webhook {webhook.id} delivery error: {exc}")

            if webhook.failure_count >= 10:
                webhook.active = False
                logger.error(
                    f"Webhook {webhook.id} disabled after {webhook.failure_count} failures"
                )

    await session.commit()
