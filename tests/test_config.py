"""Tests for configuration loading."""

from pathlib import Path

import pytest
import yaml

from sentinel.config import SentinelConfig, load_config


def test_default_config_loads():
    """Config loads with all defaults when no file exists."""
    config = SentinelConfig()
    assert config.server.port == 8000
    assert config.database.url.startswith("sqlite")
    assert config.inference.precision == "fp16"
    assert config.security.bcrypt_rounds == 12


def test_load_config_from_yaml(tmp_path: Path):
    """Config loads values from a YAML file."""
    yaml_content = {
        "server": {"port": 9000},
        "debug": True,
    }
    config_file = tmp_path / "test_config.yaml"
    config_file.write_text(yaml.dump(yaml_content))

    config = load_config(config_file)
    assert config.server.port == 9000
    assert config.debug is True
    # Unset values keep defaults
    assert config.inference.model_name == "yolov8s"


def test_load_config_missing_file():
    """Config falls back to defaults when file doesn't exist."""
    config = load_config(Path("/nonexistent/path.yaml"))
    assert config.server.port == 8000


def test_env_var_override(monkeypatch: pytest.MonkeyPatch):
    """Environment variables override defaults."""
    monkeypatch.setenv("SENTINEL_SERVER_PORT", "7777")
    monkeypatch.setenv("SENTINEL_DEBUG", "true")

    config = SentinelConfig()
    assert config.server.port == 7777
    assert config.debug is True


def test_env_var_overrides_yaml(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Environment variables take precedence over YAML values."""
    yaml_content = {"server": {"port": 9000}}
    config_file = tmp_path / "test_config.yaml"
    config_file.write_text(yaml.dump(yaml_content))

    # Env var should win over YAML
    monkeypatch.setenv("SENTINEL_SERVER_PORT", "5555")
    config = load_config(config_file)
    assert config.server.port == 5555
