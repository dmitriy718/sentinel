"""Startup configuration, secret, model, and runtime capability validation.

Validates cross-setting invariants, secret-file integrity, directory writability,
provisioned model artifacts, and runtime capability snapshots before an instance
accepts traffic.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

from sentinel.capabilities import (
    capability_manifest,
    face_models_provisioned,
    model_is_provisioned,
)
from sentinel.config import (
    _DATABASE_URL_SCHEMES,
    SentinelConfig,
    is_placeholder_password,
)
from sentinel.footage.policy import RETENTION_MAX_DAYS, RETENTION_MIN_DAYS
from sentinel.utils.security import _default_secret_dir


@dataclass(frozen=True)
class ValidationFinding:
    """Single actionable configuration or runtime validation finding."""

    code: str
    severity: Literal["error", "warning"]
    message: str
    component: str

    def to_dict(self) -> dict[str, str]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "component": self.component,
        }


@dataclass
class StartupValidationReport:
    """Structured startup validation result attached to app state & health probes."""

    ok: bool
    role: str
    environment: str
    checked_at: str
    findings: list[ValidationFinding] = field(default_factory=list)
    capabilities: dict[str, Any] = field(default_factory=dict)

    @property
    def errors(self) -> list[ValidationFinding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[ValidationFinding]:
        return [f for f in self.findings if f.severity == "warning"]

    def summary_dict(self) -> dict[str, Any]:
        """Return a sanitized summary without embedding the full capability manifest."""
        return {
            "ok": self.ok,
            "role": self.role,
            "environment": self.environment,
            "checked_at": self.checked_at,
            "error_count": len(self.errors),
            "warning_count": len(self.warnings),
            "findings": [f.to_dict() for f in self.findings],
        }

    def to_dict(self) -> dict[str, Any]:
        payload = self.summary_dict()
        payload["capabilities"] = self.capabilities
        return payload


def _configured_cors_origins_for_validation(config: SentinelConfig) -> list[str]:
    origins: list[str] = []
    for item in config.streaming.live_allowed_origins:
        if item and str(item).strip():
            origins.append(str(item).strip())
    env_extra = os.environ.get("SENTINEL_CORS_ALLOWED_ORIGINS", "")
    for item in env_extra.split(","):
        if item and item.strip():
            origins.append(item.strip())
    return origins


def _directory_is_writable(path: Path) -> bool:
    """Return True if ``path`` is a writable directory (or can be created under a writable parent)."""
    if path.exists():
        if not path.is_dir():
            return False
        if not os.access(path, os.W_OK):
            return False
        try:
            with tempfile.NamedTemporaryFile(
                dir=path, prefix=".sentinel_write_probe_", delete=True
            ):
                return True
        except OSError:
            return False

    probe = path.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    if not probe.is_dir() or not os.access(probe, os.W_OK):
        return False
    try:
        with tempfile.NamedTemporaryFile(
            dir=probe, prefix=".sentinel_write_probe_", delete=True
        ):
            return True
    except OSError:
        return False


def _resolve_secret_dir(config: SentinelConfig) -> Path:
    if config.security.secret_dir:
        return Path(config.security.secret_dir).expanduser()
    return _default_secret_dir()


def _check_password_file(
    findings: list[ValidationFinding],
    *,
    path_str: str | None,
    component: str,
    label: str,
    is_prod: bool,
    reject_placeholder_in_prod: bool = False,
) -> None:
    if not path_str:
        return
    severity: Literal["error", "warning"] = "error" if is_prod else "warning"
    code_prefix = component.upper()
    try:
        content = Path(path_str).read_text(encoding="utf-8").strip()
    except OSError:
        findings.append(
            ValidationFinding(
                code=f"{code_prefix}_PASSWORD_FILE_UNREADABLE",
                severity=severity,
                message=f"{label} {path_str!r} does not exist or cannot be read",
                component=component,
            )
        )
        return
    if not content:
        findings.append(
            ValidationFinding(
                code=f"{code_prefix}_PASSWORD_FILE_EMPTY",
                severity=severity,
                message=f"{label} {path_str!r} is empty",
                component=component,
            )
        )
        return
    if is_prod and reject_placeholder_in_prod and is_placeholder_password(content):
        findings.append(
            ValidationFinding(
                code=f"{code_prefix}_PASSWORD_PLACEHOLDER",
                severity="error",
                message=f"{label} {path_str!r} contains a weak or placeholder password in production",
                component=component,
            )
        )


def validate_startup_config(
    config: SentinelConfig,
    *,
    role: str = "api",
    check_models: bool = True,
) -> StartupValidationReport:
    """Validate cross-setting invariants, secrets, models, and runtime capabilities."""
    findings: list[ValidationFinding] = []
    is_prod = config.environment == "production"

    # ── a. Cross-setting invariants ─────────────────────────────────────────
    if is_prod and (config.debug or getattr(config.server, "debug", False)):
        findings.append(
            ValidationFinding(
                code="PROD_DEBUG_ENABLED",
                severity="error",
                message="Debug mode must be disabled when environment='production'",
                component="server",
            )
        )

    if config.inference.hardware_acceleration == "cpu":
        findings.append(
            ValidationFinding(
                code="CPU_INFERENCE_FORBIDDEN",
                severity="error",
                message=(
                    "inference.hardware_acceleration='cpu' violates Sentinel's GPU-only "
                    "neural inference invariant; use 'auto', 'cuda', 'gstreamer_nvmm', or 'deepstream'"
                ),
                component="inference",
            )
        )

    if (
        config.storage.retention_days < RETENTION_MIN_DAYS
        or config.storage.retention_days > RETENTION_MAX_DAYS
    ):
        findings.append(
            ValidationFinding(
                code="RETENTION_DAYS_OUT_OF_BOUNDS",
                severity="error",
                message=(
                    f"storage.retention_days={config.storage.retention_days} is outside "
                    f"allowed bounds [{RETENTION_MIN_DAYS}, {RETENTION_MAX_DAYS}]"
                ),
                component="storage",
            )
        )

    if config.streaming.whep_enabled and not config.streaming.live_nvenc_enabled:
        findings.append(
            ValidationFinding(
                code="WHEP_WITHOUT_NVENC",
                severity="warning",
                message=(
                    "streaming.whep_enabled=true without streaming.live_nvenc_enabled=true; "
                    "NVENC H.264 publish will not start and clients will fall back to WebSocket"
                ),
                component="streaming",
            )
        )

    if (
        is_prod
        and config.streaming.whep_enabled
        and not [s for s in config.streaming.whep_ice_servers if str(s).strip()]
    ):
        findings.append(
            ValidationFinding(
                code="WHEP_ICE_SERVERS_EMPTY",
                severity="warning",
                message=(
                    "streaming.whep_enabled=true in production with empty "
                    "streaming.whep_ice_servers; NAT traversal may fail"
                ),
                component="streaming",
            )
        )

    if is_prod:
        cors_origins = _configured_cors_origins_for_validation(config)
        if any("*" in origin for origin in cors_origins):
            findings.append(
                ValidationFinding(
                    code="PROD_WILDCARD_CORS",
                    severity="error",
                    message=(
                        "Wildcard CORS origin ('*') is forbidden in production when "
                        "cookie credentials are enabled"
                    ),
                    component="security",
                )
            )
        for origin in cors_origins:
            parsed = urlsplit(origin)
            host = (parsed.hostname or "").lower()
            if (
                parsed.scheme.lower() == "http"
                and host not in {"", "localhost", "127.0.0.1", "::1"}
            ):
                findings.append(
                    ValidationFinding(
                        code="PROD_INSECURE_CORS_ORIGIN",
                        severity="error",
                        message=(
                            f"Non-HTTPS CORS origin {origin!r} is forbidden in production "
                            "with cookie authentication"
                        ),
                        component="security",
                    )
                )

    inf_fields_set = getattr(config.inference, "model_fields_set", set())
    legacy_face_enabled = bool(
        config.inference.__dict__.get("face_recognition_enabled", False)
    )
    if "face_recognition_enabled" in inf_fields_set or legacy_face_enabled:
        contradicts = legacy_face_enabled != config.faces.enabled
        suffix = (
            f" (contradicts faces.enabled={config.faces.enabled})"
            if contradicts
            else ""
        )
        findings.append(
            ValidationFinding(
                code="DEPRECATED_INFERENCE_FACE_ENABLED",
                severity="warning",
                message=(
                    "inference.face_recognition_enabled is deprecated; configure "
                    f"faces.enabled instead{suffix}"
                ),
                component="inference",
            )
        )
    if "face_model" in inf_fields_set:
        legacy_face_model = config.inference.__dict__.get("face_model", "buffalo_s")
        findings.append(
            ValidationFinding(
                code="DEPRECATED_INFERENCE_FACE_MODEL",
                severity="warning",
                message=(
                    f"inference.face_model={legacy_face_model!r} is a deprecated "
                    "compatibility alias; runtime uses pinned sface-2021dec"
                ),
                component="inference",
            )
        )

    # ── b. Secrets & credential checks ──────────────────────────────────────
    _check_password_file(
        findings,
        path_str=config.redis.password_file,
        component="redis",
        label="redis.password_file",
        is_prod=is_prod,
        reject_placeholder_in_prod=False,
    )
    _check_password_file(
        findings,
        path_str=config.redis.transient_password_file,
        component="redis",
        label="redis.transient_password_file",
        is_prod=is_prod,
        reject_placeholder_in_prod=False,
    )
    _check_password_file(
        findings,
        path_str=config.database.password_file,
        component="database",
        label="database.password_file",
        is_prod=is_prod,
        reject_placeholder_in_prod=True,
    )

    if is_prod:
        db_parts = urlsplit(config.database.url)
        if db_parts.scheme.lower() in _DATABASE_URL_SCHEMES:
            db_pw = unquote(db_parts.password) if db_parts.password is not None else None
            if not db_pw or is_placeholder_password(db_pw):
                findings.append(
                    ValidationFinding(
                        code="DATABASE_WEAK_OR_MISSING_PASSWORD",
                        severity="error",
                        message=(
                            "Networked database URL in production requires a strong, "
                            "non-placeholder password"
                        ),
                        component="database",
                    )
                )

    if role == "api":
        secret_dir = _resolve_secret_dir(config)
        if not _directory_is_writable(secret_dir):
            findings.append(
                ValidationFinding(
                    code="SECRET_DIR_NOT_WRITABLE",
                    severity="error",
                    message=f"Secret storage directory {str(secret_dir)!r} is not writable",
                    component="security",
                )
            )

    if is_prod:
        from sentinel.provenance.key_vault import (  # noqa: PLC0415
            ExternalSecretWrapProvider,
            default_key_vault_dir,
            probe_tpm2_capability,
        )

        _, tpm_esapi_active = probe_tpm2_capability()
        wrap_key_file = (os.environ.get("SENTINEL_VAULT_WRAP_KEY_FILE") or "").strip()
        wrap_key_env = (os.environ.get("SENTINEL_VAULT_WRAP_KEY") or "").strip()
        if not tpm_esapi_active and not wrap_key_file and not wrap_key_env:
            findings.append(
                ValidationFinding(
                    code="VAULT_HOST_BOUND_ONLY",
                    severity="warning",
                    message=(
                        "KeyVault is operating in host_bound_only custody mode without TPM 2.0 "
                        "ESAPI sealing or an external wrap key (SENTINEL_VAULT_WRAP_KEY_FILE / "
                        "SENTINEL_VAULT_WRAP_KEY); backups plus /etc/machine-id can unseal the vault"
                    ),
                    component="security",
                )
            )
        elif wrap_key_file:
            vault_dir = default_key_vault_dir()
            matched_root = ExternalSecretWrapProvider.is_path_colocated(
                wrap_key_file,
                vault_dir=vault_dir,
            )
            if matched_root is not None:
                findings.append(
                    ValidationFinding(
                        code="VAULT_WRAP_KEY_COLOCATED",
                        severity="error",
                        message=(
                            f"SENTINEL_VAULT_WRAP_KEY_FILE {wrap_key_file!r} is co-located "
                            f"inside {str(matched_root)!r}; move it outside sentinel-data"
                        ),
                        component="security",
                    )
                )

    # ── c. Model availability & runtime capability checks ───────────────────
    capabilities_snapshot: dict[str, Any] = {}
    if check_models:
        capabilities_snapshot = capability_manifest(config)

        if not model_is_provisioned(config):
            model_severity: Literal["error", "warning"] = (
                "error" if (role == "inference" and is_prod) else "warning"
            )
            findings.append(
                ValidationFinding(
                    code="DETECTOR_MODEL_NOT_PROVISIONED",
                    severity=model_severity,
                    message=(
                        f"Configured detector model {config.inference.model_name!r} "
                        f"({config.inference.precision}) is not provisioned in "
                        f"{config.storage.models_dir!r}"
                    ),
                    component="inference",
                )
            )

        if config.faces.enabled and not face_models_provisioned(config):
            face_severity: Literal["error", "warning"] = (
                "error" if (role == "faces" and is_prod) else "warning"
            )
            findings.append(
                ValidationFinding(
                    code="FACE_MODELS_NOT_PROVISIONED",
                    severity=face_severity,
                    message=(
                        "Required face models (yunet-2026may, sface-2021dec) are not "
                        "provisioned; run scripts/download_models.py --face"
                    ),
                    component="faces",
                )
            )

        if config.faces.enabled:
            from sentinel.faces.model_manifest import pad_model_status  # noqa: PLC0415

            pad_policy = getattr(config.faces, "pad_policy", "required")
            if pad_policy == "disabled":
                findings.append(
                    ValidationFinding(
                        code="FACE_PAD_DISABLED",
                        severity="warning",
                        message=(
                            "Face presentation-attack detection is disabled "
                            "(faces.pad_policy='disabled'); spoof checks will be skipped"
                        ),
                        component="faces",
                    )
                )
            else:
                pad_ok, pad_reason = pad_model_status(config)
                if not pad_ok:
                    pad_severity: Literal["error", "warning"] = (
                        "error"
                        if (pad_policy == "required" and role in {"inference", "faces"} and is_prod)
                        else "warning"
                    )
                    findings.append(
                        ValidationFinding(
                            code="FACE_PAD_MODEL_NOT_PROVISIONED",
                            severity=pad_severity,
                            message=(
                                f"Pinned PAD model (minifasnet_v2_80x80.onnx) is not ready "
                                f"under faces.pad_policy={pad_policy!r}: {pad_reason}; "
                                "run scripts/download_models.py --pad after pinning faces.pad_model_sha256"
                            ),
                            component="faces",
                        )
                    )

        if config.patterns.enabled:
            from sentinel.patterns.manifest import pose_model_provisioned  # noqa: PLC0415

            if not pose_model_provisioned(config):
                findings.append(
                    ValidationFinding(
                        code="POSE_MODEL_NOT_PROVISIONED",
                        severity="warning",
                        message=(
                            "Early Warning pose model is not provisioned; "
                            "run scripts/download_models.py --pose"
                        ),
                        component="patterns",
                    )
                )

    ok = not any(f.severity == "error" for f in findings)
    return StartupValidationReport(
        ok=ok,
        role=role,
        environment=config.environment,
        checked_at=datetime.now(timezone.utc).isoformat(),
        findings=findings,
        capabilities=capabilities_snapshot,
    )


def postconditions_to_findings(
    report: Any,
    *,
    severity: Literal["error", "warning"] = "error",
) -> list[ValidationFinding]:
    """Convert failed migration postcondition checks into ``ValidationFinding`` entries."""
    findings: list[ValidationFinding] = []
    for check in getattr(report, "checks", []):
        if getattr(check, "ok", True):
            continue
        findings.append(
            ValidationFinding(
                code=f"DB_POSTCONDITION_{str(check.name).upper()}",
                severity=severity,
                message=str(check.message),
                component="database",
            )
        )
    return findings


async def validate_database_postconditions(engine: Any) -> Any:
    """Run database migration postcondition checks and return a ``MigrationPostconditionsReport``.

    Callers (startup lifecycle, readiness probes, or ``sentinelctl db verify``)
    can inspect ``report.ok`` or map failures via ``postconditions_to_findings(report)``.
    """
    from sentinel.migrations.postconditions import (  # noqa: PLC0415
        verify_migration_postconditions,
    )

    return await verify_migration_postconditions(engine)
