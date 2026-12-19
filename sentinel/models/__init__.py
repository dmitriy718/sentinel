"""Database models."""

from sentinel.models.acoustic import AcousticConfig, AcousticEventLog
from sentinel.models.alert import Alert, AlertClip, AlertNotification
from sentinel.models.audit import AuditLog
from sentinel.models.audit_chain import MerkleAuditBlock, MerkleEpochSeal
from sentinel.models.auth_session import AuthSession
from sentinel.models.base import Base, get_engine, get_session
from sentinel.models.cellular import CellularModeConfig, DeferredClipRequest
from sentinel.models.disclosure import DisclosurePack
from sentinel.models.s3_archive import ArchivedClipMetadata, S3ArchiveConfig
from sentinel.models.camera import Camera
from sentinel.models.camera_profile import CameraProfile
from sentinel.models.face import (
    FaceComplianceRecord,
    FaceRecognitionLog,
    FaceRelease,
    FaceSettings,
    FaceSubjectRequest,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
    Site,
)
from sentinel.models.fleet import (
    DPFederatedRound,
    DPFederatedRoundParticipant,
    DPPrivacyAccountant,
    E2EEKeyEnvelope,
    FederatedSiteKey,
    FleetOTABundle,
    OTAAntiRollbackState,
)
from sentinel.models.footage_change import FootageChangeApproval, FootageChangeRequest
from sentinel.models.floor_plan import CameraCalibration, FloorPlan
from sentinel.models.frame_embedding import FrameEmbedding
from sentinel.models.ha_bridge import HABridgeConfig
from sentinel.models.heatmap import HeatmapData
from sentinel.models.hotkey import HotkeyBinding
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.mesh import MeshNode, MeshStreamLease
from sentinel.models.motion_proposal import MotionProposalConfig
from sentinel.models.onboarding import OnboardingProgress
from sentinel.models.outbox import (
    OUTBOX_MODELS,
    CleanupOutboxItem,
    DurableJob,
    MigrationCheckpoint,
)
from sentinel.models.pattern import (
    PatternCalibration,
    PatternCameraSettings,
    PatternDpiaDocument,
    PatternEvent,
    PatternEventClip,
    PatternFeatureSample,
    PatternFeedback,
    PatternSiteSettings,
)
from sentinel.models.plate_read import PlateRead, VehicleOfInterest
from sentinel.models.plugin import InstalledPlugin
from sentinel.models.reid import CameraHandover, CameraTopologyEdge, GlobalTrack
from sentinel.models.rule_graph import VisualRuleGraph
from sentinel.models.schedule import ProfileSchedule
from sentinel.models.sensor import DigitalTwinAsset, RadarSensor, TamperEvent, ThermalConfig
from sentinel.models.simulator import VirtualStreamConfig
from sentinel.models.sso import SSOIdentityLink, SSOProvider
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.models.webhook import Webhook
from sentinel.models.webhook_delivery import WebhookDelivery
from sentinel.models.zone import Zone
try:
    from sentinel.provenance.models import (
        PROVENANCE_MODELS,
        DetachedApprovalSignature,
        OwnerApprovalKey,
        ProvenanceReceipt,
        RatchetEpochPublicKey,
        TenantKeyEpoch,
    )
except ImportError:
    # Populated at the end of sentinel.provenance.models when provenance is imported first.
    pass

__all__ = [
    "AcousticConfig",
    "AcousticEventLog",
    "Alert",
    "AlertClip",
    "AlertNotification",
    "ArchivedClipMetadata",
    "AuditLog",
    "AuthSession",
    "Base",
    "Camera",
    "CameraCalibration",
    "CameraHandover",
    "CameraProfile",
    "CameraTopologyEdge",
    "CellularModeConfig",
    "CleanupOutboxItem",
    "DPFederatedRound",
    "DPFederatedRoundParticipant",
    "DPPrivacyAccountant",
    "DeferredClipRequest",
    "DetachedApprovalSignature",
    "DigitalTwinAsset",
    "DisclosurePack",
    "DurableJob",
    "E2EEKeyEnvelope",
    "FaceComplianceRecord",
    "FaceRecognitionLog",
    "FaceRelease",
    "FaceSuppressionTemplate",
    "FaceSettings",
    "FaceSubjectRequest",
    "FederatedSiteKey",
    "FleetOTABundle",
    "KnownFaceSample",
    "Site",
    "FloorPlan",
    "FootageChangeApproval",
    "FootageChangeRequest",
    "FrameEmbedding",
    "GlobalTrack",
    "HABridgeConfig",
    "HeatmapData",
    "HotkeyBinding",
    "Incident",
    "IncidentAlert",
    "InstalledPlugin",
    "KnownFace",
    "MerkleAuditBlock",
    "MerkleEpochSeal",
    "MeshNode",
    "MeshStreamLease",
    "MigrationCheckpoint",
    "MotionProposalConfig",
    "OUTBOX_MODELS",
    "OTAAntiRollbackState",
    "OnboardingProgress",
    "OwnerApprovalKey",
    "PROVENANCE_MODELS",
    "PatternCalibration",
    "PatternCameraSettings",
    "PatternDpiaDocument",
    "PatternEvent",
    "PatternEventClip",
    "PatternFeatureSample",
    "PatternFeedback",
    "PatternSiteSettings",
    "PlateRead",
    "ProfileSchedule",
    "ProvenanceReceipt",
    "RadarSensor",
    "RatchetEpochPublicKey",
    "S3ArchiveConfig",
    "SSOIdentityLink",
    "SSOProvider",
    "TamperEvent",
    "Tenant",
    "TenantKeyEpoch",
    "ThermalConfig",
    "User",
    "VehicleOfInterest",
    "VirtualStreamConfig",
    "VisualRuleGraph",
    "Webhook",
    "WebhookDelivery",
    "Zone",
    "get_engine",
    "get_session",
]
