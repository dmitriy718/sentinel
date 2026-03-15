"""Central configuration loader.

Loads from /opt/sentinel/config/sentinel.yaml with environment variable overrides.
Environment variables take precedence. Naming convention: SENTINEL_<SECTION>_<KEY>
e.g., SENTINEL_SERVER_PORT=8000 overrides server.port in YAML.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field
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
    precision: str = "fp16"
    confidence_threshold: float = 0.5
    input_size: int = 640
    batch_size: int = 1


class SecurityConfig(BaseModel):
    jwt_algorithm: str = "HS256"  # symmetric, key derived from device machine-id
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    bcrypt_rounds: int = 12


class RemoteConfig(BaseModel):
    admin_url: str | None = None
    api_key: str | None = None
    heartbeat_interval_s: int = 300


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
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    remote: RemoteConfig = Field(default_factory=RemoteConfig)
    debug: bool = False

    model_config = {"env_prefix": "SENTINEL_", "env_nested_delimiter": "_"}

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


def load_config(config_path: Path | None = None) -> SentinelConfig:
    """Load configuration from YAML file with env var overrides.

    Precedence: env vars > YAML values > defaults.
    """
    if config_path is None:
        config_path = Path("/opt/sentinel/config/sentinel.yaml")

    yaml_data: dict[str, Any] = {}
    if config_path.exists():
        with open(config_path) as f:
            yaml_data = yaml.safe_load(f) or {}

    return SentinelConfig(**yaml_data)
