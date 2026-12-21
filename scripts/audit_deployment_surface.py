#!/usr/bin/env python3
"""Deployment attack-surface auditor for Sentinel Docker Compose targets.

Validates every supported Compose overlay (default, camera, jetson, postgres)
using ``docker compose --profile "*" config --format json`` when Docker Compose
is available, with a built-in YAML + Compose override merger fallback so the
auditor also runs deterministically in environments without a Docker daemon.
"""

from __future__ import annotations

import argparse
import copy
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

import yaml

ROOT = Path(__file__).resolve().parent.parent

SUPPORTED_TARGETS: dict[str, tuple[str, ...]] = {
    "default": ("docker-compose.yml",),
    "camera": ("docker-compose.yml", "docker-compose.camera.yml"),
    "jetson": ("docker-compose.yml", "docker-compose.jetson.yml"),
    "postgres": ("docker-compose.yml", "docker-compose.postgres.yml"),
}

FIRST_PARTY_IMAGE_PREFIXES = (
    "sentinel-core:",
    "sentinel-inference:",
    "sentinel-inference-jetson:",
    "ghcr.io/dmitriy718/sentinel-core:",
    "ghcr.io/dmitriy718/sentinel-inference:",
    "ghcr.io/dmitriy718/sentinel-inference-jetson:",
)

ALLOWED_INIT_INFRA_CAPS: dict[str, frozenset[str]] = {
    "data-init": frozenset({"CHOWN", "DAC_OVERRIDE", "FOWNER"}),
    "postgres-init": frozenset({"CHOWN", "DAC_OVERRIDE", "FOWNER"}),
    "postgres": frozenset({"CHOWN", "DAC_OVERRIDE", "FOWNER", "SETGID", "SETUID"}),
    "nginx": frozenset({"NET_BIND_SERVICE", "CHOWN", "SETUID", "SETGID", "DAC_READ_SEARCH"}),
}

DATASTORE_SERVICES = frozenset({"redis", "redis-transient", "postgres"})
FORBIDDEN_HOST_PORTS = frozenset({6379, 5432})
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

PLACEHOLDER_SECRET_SUBSTRINGS = (
    "sentinel_pg_change_me",
    "change_me",
    "changeme",
    "password123",
    "admin123",
    "letmein",
    "qwerty",
    "root123",
)

CREDENTIAL_URL_ENV_KEYS = frozenset(
    {
        "SENTINEL_DATABASE__URL",
        "SENTINEL_DATABASE_URL",
        "SENTINEL_REDIS_URL",
        "SENTINEL_REDIS__URL",
        "SENTINEL_REDIS__TRANSIENT_URL",
    }
)

_DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
_VAR_RE = re.compile(r"\$\$|\$\{([A-Za-z_][A-Za-z0-9_]*)(?:(:?[-?])([^}]*))?\}")


@dataclass(frozen=True)
class AuditFinding:
    target: str
    service: str
    rule: str
    severity: str  # "error" | "warning"
    message: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


