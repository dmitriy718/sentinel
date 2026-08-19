"""Central configuration loader.

Loads from /opt/sentinel/config/sentinel.yaml with environment variable overrides.
Environment variables take precedence. Naming convention: SENTINEL_<SECTION>_<KEY>
e.g., SENTINEL_SERVER_PORT=8000 overrides server.port in YAML.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, model_validator
from pydantic_settings import BaseSettings


class DatabaseConfig(BaseModel):
    url: str = "sqlite+aiosqlite:////mnt/sentinel-data/analytics/sentinel.db"
    echo: bool = False


class ServerConfig(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8000
    workers: int = 1


class RedisConfig(BaseModel):
    url: str = "redis://127.0.0.1:6379/0"


class StorageConfig(BaseModel):
    clips_dir: str = "/mnt/sentinel-data/clips"
    models_dir: str = "/mnt/sentinel-data/models"
    logs_dir: str = "/mnt/sentinel-data/logs"
    backups_dir: str = "/mnt/sentinel-data/backups"
    exports_dir: str = "/mnt/sentinel-data/exports"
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
    capture_workers: int = Field(default=4, ge=1, le=16)
    resource_mode: Literal["efficiency", "balanced", "detail"] = "balanced"
    face_recognition_enabled: bool = False
    face_model: Literal["buffalo_s"] = "buffalo_s"
    face_detection_size: int = Field(default=320, ge=160, le=640, multiple_of=32)
    hardware_acceleration: Literal["auto", "deepstream", "gstreamer_nvmm", "cuda", "cpu"] = "auto"
    deepstream_enabled: bool = False
    deepstream_pipeline_override: str | None = None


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
    webrtc_enabled: bool = True
    webrtc_gateway_url: str = "http://127.0.0.1:1984"
    webrtc_stun_server: str = "stun:stun.l.google.com:19302"
    mjpeg_fallback_enabled: bool = True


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
    environment: Literal["development", "production"] = "development"
    debug: bool = False

    model_config = {
        "env_prefix": "SENTINEL_",
        "env_nested_delimiter": "__",
        "extra": "ignore",
    }

    @model_validator(mode="before")
    @classmethod
    def apply_legacy_environment(cls, values: Any) -> Any:
        """Apply unambiguous legacy variables for direct construction too."""
        data = dict(values or {})
        _apply_legacy_env(data)
        return data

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
        ("security", SecurityConfig),
        ("remote", RemoteConfig),
    ):
        for field_name in section_type.model_fields:
            env_name = f"SENTINEL_{section_name}_{field_name}".upper()
            if env_name in os.environ:
                nested_env = f"SENTINEL_{section_name}__{field_name}".upper()
                if nested_env not in os.environ:
                    os.environ[nested_env] = os.environ[env_name]
                section = dict(data.get(section_name) or {})
                section[field_name] = os.environ[env_name]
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
