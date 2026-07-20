"""Request ID middleware — assigns a unique UUID to every request.

- Generates a UUID4 request ID for each incoming request
- Stores it in request.state.request_id for use in logging and error tracking
- Adds X-Request-ID header to the response for client-side correlation
- If the client sends an X-Request-ID header, it is honored (for tracing across services)
"""

from __future__ import annotations

import uuid
import re

from fastapi import Request
from fastapi.responses import Response
from starlette.middleware.base import BaseHTTPMiddleware


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Assigns a unique request ID to every request and propagates it."""

    async def dispatch(self, request: Request, call_next) -> Response:
        # Honor client-provided request ID if present, otherwise generate one
        request_id = request.headers.get("X-Request-ID", "")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", request_id):
            request_id = str(uuid.uuid4())

        # Store in request state so handlers and loggers can access it
        request.state.request_id = request_id

        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response
