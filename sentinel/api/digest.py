"""Daily digest API — preview and trigger digest reports."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.models.user import User
from sentinel.services.digest import format_digest_html, format_digest_text, generate_digest

router = APIRouter(prefix="/api/digest", tags=["digest"])


@router.get("")
async def get_digest(
    hours: int = Query(24, ge=1, le=168, description="Hours to look back (max 7 days)"),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    """Generate and return a digest summary for the current tenant."""
    return await generate_digest(user.tenant_id, session, hours=hours)


@router.get("/preview/text")
async def preview_digest_text(
    hours: int = Query(24, ge=1, le=168),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, str]:
    """Preview the text version of the daily digest."""
    digest = await generate_digest(user.tenant_id, session, hours=hours)
    return {"text": format_digest_text(digest)}


@router.get("/preview/html")
async def preview_digest_html(
    hours: int = Query(24, ge=1, le=168),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, str]:
    """Preview the HTML version of the daily digest."""
    digest = await generate_digest(user.tenant_id, session, hours=hours)
    return {"html": format_digest_html(digest)}
