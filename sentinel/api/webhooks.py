"""Webhook CRUD API — manage external HTTP callback destinations for alert events."""

from __future__ import annotations

import logging
import secrets
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session, require_write_access
from sentinel.middleware.rate_limit import enforce_rate_limit
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.utils.audit import log_audit
from sentinel.utils.network import (
    UnsafeURL,
    redact_url_credentials,
    validate_webhook_url_syntax,
)
from sentinel.utils.security import encrypt_value, get_device_key
from sentinel.utils.tenant_scope import get_tenant_entity, tenant_select
from sentinel.notifications.webhook import (
    allow_http_webhooks,
    deliver_webhook_attempt,
    sign_payload as sign_payload,
)

logger = logging.getLogger("sentinel.api.webhooks")

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

VALID_EVENTS = {
    "alert.created",
    "alert.updated",
    "incident.created",
    "incident.closed",
}


class WebhookCreate(BaseModel):
    url: str = Field(min_length=8, max_length=1000)
    events: list[str] = Field(max_length=4)
    secret: str | None = Field(default=None, min_length=8, max_length=255)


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


@router.get("", response_model=list[WebhookResponse])
async def list_webhooks(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """List all webhooks for the current tenant."""
    result = await session.execute(
        tenant_select(Webhook, user.tenant_id)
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

    try:
        validate_webhook_url_syntax(body.url, allow_http=allow_http_webhooks())
    except UnsafeURL as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    bind = session.bind
    if bind is not None and bind.dialect.name != "sqlite":
        await session.execute(
            select(Tenant.id).where(Tenant.id == user.tenant_id).with_for_update()
        )
    count_result = await session.execute(
        select(func.count(Webhook.id)).where(
            Webhook.tenant_id == user.tenant_id
        )
    )
    if (count_result.scalar() or 0) >= 10:
        raise HTTPException(
            status_code=409,
            detail="A tenant may configure at most 10 webhooks",
        )

    # Generate a secret if not provided
    secret = body.secret or secrets.token_hex(32)

    webhook = Webhook(
        tenant_id=user.tenant_id,
        url=body.url,
        events=body.events,
        secret=encrypt_value(secret, get_device_key()),
    )
    session.add(webhook)
    await session.flush()
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="webhook.create",
        resource_type="webhook",
        resource_id=str(webhook.id),
        details={
            "url": redact_url_credentials(body.url),
            "events": list(body.events),
        },
    )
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

    webhook = await get_tenant_entity(session, Webhook, webhook_id, user.tenant_id)
    if webhook is None:
        raise HTTPException(status_code=404, detail="Webhook not found")

    await log_audit(
        session,
        user.tenant_id,
        user.id,
        action="webhook.delete",
        resource_type="webhook",
        resource_id=str(webhook_id),
        details={"url": redact_url_credentials(webhook.url)},
    )
    await session.delete(webhook)
    await session.commit()


@router.post("/{webhook_id}/test")
async def test_webhook(
    webhook_id: int,
    request: Request,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Send a test payload to a webhook endpoint."""
    require_write_access(user)
    await enforce_rate_limit(
        request,
        identity=f"tenant:{user.tenant_id}:user:{user.id}",
        group_override="webhooks:test",
        limit_override=(10, 60),
    )

    webhook = await get_tenant_entity(session, Webhook, webhook_id, user.tenant_id)
    if webhook is None:
        raise HTTPException(status_code=404, detail="Webhook not found")

    target_id = webhook.id
    session.expunge(webhook)
    await session.rollback()

    delivery_id = str(uuid.uuid4())
    event = "webhook.test"
    success, status_code, error = await deliver_webhook_attempt(
        webhook,
        event=event,
        data={
            "message": "This is a test webhook delivery from Sentinel.",
            "webhook_id": target_id,
        },
        delivery_id=delivery_id,
    )
    return {
        "success": success,
        "status_code": status_code,
        "error": error,
        "delivery_id": delivery_id,
    }


async def deliver_webhook(
    session: AsyncSession,
    tenant_id: int,
    event: str,
    data: dict,
    delivery_id: str | None = None,
) -> None:
    """Deliver a webhook payload to all matching active webhooks for a tenant.

    Called from the alert/incident processing pipeline.
    """
    result = await session.execute(
        tenant_select(Webhook, tenant_id, Webhook.active.is_(True))
    )
    webhooks = result.scalars().all()

    delivery_id = delivery_id or str(uuid.uuid4())

    for webhook in webhooks:
        if event not in (webhook.events or []):
            continue

        success, status_code, error = await deliver_webhook_attempt(
            webhook,
            event=event,
            data=data,
            delivery_id=delivery_id,
        )
        webhook.failure_count = 0 if success else webhook.failure_count + 1
        webhook.last_triggered_at = datetime.now(timezone.utc)
        if not success:
            logger.warning(
                "Webhook %s delivery failed (%s, status=%s)",
                webhook.id,
                error,
                status_code,
            )
        if webhook.failure_count >= 10:
            webhook.active = False
            logger.error(
                "Webhook %s disabled after %s failures",
                webhook.id,
                webhook.failure_count,
            )

    await session.commit()
