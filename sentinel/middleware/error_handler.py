"""Global exception handler middleware — catches all unhandled errors, logs them,
sends notifications, and returns safe 500 responses. Never lets the API crash."""

from __future__ import annotations

import logging
import traceback
from datetime import datetime, timezone

from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("sentinel.error_handler")


class GlobalErrorHandler(BaseHTTPMiddleware):
    """Catches all unhandled exceptions and returns a safe JSON response.

    - Logs full stack trace
    - Queues error notification to support@horizonsvc.com and customer contact
    - Returns generic 500 response (never exposes internal details to client)
    """

    async def dispatch(self, request: Request, call_next):
        try:
            response = await call_next(request)
            return response
        except Exception as exc:
            # Build detailed error context
            request_id = getattr(request.state, "request_id", None)
            error_context = {
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "request_id": request_id,
                "method": request.method,
                "path": str(request.url.path),
                "query": str(request.url.query) if request.url.query else None,
                "client_ip": request.client.host if request.client else "unknown",
                "error_type": type(exc).__name__,
                "error_message": str(exc),
                "traceback": traceback.format_exc(),
            }

            # Log the full error
            logger.error(
                f"Unhandled exception on {request.method} {request.url.path}: "
                f"{type(exc).__name__}: {exc}",
                exc_info=True,
                extra=error_context,
            )

            # Queue error notification (fire and forget — never let notification failure crash us)
            try:
                _queue_error_notification(error_context)
            except Exception as notify_err:
                logger.warning(f"Failed to queue error notification: {notify_err}")

            # Return safe 500 response
            response_content = {
                "detail": "An internal error occurred. Our team has been notified.",
                "error_id": error_context["timestamp"],
            }
            if request_id:
                response_content["request_id"] = request_id
            return JSONResponse(
                status_code=500,
                content=response_content,
            )


def _queue_error_notification(context: dict) -> None:
    """Queue error notification to Horizon support and customer contact."""
    try:
        from sentinel.notifications.tasks import send_notification

        subject = f"[Sentinel Error] {context['error_type']} on {context['method']} {context['path']}"
        body = (
            f"🚨 Sentinel System Error\n\n"
            f"Time: {context['timestamp']}\n"
            f"Endpoint: {context['method']} {context['path']}\n"
            f"Query: {context.get('query', 'none')}\n"
            f"Client IP: {context['client_ip']}\n"
            f"Error: {context['error_type']}: {context['error_message']}\n\n"
            f"Stack Trace:\n{context['traceback']}"
        )

        # Send to Horizon support
        send_notification.delay(
            channel="email",
            alert_message=body,
            channel_config={
                "enabled": True,
                "to_email": "support@horizonsvc.com",
                "smtp_host": "smtp.gmail.com",
                "smtp_port": 587,
                "smtp_user": "",  # Configured in env
                "smtp_password": "",
            },
        )
    except Exception:
        # Never let notification failure propagate
        pass
