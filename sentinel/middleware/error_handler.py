"""Global exception handler middleware — catches all unhandled errors, logs them,
sends notifications, and returns safe 500 responses. Never lets the API crash."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("sentinel.error_handler")


class GlobalErrorHandler(BaseHTTPMiddleware):
    """Catches all unhandled exceptions and returns a safe JSON response.

    - Logs full stack trace
    - Returns generic 500 response (never exposes internal details to client)
    """

    async def dispatch(self, request: Request, call_next):
        try:
            response = await call_next(request)
            return response
        except Exception as exc:
            request_id = getattr(request.state, "request_id", None)
            error_context = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "request_id": request_id,
                "method": request.method,
                "path": str(request.url.path),
                "client_ip": request.client.host if request.client else "unknown",
                "error_type": type(exc).__name__,
            }

            logger.error(
                "Unhandled %s on %s %s (request_id=%s)",
                type(exc).__name__,
                request.method,
                request.url.path[:500],
                request_id,
                exc_info=True,
                extra=error_context,
            )

            # Return safe 500 response
            response_content = {
                "detail": "An internal error occurred.",
                "error_id": request_id or error_context["timestamp"],
            }
            if request_id:
                response_content["request_id"] = request_id
            return JSONResponse(
                status_code=500,
                content=response_content,
            )
