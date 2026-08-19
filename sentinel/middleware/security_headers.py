"""Security headers middleware — adds defensive HTTP headers to every response.

Headers applied:
  - X-Content-Type-Options: nosniff — prevents MIME type sniffing
  - X-Frame-Options: DENY — prevents clickjacking via iframes
  - Strict-Transport-Security — enforces HTTPS for 1 year with subdomains
  - X-XSS-Protection: 1; mode=block — legacy XSS filter (still useful for older browsers)
  - Referrer-Policy: strict-origin-when-cross-origin — limits referrer leakage
  - Permissions-Policy — restricts browser feature access
"""

from __future__ import annotations

from fastapi import Request
from fastapi.responses import Response
from starlette.middleware.base import BaseHTTPMiddleware


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Adds security headers to all responses."""

    async def dispatch(self, request: Request, call_next) -> Response:
        response = await call_next(request)

        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Strict-Transport-Security"] = (
            "max-age=31536000; includeSubDomains"
        )
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
            "font-src 'self' data: https://fonts.gstatic.com; "
            "img-src 'self' data: blob:; connect-src 'self' ws: wss:; "
            "media-src 'self' blob:; object-src 'none'; base-uri 'self'; "
            "form-action 'self'; frame-ancestors 'none'"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = (
            "camera=(self), microphone=(), geolocation=()"
        )

        return response
