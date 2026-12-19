"""Apply approved database-only changes immediately in the API process."""

from __future__ import annotations

from fastapi import HTTPException, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import load_config
from sentinel.footage.changes import (
    ACTIONS,
    APPROVED,
    EXECUTED,
    EXECUTED_PENDING_FINALIZATION,
    change_request_response,
)
from sentinel.footage.policy import as_utc, utcnow
from sentinel.models.footage_change import FootageChangeRequest


async def run_inline_if_ready(session: AsyncSession, request: FootageChangeRequest) -> bool:
    """Execute an approved inline action now. Returns True if it ran."""
    from sentinel.footage.executor import execute_approved_request

    spec = ACTIONS.get(request.action)
    now = utcnow()
    if (
        spec is None
        or not spec.inline
        or request.status != APPROVED
        or request.execute_after is None
        or as_utc(request.execute_after) > now
    ):
        return False
    await execute_approved_request(session, request, load_config(), now)
    await session.refresh(request)
    return True


async def respond_after_approval(
    session: AsyncSession, request: FootageChangeRequest
) -> Response:
    """Send the original endpoint's result if the change was applied now,
    otherwise a 202 describing the pending or scheduled change request."""
    if await run_inline_if_ready(session, request):
        if request.status == EXECUTED_PENDING_FINALIZATION:
            return await change_request_response(session, request)
        if request.status != EXECUTED:
            error_status = (request.result or {}).get("error_status") or status.HTTP_409_CONFLICT
            raise HTTPException(
                status_code=int(error_status),
                detail=request.failure_reason or "The change could not be applied",
            )
        result = request.result or {}
        code = int(result.get("status_code", 200))
        if code == 204:
            return Response(status_code=204)
        return JSONResponse(status_code=code, content=result.get("response"))
    return await change_request_response(session, request)
