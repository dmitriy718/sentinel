"""Database models."""

from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.auth_session import AuthSession
from sentinel.models.audit import AuditLog
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.face import FaceRecognitionLog, KnownFace
from sentinel.models.heatmap import HeatmapData
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.plate_read import PlateRead, VehicleOfInterest
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone

__all__ = [
    "Alert",
    "AlertClip",
    "AlertNotification",
    "AuditLog",
    "AuthSession",
    "Base",
    "Camera",
    "CameraProfile",
    "FaceRecognitionLog",
    "FrameEmbedding",
    "HeatmapData",
    "HotkeyBinding",
    "Incident",
    "IncidentAlert",
    "KnownFace",
    "PlateRead",
    "ProfileSchedule",
    "Tenant",
    "User",
    "VehicleOfInterest",
    "Webhook",
    "WebhookDelivery",
    "Zone",
    "get_engine",
    "get_session",
]
