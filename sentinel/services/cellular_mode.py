"""Low-Bandwidth Cellular Mode manager for remote solar / 4G edge nodes."""

from __future__ import annotations

import datetime
import logging
from typing import Any

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = None
    np = None

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.cellular import CellularModeConfig

logger = logging.getLogger("sentinel.services.cellular_mode")


class CellularModeManager:
    """Manages metadata-first transmission, bandwidth quotas, and deferred clip offloading."""

    @staticmethod
    def generate_micro_thumbnail(
        image: Any,
        max_dim: int = 160,
        quality: int = 60,
    ) -> bytes:
        """
        Compress a video frame into an ultra-low-bandwidth JPEG micro-thumbnail (typically 2-4 KB).
        """
        if cv2 is None or image is None or (hasattr(image, "size") and image.size == 0):
            return b""

        h, w = image.shape[:2]
        if max(h, w) > max_dim:
            scale = max_dim / float(max(h, w))
            new_w, new_h = int(w * scale), int(h * scale)
            resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)
        else:
            resized = image

        encode_param = [int(cv2.IMWRITE_JPEG_QUALITY), max(10, min(100, quality))]
        success, enc = cv2.imencode(".jpg", resized, encode_param)
        if not success:
            return b""
        return enc.tobytes()

    @staticmethod
    def is_in_sync_window(
        config: CellularModeConfig,
        now: datetime.datetime | None = None,
    ) -> bool:
        """
        Determine if the current UTC time falls within the configured off-peak sync window.
        Supports windows spanning midnight (e.g. 23 to 5).
        """
        if now is None:
            now = datetime.datetime.now(datetime.timezone.utc)

        current_hour = now.hour
        start = config.sync_window_start_hour_utc
        end = config.sync_window_end_hour_utc

        if start <= end:
            return start <= current_hour < end
        else:
            # Spanning midnight (e.g. 22:00 -> 04:00)
            return current_hour >= start or current_hour < end

    @staticmethod
    def is_quota_exceeded(config: CellularModeConfig) -> bool:
        """Check if monthly bandwidth usage has hit or exceeded the quota limit."""
        if not config.is_enabled:
            return False
        return config.bytes_used_current_month >= config.monthly_quota_bytes

    @staticmethod
    async def track_egress_bytes(
        db: AsyncSession,
        tenant_id: int,
        byte_count: int,
    ) -> int:
        """Atomically record outgoing cellular bytes for bandwidth quota accounting."""
        if isinstance(byte_count, bool) or not isinstance(byte_count, int) or byte_count < 0:
            raise ValueError("byte_count must be a non-negative integer")
        result = await db.execute(
            update(CellularModeConfig)
            .where(CellularModeConfig.tenant_id == tenant_id)
            .values(
                bytes_used_current_month=CellularModeConfig.bytes_used_current_month
                + byte_count
            )
            .returning(CellularModeConfig.bytes_used_current_month)
        )
        updated = result.scalar_one_or_none()
        if updated is not None:
            await db.commit()
            return int(updated)

        cfg = CellularModeConfig(
            tenant_id=tenant_id, bytes_used_current_month=byte_count
        )
        db.add(cfg)
        try:
            await db.commit()
            return int(cfg.bytes_used_current_month)
        except IntegrityError:
            await db.rollback()
            retry_result = await db.execute(
                update(CellularModeConfig)
                .where(CellularModeConfig.tenant_id == tenant_id)
                .values(
                    bytes_used_current_month=CellularModeConfig.bytes_used_current_month
                    + byte_count
                )
                .returning(CellularModeConfig.bytes_used_current_month)
            )
            retried = retry_result.scalar_one()
            await db.commit()
            return int(retried)

    @staticmethod
    def calculate_efficiency(
        monthly_bytes_used: int,
        total_events_processed: int,
        avg_raw_clip_mb: float = 12.0,
    ) -> dict[str, Any]:
        """
        Compute bandwidth savings achieved by metadata-first operation vs raw continuous streaming.
        """
        theoretical_raw_bytes = int(total_events_processed * avg_raw_clip_mb * 1024 * 1024)
        bytes_saved = max(0, theoretical_raw_bytes - monthly_bytes_used)
        reduction_ratio = (
            (bytes_saved / float(theoretical_raw_bytes) * 100.0)
            if theoretical_raw_bytes > 0
            else 0.0
        )

        return {
            "monthly_bytes_used": monthly_bytes_used,
            "monthly_bytes_used_formatted": f"{monthly_bytes_used / (1024 * 1024):.2f} MB",
            "theoretical_raw_bytes": theoretical_raw_bytes,
            "theoretical_raw_formatted": f"{theoretical_raw_bytes / (1024 * 1024 * 1024):.2f} GB",
            "bytes_saved": bytes_saved,
            "bytes_saved_formatted": f"{bytes_saved / (1024 * 1024 * 1024):.2f} GB",
            "bandwidth_reduction_pct": round(reduction_ratio, 2),
        }


global_cellular_manager = CellularModeManager()
