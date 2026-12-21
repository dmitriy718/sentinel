"""Central configuration loader.

Loads from /opt/sentinel/config/sentinel.yaml with environment variable overrides.
Environment variables take precedence. Naming convention: SENTINEL_<SECTION>_<KEY>
e.g., SENTINEL_SERVER_PORT=8000 overrides server.port in YAML.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator
from pydantic_settings import BaseSettings


_REDIS_URL_SCHEMES = frozenset({"redis", "rediss"})
_DATABASE_URL_SCHEMES = frozenset(
    {
        "postgresql",
        "postgresql+asyncpg",
        "postgresql+psycopg",
        "postgresql+psycopg2",
        "postgres",
        "mysql",
        "mysql+aiomysql",
        "mysql+pymysql",
    }
)
KNOWN_PLACEHOLDER_DB_PASSWORDS = frozenset(
    {
        "sentinel_pg_change_me",
        "change_me",
        "changeme",
        "password",
        "password123",
        "postgres",
        "admin",
        "admin123",
        "secret",
        "sentinel",
        "default",
        "example",
    }
)


def is_placeholder_password(password: str) -> bool:
    """Return True when ``password`` is empty or a known weak/placeholder value."""
    normalized = password.strip().lower()
    if not normalized or normalized in KNOWN_PLACEHOLDER_DB_PASSWORDS:
        return True
    return "change_me" in normalized or "changeme" in normalized


def _env_is_production() -> bool:
    """Return True when the active process environment explicitly targets production."""
    raw = os.getenv("SENTINEL_ENVIRONMENT") or os.getenv("SENTINEL_ENV") or ""
    return raw.strip().lower() == "production"


def _url_with_password(
    url: str,
    password_file: str | None,
    *,
    allowed_schemes: frozenset[str] = _REDIS_URL_SCHEMES,
    strict: bool = False,
    service_label: str = "Redis",
) -> str:
    """Return ``url`` with the password read from ``password_file`` injected.

    The file is read once at configuration load. When ``strict=True`` (used in
    production), a configured but missing, unreadable, or empty password file
    raises :class:`ValueError` instead of falling back to an unauthenticated URL.
    The password is never logged.
    """
    if not password_file:
        return url
    try:
        password = Path(password_file).read_text(encoding="utf-8").strip()
    except OSError as exc:
        if strict:
            raise ValueError(
                f"{service_label} password_file {password_file!r} is missing or unreadable in production"
            ) from exc
        return url
    if not password:
        if strict:
            raise ValueError(
                f"{service_label} password_file {password_file!r} is empty in production"
            )
        return url
    from urllib.parse import quote, unquote, urlsplit, urlunsplit

    parts = urlsplit(url)
    if parts.scheme.lower() not in allowed_schemes or not parts.hostname:
        return url
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    user = quote(unquote(parts.username), safe="") if parts.username else ""
    netloc = f"{user}:{quote(password, safe='')}@{host}"
    if parts.port:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


class DatabaseConfig(BaseModel):
    url: str = "sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db"
    password_file: str | None = None
    echo: bool = False

    @model_validator(mode="after")
    def _inject_password(self) -> "DatabaseConfig":
        self.url = _url_with_password(
            self.url, self.password_file, allowed_schemes=_DATABASE_URL_SCHEMES
        )
        return self

    def __repr__(self) -> str:  # never leak DB credentials in logs or tracebacks
        return f"DatabaseConfig(url=<redacted>, echo={self.echo!r})"


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    workers: int = 1
    debug: bool = False


class RedisConfig(BaseModel):
    url: str = "redis://127.0.0.1:6379/0"
    # Non-persistent instance for live video frames and other transient,
    # high-churn data. Frames never go to the persistent main Redis.
    transient_url: str = "redis://127.0.0.1:6380/0"
    password_file: str | None = None
    transient_password_file: str | None = None

    @staticmethod
    def _url_with_password(
        url: str,
        password_file: str | None,
        *,
        strict: bool = False,
    ) -> str:
        return _url_with_password(
            url,
            password_file,
            allowed_schemes=_REDIS_URL_SCHEMES,
            strict=strict,
            service_label="Redis",
        )

    @model_validator(mode="after")
    def _inject_passwords(self) -> "RedisConfig":
        strict = _env_is_production()
        self.url = self._url_with_password(
            self.url, self.password_file, strict=strict
        )
        self.transient_url = self._url_with_password(
            self.transient_url, self.transient_password_file, strict=strict
        )
        return self

    def __repr__(self) -> str:  # never leak passwords in logs or tracebacks
        return "RedisConfig(url=<redacted>, transient_url=<redacted>)"


class StorageConfig(BaseModel):
    data_dir: str | None = None
    clips_dir: str = "/mnt/sentinel-data/clips"
    models_dir: str = "/mnt/sentinel-data/models"
    logs_dir: str = "/mnt/sentinel-data/logs"
    backups_dir: str = "/mnt/sentinel-data/backups"
    exports_dir: str = "/mnt/sentinel-data/exports"
    # Encrypted face thumbnails and enrollment images (never footage).
    faces_dir: str = "/mnt/sentinel-data/faces"
    retention_days: int = 30


class CameraDefaults(BaseModel):
    resolution_width: int = 1920
    resolution_height: int = 1080
    fps: int = 30


class InferenceConfig(BaseModel):
    model_name: str = "yolov8s"
    precision: Literal["fp32", "fp16", "int8"] = "fp16"
    confidence_threshold: float = Field(default=0.5, ge=0.0, le=1.0)
    input_size: int = Field(default=640, ge=160, le=1280, multiple_of=32)
    batch_size: int = Field(default=1, ge=1, le=8)
    resource_mode: Literal["efficiency", "balanced", "detail"] = "balanced"
    # Deprecated compatibility aliases — authoritative face settings are
    # ``FacesConfig.enabled`` and the pinned ``sface-2021dec`` face model
    # manifest in ``sentinel.faces.model_manifest``.
    face_recognition_enabled: bool = Field(
        default=False,
        deprecated="Deprecated compatibility alias; use faces.enabled (FacesConfig.enabled) instead.",
    )
    face_model: Literal["buffalo_s"] = Field(
        default="buffalo_s",
        deprecated="Deprecated compatibility alias; runtime uses pinned sface-2021dec (sentinel.faces.model_manifest).",
    )
    face_detection_size: int = Field(default=320, ge=160, le=640, multiple_of=32)
    hardware_acceleration: Literal["auto", "deepstream", "gstreamer_nvmm", "cuda", "cpu"] = "auto"
    deepstream_enabled: bool = False
    deepstream_pipeline_override: str | None = None
    # Multi-object tracker. ``centroid`` is the pre-3.0 tracker, kept as a rollback switch.
    tracker: Literal["bytetrack", "centroid"] = "bytetrack"
    # Detector floor fed to the tracker (ByteTrack's low-score stage). Rules, alerts,
    # counting, faces and live boxes still use ``confidence_threshold``.
    tracker_low_threshold: float = Field(default=0.1, ge=0.01, le=1.0)
    decode_backend: Literal[
        "auto",
        "pynvvideocodec",
        "gstreamer_nvmm_dlpack",
        "nvjpeg",
        "ffmpeg_pinned",
        "opencv_cpu",
    ] = "auto"
    nvdec_max_surfaces: int = Field(default=3, ge=1, le=8)


class SecurityConfig(BaseModel):
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    bcrypt_rounds: int = 12
    secret_dir: str | None = None


class RemoteConfig(BaseModel):
    admin_url: str | None = None
    api_key: str | None = None
    heartbeat_interval_s: int = 300


class StreamingConfig(BaseModel):
    """AI Vision live view (WebSocket relay of raw frames plus perception packets)."""

    live_max_viewers_per_camera: int = Field(default=4, ge=1, le=64)
    live_max_viewers_per_process: int = Field(default=12, ge=1, le=256)
    live_max_sockets_per_user: int = Field(default=6, ge=1, le=64)
    # Hard cap for one live socket; the access-token expiry closes it sooner
    # and the browser rolls over to a fresh ticket without a visible gap.
    live_session_max_hours: float = Field(default=12.0, gt=0, le=12.0)
    live_revalidate_seconds: int = Field(default=60, ge=5, le=60)
    # Extra browser origins allowed to open live sockets. Same-origin
    # requests (Origin host equals the Host header) are always allowed.
    live_allowed_origins: list[str] = Field(default_factory=list)
    # Capture-reader encode settings (inference process).
    live_max_fps: int = Field(default=15, ge=1, le=30)
    live_max_side: int = Field(default=1280, ge=320, le=1920)
    live_jpeg_quality: int = Field(default=72, ge=30, le=95)
    live_encode_budget_fps: int = Field(default=60, ge=1, le=480)
    # Sentinel 4.0 opt-in low-latency NVENC + MediaMTX WHEP transport
    whep_enabled: bool = False
    live_nvenc_enabled: bool = False
    whep_ice_servers: list[str] = Field(default_factory=list)
    mediamtx_rtsp_url: str = "rtsp://mediamtx:8554"
    mediamtx_publish_secret: str | None = None
    mediamtx_publish_secret_file: str | None = None

    def resolve_mediamtx_publish_secret(self) -> str | None:
        """Resolve the shared MediaMTX RTSP publish secret from config, env, or file."""
        direct = (self.mediamtx_publish_secret or "").strip()
        if direct:
            return direct
        env_alias = (os.getenv("SENTINEL_MEDIAMTX_PUBLISH_SECRET") or "").strip()
        if env_alias:
            return env_alias
        secret_file = (
            self.mediamtx_publish_secret_file
            or os.getenv("SENTINEL_MEDIAMTX_PUBLISH_SECRET_FILE")
            or ""
        ).strip()
        if secret_file:
            try:
                content = Path(secret_file).read_text(encoding="utf-8").strip()
                if content:
                    return content
            except OSError:
                return None
        return None

    def __repr__(self) -> str:
        secret_state = "<redacted>" if self.mediamtx_publish_secret else None
        return (
            f"StreamingConfig(whep_enabled={self.whep_enabled!r}, "
            f"live_nvenc_enabled={self.live_nvenc_enabled!r}, "
            f"mediamtx_rtsp_url={self.mediamtx_rtsp_url!r}, "
            f"mediamtx_publish_secret={secret_state!r})"
        )


class FacesConfig(BaseModel):
    """Face recognition is on by default; ``enabled: false`` is the kill switch.

    Live faces are still only processed for cameras whose compliance gate is
    open (onboarding acknowledged, site jurisdiction allows it).
    """

    enabled: bool = True
    # Live head-crop face detection rate per camera (frames per second).
    live_fps: float = 2.0
    # At most this many people per frame are checked for a face.
    max_people_per_frame: int = 4
    # Presentation-attack detection (PAD) enforcement policy.
    # ``required`` fails closed whenever the pinned PAD model is missing, unhealthy,
    # errors at runtime, or abstains on monochrome/IR feeds.
    pad_policy: Literal["required", "advisory", "disabled"] = "required"
    # Policy when a monochrome/IR crop causes PAD abstention.
    pad_ir_policy: Literal["abstain_block", "allow_ir_exempt"] = "abstain_block"
    # Optional operator-pinned SHA-256 digest for ``minifasnet_v2_80x80.onnx``.
    pad_model_sha256: str | None = None


class PatternsConfig(BaseModel):
    """Early Warning (observable physical-event patterns).

    ``enabled: false`` is the kill switch (no DB change needed). Per-camera
    state still comes from the policy resolver, which fails closed.
    """

    enabled: bool = True
    # Global pose budget (RTMPose crops per second across all cameras).
    pose_budget_per_s: float = Field(default=60.0, ge=1.0, le=1000.0)
    # Cameras allowed to burst (10–15 fps pose) at the same time.
    max_burst_cameras: int = Field(default=1, ge=0, le=64)
    burst_max_fps: float = Field(default=15.0, ge=1.0, le=30.0)
    # Bursts are shed when the main-loop p95 exceeds this (with hysteresis).
    loop_p95_target_ms: float = Field(default=120.0, ge=10.0, le=2000.0)
    # Per camera + pattern family; escalation always bypasses it.
    cooldown_s: float = Field(default=30.0, ge=1.0, le=3600.0)
    shadow_events_per_camera_hour: int = Field(default=60, ge=1, le=10000)
    # ORT CUDA arena cap for the pose model.
    pose_gpu_mem_limit_mb: int = Field(default=448, ge=128, le=8192)
    # US states whose employee-monitoring notice rules gate employee-only cameras
    # (verify with counsel; see docs/EARLY_WARNING.md for cites and scope).
    employee_notice_states: list[str] = Field(default_factory=lambda: ["CT", "NY", "DE", "CA"])
    # Run provisioned ST-GCN in shadow mode (record forecasts & telemetry without tilting live alert E-processes).
    stgcn_shadow_mode: bool = False
    # Optional path to a pinned Ed25519 public key PEM for cryptographic ST-GCN manifest verification.
    stgcn_signing_public_key_path: str | None = None
    # Require a valid Ed25519 signature on the ST-GCN manifest (fail closed when missing or invalid).
    stgcn_require_signature: bool = False
    # Optional ST-GCN evaluation quality-gate thresholds (enforced during artifact verification when set).
    stgcn_require_eval_metrics: bool = False
    stgcn_min_val_pr_auc: float | None = Field(default=None, ge=0.0, le=1.0)
    stgcn_max_shadow_fpr: float | None = Field(default=None, ge=0.0, le=1.0)
    # Optional path to a pinned Ed25519 public key PEM for cryptographic E-Net manifest verification.
    enet_signing_public_key_path: str | None = None
    # Require a valid Ed25519 signature on the E-Net manifest (fail closed when missing or invalid).
    enet_require_signature: bool = False


class VLMConfig(BaseModel):
    """Post-incident local Edge VLM forensic triage settings (zero-cloud)."""

    enabled: bool = False
    local_endpoint: str | None = None
    model_id: str = "local-vlm"
    max_frames: int = Field(default=4, ge=1, le=8)
    timeout_s: float = Field(default=30.0, gt=0.0, le=300.0)
    vram_budget_mb: int = Field(default=2048, ge=256, le=32768)

    @field_validator("local_endpoint")
    @classmethod
    def _validate_local_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            return None
        from sentinel.services.edge_vlm import validate_local_vlm_endpoint  # noqa: PLC0415

        return validate_local_vlm_endpoint(cleaned)


class TamperConfig(BaseModel):
    """Optical camera tamper forensics (blackout, occlusion, blur/spray, redirect)."""

    enabled: bool = True
    check_hz: float = Field(default=1.0, gt=0.0, le=15.0)
    hold_s: float = Field(default=2.0, ge=0.5, le=30.0)
    cooldown_s: float = Field(default=120.0, ge=5.0, le=3600.0)
    laplacian_blur_threshold: float = Field(default=18.0, gt=0.0)
    entropy_blackout_threshold: float = Field(default=1.6, gt=0.0)
    ssim_redirect_threshold: float = Field(default=0.35, gt=0.0, lt=1.0)
    device: Literal["auto", "cuda", "cpu"] = "auto"


class SentinelConfig(BaseSettings):
    """Root configuration.

    Precedence (highest to lowest): env vars > YAML file > defaults.
    """

    database: DatabaseConfig = Field(default_factory=DatabaseConfig)
    server: ServerConfig = Field(default_factory=ServerConfig)
    redis: RedisConfig = Field(default_factory=RedisConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    camera_defaults: CameraDefaults = Field(default_factory=CameraDefaults)
    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    streaming: StreamingConfig = Field(default_factory=StreamingConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    remote: RemoteConfig = Field(default_factory=RemoteConfig)
    faces: FacesConfig = Field(default_factory=FacesConfig)
    patterns: PatternsConfig = Field(default_factory=PatternsConfig)
    vlm: VLMConfig = Field(default_factory=VLMConfig)
    tamper: TamperConfig = Field(default_factory=TamperConfig)
    environment: Literal["development", "production", "test", "staging", "demo", "e2e"] = Field(
        default="development",
        validation_alias=AliasChoices(
            "SENTINEL_ENVIRONMENT", "SENTINEL_ENV", "environment"
        ),
    )
    debug: bool = False

    model_config = {
        "env_prefix": "SENTINEL_",
        "env_nested_delimiter": "__",
        "extra": "ignore",
        "populate_by_name": True,
    }

    @model_validator(mode="before")
    @classmethod
    def apply_legacy_environment(cls, values: Any) -> Any:
        """Apply unambiguous legacy variables for direct construction too."""
        data = dict(values or {})
        _apply_legacy_env(data)
        return data

    @model_validator(mode="after")
    def _validate_production_database_credentials(self) -> "SentinelConfig":
        """Refuse missing or known placeholder DB passwords in production."""
        if self.environment != "production":
            return self
        from urllib.parse import unquote, urlsplit

        parts = urlsplit(self.database.url)
        if parts.scheme.lower() not in _DATABASE_URL_SCHEMES:
            return self
        password = unquote(parts.password) if parts.password is not None else None
        if password is None and self.database.password_file:
            try:
                file_password = Path(self.database.password_file).read_text(
                    encoding="utf-8"
                ).strip()
            except OSError as exc:
                raise ValueError(
                    f"Database password_file {self.database.password_file!r} is missing or unreadable in production"
                ) from exc
            if not file_password:
                raise ValueError(
                    f"Database password_file {self.database.password_file!r} is empty in production"
                )
            password = file_password
        if password is None:
            raise ValueError(
                "Networked database URL requires a password or password_file in production"
            )
        if is_placeholder_password(password):
            raise ValueError(
                "Refusing known placeholder or weak database password in production"
            )
        return self

    @model_validator(mode="after")
    def _validate_production_redis_credentials(self) -> "SentinelConfig":
        """Refuse missing, unreadable, or empty configured Redis password files in production."""
        if self.environment != "production":
            return self
        if self.redis.password_file:
            self.redis.url = RedisConfig._url_with_password(
                self.redis.url, self.redis.password_file, strict=True
            )
        if self.redis.transient_password_file:
            self.redis.transient_url = RedisConfig._url_with_password(
                self.redis.transient_url,
                self.redis.transient_password_file,
                strict=True,
            )
        return self

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: Any,
        env_settings: Any,
        dotenv_settings: Any,
        file_secret_settings: Any,
    ) -> tuple[Any, ...]:
        """Env vars first (highest priority), then init kwargs, then YAML."""
        return (
            env_settings,
            init_settings,
            dotenv_settings,
            file_secret_settings,
        )


def _apply_legacy_env(data: dict[str, Any]) -> None:
    """Map documented single-underscore environment variables safely."""
    for section_name, section_type in (
        ("database", DatabaseConfig),
        ("server", ServerConfig),
        ("redis", RedisConfig),
        ("storage", StorageConfig),
        ("camera_defaults", CameraDefaults),
        ("inference", InferenceConfig),
        ("streaming", StreamingConfig),
        ("security", SecurityConfig),
        ("remote", RemoteConfig),
        ("faces", FacesConfig),
        ("patterns", PatternsConfig),
        ("vlm", VLMConfig),
        ("tamper", TamperConfig),
    ):
        for field_name in section_type.model_fields:
            env_name = f"SENTINEL_{section_name}_{field_name}".upper()
            nested_env = f"SENTINEL_{section_name}__{field_name}".upper()
            if env_name in os.environ and nested_env not in os.environ:
                raw_value: Any = os.environ[env_name]
                if isinstance(raw_value, str) and raw_value.strip().startswith(("[", "{")):
                    try:
                        raw_value = json.loads(raw_value)
                    except json.JSONDecodeError:
                        pass
                section = dict(data.get(section_name) or {})
                section[field_name] = raw_value
                data[section_name] = section


def load_config(config_path: Path | None = None) -> SentinelConfig:
    """Load configuration from YAML file with env var overrides.

    Precedence: env vars > YAML values > defaults.
    """
    if config_path is None:
        config_path = Path(
            os.getenv("SENTINEL_CONFIG_PATH", "/opt/sentinel/config/sentinel.yaml")
        )

    yaml_data: dict[str, Any] = {}
    if config_path.exists():
        with open(config_path) as f:
            yaml_data = yaml.safe_load(f) or {}

    # Support the documented legacy single-underscore names without the
    # ambiguity that caused fields such as camera_defaults.resolution_width
    # to be split incorrectly. New deployments should use ``__``.
    _apply_legacy_env(yaml_data)

    return SentinelConfig(**yaml_data)
