"""Security headers middleware — adds defensive HTTP headers to every response.

Headers applied:
  - X-Content-Type-Options: nosniff — prevents MIME type sniffing
  - X-Frame-Options: DENY — prevents clickjacking via iframes
  - Strict-Transport-Security — enforces HTTPS for 1 year with subdomains
  - Content-Security-Policy — strictly self-hosted fonts/styles and same-origin connect-src
  - Referrer-Policy: no-referrer — prevents referrer leakage
  - Permissions-Policy — restricts browser feature access
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import Response
from starlette.middleware.base import BaseHTTPMiddleware

DEFAULT_CSP = (
    "default-src 'self'; script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "font-src 'self' data:; "
    "img-src 'self' data: blob:; connect-src 'self'; "
    "media-src 'self' blob:; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'none'"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds security headers to all responses."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = DEFAULT_CSP
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = (
            "camera=(self), microphone=(), geolocation=()"
        )

        return response