def docker_compose_available() -> bool:
    """Return True when ``docker compose version`` succeeds."""
    if not shutil.which("docker"):
        return False
    try:
        proc = subprocess.run(
            ["docker", "compose", "version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return proc.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _expand_compose_vars(value: Any, env: Mapping[str, str]) -> Any:
    """Expand Compose ``${VAR:-default}`` expressions for YAML fallback rendering."""
    if isinstance(value, str):
        def _repl(match: re.Match[str]) -> str:
            token = match.group(0)
            if token == "$$":
                return "$"
            var_name = match.group(1)
            op = match.group(2)
            default = match.group(3) or ""
            current = env.get(var_name)
            if op == ":-":
                return current if current else default
            if op == "-":
                return current if current is not None else default
            if op in (":?", "?"):
                return current if current else ""
            return current if current is not None else ""

        return _VAR_RE.sub(_repl, value)
    if isinstance(value, list):
        return [_expand_compose_vars(item, env) for item in value]
    if isinstance(value, dict):
        return {k: _expand_compose_vars(v, env) for k, v in value.items()}
    return value


def _normalize_env(raw_env: Any) -> dict[str, str]:
    if raw_env is None:
        return {}
    if isinstance(raw_env, dict):
        return {str(k): "" if v is None else str(v) for k, v in raw_env.items()}
    if isinstance(raw_env, list):
        out: dict[str, str] = {}
        for item in raw_env:
            text = str(item)
            if "=" in text:
                k, v = text.split("=", 1)
                out[k] = v
            else:
                out[text] = ""
        return out
    return {}


def _normalize_networks(raw_nets: Any) -> dict[str, Any]:
    if raw_nets is None:
        return {}
    if isinstance(raw_nets, dict):
        return {str(k): (dict(v) if isinstance(v, dict) else {}) for k, v in raw_nets.items()}
    if isinstance(raw_nets, list):
        return {str(item): {} for item in raw_nets}
    return {}


def _normalize_depends_on(raw_deps: Any) -> dict[str, Any]:
    if raw_deps is None:
        return {}
    if isinstance(raw_deps, dict):
        return {str(k): copy.deepcopy(v) for k, v in raw_deps.items()}
    if isinstance(raw_deps, list):
        return {str(item): {"condition": "service_started"} for item in raw_deps}
    return {}


def _volume_target(entry: Any) -> str | None:
    if isinstance(entry, dict):
        target = entry.get("target")
        return str(target) if target is not None else None
    if isinstance(entry, str):
        parts = entry.split(":")
        if len(parts) >= 2:
            return parts[1]
        return parts[0]
    return None


def _merge_service(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for key, val in override.items():
        if key == "environment":
            env_merged = _normalize_env(merged.get("environment"))
            env_merged.update(_normalize_env(val))
            merged["environment"] = env_merged
        elif key == "networks":
            nets_merged = _normalize_networks(merged.get("networks"))
            nets_merged.update(_normalize_networks(val))
            merged["networks"] = nets_merged
        elif key == "depends_on":
            deps_merged = _normalize_depends_on(merged.get("depends_on"))
            deps_merged.update(_normalize_depends_on(val))
            merged["depends_on"] = deps_merged
        elif key == "volumes":
            existing = list(merged.get("volumes") or [])
            incoming = list(val or [])
            by_target: dict[str, int] = {}
            for idx, item in enumerate(existing):
                tgt = _volume_target(item)
                if tgt:
                    by_target[tgt] = idx
            for item in incoming:
                tgt = _volume_target(item)
                if tgt and tgt in by_target:
                    existing[by_target[tgt]] = copy.deepcopy(item)
                else:
                    if tgt:
                        by_target[tgt] = len(existing)
                    existing.append(copy.deepcopy(item))
            merged["volumes"] = existing
        elif key in {"ports", "devices", "security_opt", "cap_drop", "cap_add", "tmpfs", "device_cgroup_rules"}:
            existing_list = list(merged.get(key) or [])
            for item in list(val or []):
                if item not in existing_list:
                    existing_list.append(copy.deepcopy(item))
            merged[key] = existing_list
        elif isinstance(val, dict) and isinstance(merged.get(key), dict):
            sub = copy.deepcopy(merged[key])
            sub.update(copy.deepcopy(val))
            merged[key] = sub
        else:
            merged[key] = copy.deepcopy(val)
    return merged


def render_compose_via_yaml(
    compose_dir: Path,
    files: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Parse and merge Compose YAML files without requiring the Docker CLI."""
    effective_env = dict(os.environ if env is None else env)
    merged: dict[str, Any] = {"services": {}, "networks": {}, "volumes": {}}
    for rel in files:
        path = Path(rel)
        if not path.is_absolute():
            path = compose_dir / path
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, dict):
            raise ValueError(f"Compose file {path} did not parse to a YAML mapping")
        expanded = _expand_compose_vars(raw, effective_env)
        for svc_name, svc_cfg in (expanded.get("services") or {}).items():
            if not isinstance(svc_cfg, dict):
                continue
            if svc_name in merged["services"]:
                merged["services"][svc_name] = _merge_service(merged["services"][svc_name], svc_cfg)
            else:
                merged["services"][svc_name] = copy.deepcopy(svc_cfg)
        for net_name, net_cfg in (expanded.get("networks") or {}).items():
            base_net = merged["networks"].get(net_name) or {}
            merged["networks"][net_name] = {**base_net, **(net_cfg or {})}
        for vol_name, vol_cfg in (expanded.get("volumes") or {}).items():
            base_vol = merged["volumes"].get(vol_name) or {}
            merged["volumes"][vol_name] = {**base_vol, **(vol_cfg or {})}
    return merged


def render_compose_via_docker(
    compose_dir: Path,
    files: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Render Compose overlays using ``docker compose --profile "*" config --format json``."""
    cmd = ["docker", "compose", "--profile", "*"]
    for rel in files:
        cmd.extend(["-f", str(rel)])
    cmd.extend(["config", "--format", "json"])
    proc_env = dict(os.environ if env is None else env)
    proc = subprocess.run(
        cmd,
        cwd=str(compose_dir),
        env=proc_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"docker compose config failed for {list(files)}: {proc.stderr.strip() or proc.stdout.strip()}"
        )
    data = json.loads(proc.stdout)
    if not isinstance(data, dict):
        raise RuntimeError("docker compose config returned non-object JSON")
    return data


def load_compose_target(
    compose_dir: Path,
    files: Sequence[str],
    *,
    use_docker: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], str]:
    """Load rendered Compose config via Docker Compose or YAML fallback."""
    if use_docker is True:
        return render_compose_via_docker(compose_dir, files, env=env), "docker-compose"
    if use_docker is False:
        return render_compose_via_yaml(compose_dir, files, env=env), "yaml-fallback"
    if docker_compose_available():
        return render_compose_via_docker(compose_dir, files, env=env), "docker-compose"
    return render_compose_via_yaml(compose_dir, files, env=env), "yaml-fallback"


def _parse_port_entry(entry: Any) -> tuple[str | None, int | None, int | None, str]:
    """Parse a Compose short- or long-form port mapping into (host_ip, published, target, proto)."""
    if isinstance(entry, dict):
        host_ip = entry.get("host_ip")
        host_ip_str = str(host_ip) if host_ip not in (None, "") else None
        published_raw = entry.get("published")
        target_raw = entry.get("target")
        proto = str(entry.get("protocol") or "tcp").lower()
        published_int = int(published_raw) if published_raw is not None and str(published_raw).isdigit() else None
        target_int = int(target_raw) if target_raw is not None and str(target_raw).isdigit() else None
        return host_ip_str, published_int, target_int, proto

    text = str(entry).strip()
    proto = "tcp"
    if "/" in text:
        text, proto = text.rsplit("/", 1)
        proto = proto.lower()

    host_ip_str = None
    published_str: str | None = None
    target_str: str | None = None

    if text.startswith("["):
        # IPv6 host binding: [::1]:8000:8000
        end = text.find("]")
        if end != -1:
            host_ip_str = text[1:end]
            rest = text[end + 1 :].lstrip(":")
            parts = rest.split(":")
            if len(parts) == 2:
                published_str, target_str = parts
            elif len(parts) == 1:
                published_str = target_str = parts[0]
    else:
        parts = text.split(":")
        if len(parts) == 3:
            host_ip_str, published_str, target_str = parts
        elif len(parts) == 2:
            published_str, target_str = parts
        elif len(parts) == 1:
            published_str = target_str = parts[0]

    published_int = int(published_str) if published_str and published_str.isdigit() else None
    target_int = int(target_str) if target_str and target_str.isdigit() else None
    return host_ip_str, published_int, target_int, proto


def _parse_mount_entry(entry: Any) -> tuple[str | None, bool]:
    """Return ``(target_path, is_read_only)`` for a Compose volume mount."""
    if isinstance(entry, dict):
        target = entry.get("target")
        return (str(target) if target is not None else None), bool(entry.get("read_only"))
    if isinstance(entry, str):
        parts = entry.split(":")
        if len(parts) == 1:
            return parts[0], False
        target = parts[1]
        flags = set(parts[2].split(",")) if len(parts) >= 3 else set()
        return target, ("ro" in flags)
    return None, False


def _is_first_party_image(image: str) -> bool:
    return any(image.startswith(prefix) for prefix in FIRST_PARTY_IMAGE_PREFIXES)


def _check_published_ports(
    target: str, svc_name: str, svc: Mapping[str, Any], findings: list[AuditFinding]
) -> None:
    ports = svc.get("ports") or []
    for entry in ports:
        host_ip, published, target_port, proto = _parse_port_entry(entry)
        is_loopback = host_ip in LOOPBACK_HOSTS

        if svc_name in DATASTORE_SERVICES:
            findings.append(
                AuditFinding(
                    target=target,
                    service=svc_name,
                    rule="published_ports",
                    severity="error",
                    message=f"Datastore service {svc_name!r} must not publish host port {entry!r}",
                )
            )
            continue

        if published in FORBIDDEN_HOST_PORTS or target_port in FORBIDDEN_HOST_PORTS:
            findings.append(
                AuditFinding(
                    target=target,
                    service=svc_name,
                    rule="published_ports",
                    severity="error",
                    message=f"Forbidden datastore port published on {svc_name!r}: {entry!r}",
                )
            )
            continue

        if svc_name == "nginx" and published == 8443 and target_port == 8443 and proto == "tcp":
            continue
        if svc_name == "api" and published == 8000 and target_port == 8000 and proto == "tcp":
            if not is_loopback:
                findings.append(
                    AuditFinding(
                        target=target,
                        service=svc_name,
                        rule="published_ports",
                        severity="error",
                        message=f"API port 8000 must bind to loopback (127.0.0.1), found {entry!r}",
                    )
                )
            continue
        if (
            svc_name == "mediamtx"
            and "whep" in (svc.get("profiles") or [])
            and published == 8189
            and target_port == 8189
            and proto in {"udp", "tcp"}
        ):
            continue

        findings.append(
            AuditFinding(
                target=target,
                service=svc_name,
                rule="published_ports",
                severity="error",
                message=f"Unexpected published port on {svc_name!r}: {entry!r}",
            )
        )


def _check_container_hardening(
    target: str, svc_name: str, svc: Mapping[str, Any], findings: list[AuditFinding]
) -> None:
    if svc.get("privileged") is True:
        findings.append(
            AuditFinding(
                target=target,
                service=svc_name,
                rule="container_hardening",
                severity="error",
                message=f"Service {svc_name!r} must not run with privileged: true",
            )
        )
    if str(svc.get("network_mode") or "").lower() == "host":
        findings.append(
            AuditFinding(
                target=target,
                service=svc_name,
                rule="container_hardening",
                severity="error",
                message=f"Service {svc_name!r} must not use network_mode: host",
            )
        )
    if svc.get("read_only") is not True:
        findings.append(
            AuditFinding(
                target=target,
                service=svc_name,
                rule="container_hardening",
                severity="error",
                message=f"Service {svc_name!r} must set read_only: true",
            )
        )

    sec_opts = [str(opt).strip().lower() for opt in (svc.get("security_opt") or [])]
    if "no-new-privileges:true" not in sec_opts:
        findings.append(
            AuditFinding(
                target=target,
                service=svc_name,
                rule="container_hardening",
                severity="error",
                message=f"Service {svc_name!r} must include security_opt no-new-privileges:true",
            )
        )

    cap_drop = {str(c).strip().upper() for c in (svc.get("cap_drop") or [])}
    if "ALL" not in cap_drop:
        findings.append(
            AuditFinding(
                target=target,
                service=svc_name,
                rule="container_hardening",
                severity="error",
                message=f"Service {svc_name!r} must drop all capabilities (cap_drop: [ALL])",
            )
        )

    cap_add = {str(c).strip().upper() for c in (svc.get("cap_add") or [])}
    if cap_add:
        allowed = ALLOWED_INIT_INFRA_CAPS.get(svc_name, frozenset())
        disallowed = sorted(cap_add - allowed)
        if disallowed:
            findings.append(
                AuditFinding(
                    target=target,
                    service=svc_name,
                    rule="container_hardening",
                    severity="error",
                    message=(
                        f"Service {svc_name!r} adds disallowed Linux capabilities: {disallowed}"
                    ),
                )
            )


def _check_network_isolation(
    target: str, config: Mapping[str, Any], findings: list[AuditFinding]
) -> None:
    networks = config.get("networks") or {}
    transient_net = networks.get("transient")
    if not isinstance(transient_net, Mapping) or transient_net.get("internal") is not True:
        findings.append(
            AuditFinding(
                target=target,
                service="networks.transient",
                rule="network_isolation",
                severity="error",
                message="Network 'transient' must exist and set internal: true",
            )
        )

    services = config.get("services") or {}
    if "nginx" in services:
        nginx_nets = set(_normalize_networks(services["nginx"].get("networks")).keys())
        if "backend" in nginx_nets or "transient" in nginx_nets:
            findings.append(
                AuditFinding(
                    target=target,
                    service="nginx",
                    rule="network_isolation",
                    severity="error",
                    message=f"nginx must only join 'frontend', found networks={sorted(nginx_nets)}",
                )
            )
    for ds in ("redis", "postgres"):
        if ds in services:
            ds_nets = set(_normalize_networks(services[ds].get("networks")).keys())
            if "frontend" in ds_nets:
                findings.append(
                    AuditFinding(
                        target=target,
                        service=ds,
                        rule="network_isolation",
                        severity="error",
                        message=f"Datastore {ds!r} must not join 'frontend' network",
                    )
                )
    if "redis-transient" in services:
        rt_nets = set(_normalize_networks(services["redis-transient"].get("networks")).keys())
        if rt_nets != {"transient"}:
            findings.append(
                AuditFinding(
                    target=target,
                    service="redis-transient",
                    rule="network_isolation",
                    severity="error",
                    message=f"redis-transient must join only 'transient', found {sorted(rt_nets)}",
                )
            )


def _check_api_readonly_evidence_mounts(
    target: str, services: Mapping[str, Any], findings: list[AuditFinding]
) -> None:
    api = services.get("api")
    if not isinstance(api, Mapping):
        return
    mounts: dict[str, bool] = {}
    for entry in api.get("volumes") or []:
        mount_target, is_ro = _parse_mount_entry(entry)
        if mount_target:
            mounts[mount_target] = is_ro
    for required_ro in ("/mnt/sentinel-data/clips", "/mnt/sentinel-data/timelapses"):
        if required_ro not in mounts:
            findings.append(
                AuditFinding(
                    target=target,
                    service="api",
                    rule="api_readonly_evidence",
                    severity="error",
                    message=f"api service is missing read-only evidence mount {required_ro!r}",
                )
            )
        elif not mounts[required_ro]:
            findings.append(
                AuditFinding(
                    target=target,
                    service="api",
                    rule="api_readonly_evidence",
                    severity="error",
                    message=f"api service mounts evidence directory {required_ro!r} writable (must be read_only: true)",
                )
            )


def _check_image_digest_pinning(
    target: str, svc_name: str, svc: Mapping[str, Any], findings: list[AuditFinding]
) -> None:
    image = svc.get("image")
    if not isinstance(image, str) or not image.strip():
        return
    image = image.strip()
    if _is_first_party_image(image):
        return
    if not _DIGEST_RE.search(image):
        findings.append(
            AuditFinding(
                target=target,
                service=svc_name,
                rule="image_digest_pinning",
                severity="error",
                message=f"Third-party image on {svc_name!r} is not pinned by @sha256 digest: {image!r}",
            )
        )


def _check_secrets_hygiene(
    target: str, svc_name: str, svc: Mapping[str, Any], findings: list[AuditFinding]
) -> None:
    env = _normalize_env(svc.get("environment"))
    for key, val in env.items():
        lowered = val.lower()
        for bad in PLACEHOLDER_SECRET_SUBSTRINGS:
            if bad in lowered:
                findings.append(
                    AuditFinding(
                        target=target,
                        service=svc_name,
                        rule="no_weak_or_plaintext_secrets",
                        severity="error",
                        message=f"Hardcoded placeholder secret in {svc_name!r} env {key!r}",
                    )
                )
                break
        if key == "POSTGRES_PASSWORD" and val:
            findings.append(
                AuditFinding(
                    target=target,
                    service=svc_name,
                    rule="no_weak_or_plaintext_secrets",
                    severity="error",
                    message="Use POSTGRES_PASSWORD_FILE instead of plaintext POSTGRES_PASSWORD",
                )
            )
        if key in CREDENTIAL_URL_ENV_KEYS and val:
            parsed = urlsplit(val)
            if parsed.password:
                findings.append(
                    AuditFinding(
                        target=target,
                        service=svc_name,
                        rule="no_weak_or_plaintext_secrets",
                        severity="error",
                        message=f"Plaintext password embedded in {svc_name!r} env URL {key!r}; use *_PASSWORD_FILE",
                    )
                )

    for field in ("entrypoint", "command"):
        raw = svc.get(field)
        if raw is None:
            continue
        text = " ".join(str(x) for x in raw) if isinstance(raw, list) else str(raw)
        if "--requirepass" in text:
            findings.append(
                AuditFinding(
                    target=target,
                    service=svc_name,
                    rule="no_weak_or_plaintext_secrets",
                    severity="error",
                    message=f"Service {svc_name!r} passes --requirepass on argv (leaks to /proc/pid/cmdline)",
                )
            )


def audit_compose_config(target: str, config: Mapping[str, Any]) -> list[AuditFinding]:
    """Audit a rendered Compose dictionary against all Sentinel isolation invariants."""
    findings: list[AuditFinding] = []
    services = config.get("services") or {}
    if not isinstance(services, Mapping) or not services:
        findings.append(
            AuditFinding(
                target=target,
                service="*",
                rule="compose_structure",
                severity="error",
                message="Rendered Compose configuration contains no services",
            )
        )
        return findings

    for svc_name, svc in sorted(services.items()):
        if not isinstance(svc, Mapping):
            continue
        _check_published_ports(target, svc_name, svc, findings)
        _check_container_hardening(target, svc_name, svc, findings)
        _check_image_digest_pinning(target, svc_name, svc, findings)
        _check_secrets_hygiene(target, svc_name, svc, findings)

    _check_network_isolation(target, config, findings)
    _check_api_readonly_evidence_mounts(target, services, findings)
    return findings


def audit_target(
    compose_dir: Path,
    target_name: str,
    files: Sequence[str],
    *,
    use_docker: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Render and audit a single named Compose target."""
    config, renderer = load_compose_target(compose_dir, files, use_docker=use_docker, env=env)
    findings = audit_compose_config(target_name, config)
    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity == "warning"]
    services = sorted((config.get("services") or {}).keys())
    return {
        "target": target_name,
        "files": list(files),
        "renderer": renderer,
        "ok": len(errors) == 0,
        "services": services,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "findings": [f.to_dict() for f in findings],
    }


def audit_all_targets(
    compose_dir: Path = ROOT,
    *,
    targets: Sequence[str] | None = None,
    use_docker: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Audit all selected supported Compose targets and return a consolidated report."""
    selected = list(targets) if targets else list(SUPPORTED_TARGETS.keys())
    unknown = [t for t in selected if t not in SUPPORTED_TARGETS]
    if unknown:
        raise ValueError(f"Unknown deployment targets: {unknown}. Supported: {sorted(SUPPORTED_TARGETS)}")

    target_reports: dict[str, Any] = {}
    total_errors = 0
    total_warnings = 0
    renderers: set[str] = set()
    for name in selected:
        report = audit_target(
            compose_dir,
            name,
            SUPPORTED_TARGETS[name],
            use_docker=use_docker,
            env=env,
        )
        target_reports[name] = report
        total_errors += report["error_count"]
        total_warnings += report["warning_count"]
        renderers.add(report["renderer"])

    return {
        "ok": total_errors == 0,
        "compose_dir": str(compose_dir),
        "targets_checked": selected,
        "renderers": sorted(renderers),
        "summary": {
            "total_targets": len(selected),
            "passed_targets": sum(1 for r in target_reports.values() if r["ok"]),
            "error_count": total_errors,
            "warning_count": total_warnings,
        },
        "targets": target_reports,
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Audit Sentinel Docker Compose targets for container and network isolation invariants."
    )
    parser.add_argument(
        "--compose-dir",
        type=Path,
        default=ROOT,
        help="Directory containing docker-compose*.yml files (default: repo root).",
    )
    parser.add_argument(
        "--targets",
        nargs="+",
        choices=sorted(SUPPORTED_TARGETS.keys()),
        default=None,
        help="Specific targets to audit (default: all supported targets).",
    )
    parser.add_argument(
        "--no-docker",
        action="store_true",
        help="Force YAML fallback parser instead of calling `docker compose config`.",
    )
    parser.add_argument(
        "--require-docker",
        action="store_true",
        help="Require `docker compose config` (fail instead of falling back to YAML).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON report.",
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.no_docker and args.require_docker:
        print("Cannot combine --no-docker and --require-docker", file=sys.stderr)
        return 2
    use_docker: bool | None = None
    if args.no_docker:
        use_docker = False
    elif args.require_docker:
        use_docker = True

    report = audit_all_targets(args.compose_dir, targets=args.targets, use_docker=use_docker)
    if args.as_json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        summary = report["summary"]
        print(
            f"[{status}] Audited {summary['total_targets']} targets "
            f"({summary['passed_targets']} passed, {summary['error_count']} errors, "
            f"{summary['warning_count']} warnings; renderers={','.join(report['renderers'])})"
        )
        for name, target_report in report["targets"].items():
            mark = "OK" if target_report["ok"] else "FAIL"
            print(
                f"  - {name}: {mark} ({len(target_report['services'])} services, "
                f"{target_report['error_count']} errors)"
            )
            for finding in target_report["findings"]:
                print(
                    f"      [{finding['severity'].upper()}] {finding['service']} "
                    f"({finding['rule']}): {finding['message']}"
                )
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
