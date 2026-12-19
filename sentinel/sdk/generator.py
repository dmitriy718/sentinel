"""OpenAPI-driven Client SDK Generator (Python, TypeScript, Go) for Sentinel AI."""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import zipfile
from pathlib import Path
from typing import Any

from sentinel.version import API_VERSION, __version__

logger = logging.getLogger("sentinel.sdk")

# Core OpenAPI component schemas emitted into all generated typed SDKs.
# Referenced sub-schemas ($ref) are resolved automatically in topological order.
CORE_OPENAPI_SCHEMAS: tuple[str, ...] = (
    "ServiceStatusResponse",
    "SystemHealthResponse",
    "SystemStatsResponse",
    "CameraCreate",
    "CameraResponse",
    "AlertResponse",
    "AlertDetailResponse",
    "IncidentCreate",
    "IncidentUpdate",
    "IncidentResponse",
    "IncidentListResponse",
    "LoginRequest",
    "RefreshRequest",
    "TokenResponse",
    "UserResponse",
    "StreamTicketRequest",
    "OperationResult",
    "DurableJobResponse",
    "DurableJobListResponse",
)

# Fields that must remain optional/nullable in client models to accommodate
# credential redaction or omission by API responses.
_OPTIONAL_FIELD_OVERRIDES: dict[tuple[str, str], bool] = {
    ("CameraResponse", "source_uri"): True,
}

_GO_INITIALISMS: dict[str, str] = {
    "id": "ID",
    "ids": "IDs",
    "uri": "URI",
    "url": "URL",
    "fps": "FPS",
    "cpu": "CPU",
    "gpu": "GPU",
    "api": "API",
    "sha256": "SHA256",
    "vlm": "VLM",
    "mb": "MB",
    "gb": "GB",
    "ws": "WS",
    "c2pa": "C2PA",
    "ota": "OTA",
    "s": "S",
    "c": "C",
}

_HTTP_METHODS: tuple[str, ...] = (
    "delete",
    "get",
    "head",
    "options",
    "patch",
    "post",
    "put",
)


def _extract_ref_name(ref: str) -> str:
    return ref.rsplit("/", 1)[-1]


def _collect_refs(node: Any, out: list[str]) -> None:
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/components/schemas/"):
            out.append(_extract_ref_name(ref))
        for value in node.values():
            _collect_refs(value, out)
    elif isinstance(node, list):
        for item in node:
            _collect_refs(item, out)


def _topological_schema_order(
    schemas: dict[str, Any],
    roots: tuple[str, ...] = CORE_OPENAPI_SCHEMAS,
) -> list[str]:
    """Return root schemas and their transitive $ref dependencies, deps first."""
    ordered: list[str] = []
    visited: set[str] = set()
    visiting: set[str] = set()

    def visit(name: str) -> None:
        if name in visited or name in visiting or name not in schemas:
            return
        visiting.add(name)
        refs: list[str] = []
        _collect_refs(schemas[name], refs)
        for dep in refs:
            visit(dep)
        visiting.remove(name)
        visited.add(name)
        ordered.append(name)

    for root in roots:
        visit(root)
    return ordered


def _unwrap_nullable(prop: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Unwrap OpenAPI 3.1 anyOf/oneOf nullable wrappers into (inner_schema, is_nullable)."""
    if prop.get("nullable") is True:
        return prop, True
    for union_key in ("anyOf", "oneOf"):
        variants = prop.get(union_key)
        if isinstance(variants, list) and variants:
            non_null = [v for v in variants if v != {"type": "null"}]
            has_null = len(non_null) < len(variants)
            if len(non_null) == 1:
                inner = dict(non_null[0])
                if "default" in prop and "default" not in inner:
                    inner["default"] = prop["default"]
                return inner, has_null
            return prop, has_null
    return prop, False


def _py_type(prop: dict[str, Any], known_schemas: set[str]) -> tuple[str, bool]:
    """Map an OpenAPI property schema to a Python typing annotation and nullability flag."""
    inner, is_nullable = _unwrap_nullable(prop)
    if "$ref" in inner:
        name = _extract_ref_name(str(inner["$ref"]))
        base = name if name in known_schemas else "Dict[str, Any]"
        return (f"Optional[{base}]" if is_nullable else base), is_nullable

    schema_type = inner.get("type")
    if isinstance(schema_type, list):
        non_null = [t for t in schema_type if t != "null"]
        is_nullable = is_nullable or ("null" in schema_type)
        schema_type = non_null[0] if len(non_null) == 1 else None

    if schema_type == "string":
        base = "str"
    elif schema_type == "integer":
        base = "int"
    elif schema_type == "number":
        base = "float"
    elif schema_type == "boolean":
        base = "bool"
    elif schema_type == "array":
        item_schema = inner.get("items") or {}
        item_t, _ = _py_type(item_schema, known_schemas)
        base = f"List[{item_t}]"
    elif schema_type == "object":
        addl = inner.get("additionalProperties")
        if isinstance(addl, dict):
            val_t, _ = _py_type(addl, known_schemas)
            base = f"Dict[str, {val_t}]"
        else:
            base = "Dict[str, Any]"
    else:
        base = "Any"

    if is_nullable and base != "Any":
        return f"Optional[{base}]", True
    return base, is_nullable


def _ts_type(prop: dict[str, Any], known_schemas: set[str]) -> tuple[str, bool]:
    """Map an OpenAPI property schema to a TypeScript type expression and nullability flag."""
    inner, is_nullable = _unwrap_nullable(prop)
    if "$ref" in inner:
        name = _extract_ref_name(str(inner["$ref"]))
        base = name if name in known_schemas else "Record<string, unknown>"
        return (f"{base} | null" if is_nullable else base), is_nullable

    enum_vals = inner.get("enum")
    if isinstance(enum_vals, list) and enum_vals and all(isinstance(v, str) for v in enum_vals):
        base = " | ".join(json.dumps(v) for v in enum_vals)
        return (f"{base} | null" if is_nullable else base), is_nullable

    schema_type = inner.get("type")
    if isinstance(schema_type, list):
        non_null = [t for t in schema_type if t != "null"]
        is_nullable = is_nullable or ("null" in schema_type)
        schema_type = non_null[0] if len(non_null) == 1 else None

    if schema_type == "string":
        base = "string"
    elif schema_type in ("integer", "number"):
        base = "number"
    elif schema_type == "boolean":
        base = "boolean"
    elif schema_type == "array":
        item_schema = inner.get("items") or {}
        item_t, _ = _ts_type(item_schema, known_schemas)
        if "|" in item_t:
            base = f"({item_t})[]"
        else:
            base = f"{item_t}[]"
    elif schema_type == "object":
        addl = inner.get("additionalProperties")
        if isinstance(addl, dict):
            val_t, _ = _ts_type(addl, known_schemas)
            base = f"Record<string, {val_t}>"
        else:
            base = "Record<string, unknown>"
    else:
        base = "unknown"

    if is_nullable and base != "unknown":
        return f"{base} | null", True
    return base, is_nullable


def _go_field_name(prop_name: str) -> str:
    """Convert snake_case JSON property names to idiomatic exported Go identifiers."""
    parts = [p for p in re.split(r"[^a-zA-Z0-9]+", prop_name) if p]
    if not parts:
        return "Value"
    rendered: list[str] = []
    for part in parts:
        low = part.lower()
        if low in _GO_INITIALISMS:
            rendered.append(_GO_INITIALISMS[low])
        else:
            rendered.append(part[:1].upper() + part[1:])
    ident = "".join(rendered)
    if ident[0].isdigit():
        ident = "F" + ident
    return ident


def _go_type(
    prop: dict[str, Any],
    known_schemas: set[str],
    *,
    force_non_pointer_scalar: bool = False,
) -> tuple[str, bool]:
    """Map an OpenAPI property schema to a Go type expression and nullability flag."""
    inner, is_nullable = _unwrap_nullable(prop)
    if "$ref" in inner:
        name = _extract_ref_name(str(inner["$ref"]))
        if name in known_schemas:
            return (f"*{name}" if is_nullable else name), is_nullable
        return "map[string]any", is_nullable

    schema_type = inner.get("type")
    if isinstance(schema_type, list):
        non_null = [t for t in schema_type if t != "null"]
        is_nullable = is_nullable or ("null" in schema_type)
        schema_type = non_null[0] if len(non_null) == 1 else None

    if schema_type == "string":
        base = "string"
        scalar = True
    elif schema_type == "integer":
        base = "int"
        scalar = True
    elif schema_type == "number":
        base = "float64"
        scalar = True
    elif schema_type == "boolean":
        base = "bool"
        scalar = True
    elif schema_type == "array":
        item_schema = inner.get("items") or {}
        item_t, _ = _go_type(item_schema, known_schemas, force_non_pointer_scalar=True)
        base = f"[]{item_t}"
        scalar = False
    elif schema_type == "object":
        addl = inner.get("additionalProperties")
        if isinstance(addl, dict):
            val_t, _ = _go_type(addl, known_schemas, force_non_pointer_scalar=True)
            base = f"map[string]{val_t}"
        else:
            base = "map[string]any"
        scalar = False
    else:
        base = "any"
        scalar = False

    if is_nullable and scalar and not force_non_pointer_scalar:
        return f"*{base}", True
    return base, is_nullable


def _py_default_repr(default: Any, py_type_str: str) -> str:
    if default is None:
        return "None"
    if isinstance(default, bool):
        return "True" if default else "False"
    if isinstance(default, (int, float)):
        return repr(default)
    if isinstance(default, str):
        return json.dumps(default)
    if isinstance(default, list):
        if not default:
            return "Field(default_factory=list)"
        return f"Field(default_factory=lambda: {default!r})"
    if isinstance(default, dict):
        if not default:
            return "Field(default_factory=dict)"
        return f"Field(default_factory=lambda: {default!r})"
    return "None"


class SDKGenerator:
    """Generates official typed SDKs (Python, TypeScript, Go) from Sentinel OpenAPI schemas."""

    def __init__(
        self,
        output_dir: Path | None = None,
        openapi_schema: dict[str, Any] | None = None,
    ) -> None:
        self.output_dir = output_dir or (Path(__file__).parent.parent.parent / "sdks")
        self._openapi_schema = openapi_schema

    def _resolve_openapi_schema(
        self, openapi_schema: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        if openapi_schema is not None:
            return openapi_schema
        if self._openapi_schema is not None:
            return self._openapi_schema
        from sentinel.main import app

        return app.openapi()

    def canonical_openapi_json(
        self, openapi_schema: dict[str, Any] | None = None
    ) -> str:
        """Return deterministic UTF-8 JSON representation of the authoritative OpenAPI schema."""
        schema = self._resolve_openapi_schema(openapi_schema)
        return json.dumps(schema, sort_keys=True, indent=2) + "\n"

    def compute_openapi_sha256(
        self, openapi_schema: dict[str, Any] | None = None
    ) -> str:
        """Return the SHA-256 hex digest of the canonical OpenAPI schema JSON."""
        raw = self.canonical_openapi_json(openapi_schema).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def build_schema_manifest(
        self, openapi_schema: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """Build a deterministic manifest of every OpenAPI path and HTTP method."""
        schema = self._resolve_openapi_schema(openapi_schema)
        manifest: list[dict[str, Any]] = []
        paths = schema.get("paths") or {}
        for path in sorted(paths.keys()):
            path_item = paths[path]
            if not isinstance(path_item, dict):
                continue
            for method in _HTTP_METHODS:
                op = path_item.get(method)
                if not isinstance(op, dict):
                    continue
                manifest.append(
                    {
                        "path": path,
                        "method": method.upper(),
                        "operation_id": str(op.get("operationId") or ""),
                        "summary": str(op.get("summary") or ""),
                        "tags": [str(t) for t in (op.get("tags") or [])],
                    }
                )
        return manifest

    def get_metadata(
        self, openapi_schema: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Return version, schema digest, and surface telemetry for the authoritative schema."""
        schema = self._resolve_openapi_schema(openapi_schema)
        openapi_json = self.canonical_openapi_json(schema)
        openapi_sha256 = hashlib.sha256(openapi_json.encode("utf-8")).hexdigest()
        paths = schema.get("paths") or {}
        schemas = (schema.get("components") or {}).get("schemas") or {}
        return {
            "sdk_version": __version__,
            "api_version": API_VERSION,
            "openapi_version": str(schema.get("openapi") or "3.1.0"),
            "openapi_sha256": openapi_sha256,
            "total_paths": len(paths),
            "total_schemas": len(schemas),
        }

    def _inspect_contracts(self, schema: dict[str, Any]) -> dict[str, Any]:
        """Derive live endpoint contracts from OpenAPI paths."""
        paths = schema.get("paths") or {}
        stream_ticket_path = "/api/stream/ticket"
        if stream_ticket_path not in paths:
            for p, item in paths.items():
                if "ticket" in p and isinstance(item, dict) and "post" in item:
                    stream_ticket_path = p
                    break

        alerts_get = (paths.get("/api/alerts") or {}).get("get") or {}
        alerts_200 = (
            ((alerts_get.get("responses") or {}).get("200") or {})
            .get("content", {})
            .get("application/json", {})
            .get("schema", {})
        )
        alerts_returns_list = alerts_200.get("type") == "array"

        incidents_get = (paths.get("/api/incidents") or {}).get("get") or {}
        incidents_200 = (
            ((incidents_get.get("responses") or {}).get("200") or {})
            .get("content", {})
            .get("application/json", {})
            .get("schema", {})
        )
        incidents_ref = str(incidents_200.get("$ref") or "")
        incidents_envelope = incidents_ref.endswith("/IncidentListResponse")

        return {
            "stream_ticket_path": stream_ticket_path,
            "alerts_returns_list": alerts_returns_list,
            "incidents_envelope": incidents_envelope,
        }

    def _render_python_models(
        self,
        schema: dict[str, Any],
        openapi_sha256: str,
        manifest: list[dict[str, Any]],
    ) -> str:
        components = (schema.get("components") or {}).get("schemas") or {}
        ordered_names = _topological_schema_order(components)
        known_schemas = set(ordered_names)

        lines: list[str] = [
            '"""Auto-generated Pydantic v2 models derived from Sentinel OpenAPI schema."""',
            "from __future__ import annotations",
            "",
            "from typing import Any, Dict, List, Optional",
            "",
            "from pydantic import BaseModel, ConfigDict, Field",
            "",
            f'SDK_VERSION = "{__version__}"',
            f'API_VERSION = "{API_VERSION}"',
            f'OPENAPI_SHA256 = "{openapi_sha256}"',
            "",
            "",
            "class SentinelModel(BaseModel):",
            '    """Base model ignoring unknown forward-compatible server fields."""',
            "",
            '    model_config = ConfigDict(extra="ignore")',
            "",
        ]

        for name in ordered_names:
            defn = components[name]
            props = defn.get("properties") or {}
            required_set = set(defn.get("required") or [])
            lines.append("")
            lines.append(f"class {name}(SentinelModel):")
            doc = defn.get("description") or f"Generated from OpenAPI schema ``{name}``."
            lines.append(f'    """{doc}"""')
            lines.append("")
            if not props:
                lines.append("    pass")
                continue

            # Emit required fields before optional/defaulted fields.
            req_fields: list[str] = []
            opt_fields: list[str] = []
            for prop_name, prop_schema in props.items():
                force_opt = _OPTIONAL_FIELD_OVERRIDES.get((name, prop_name), False)
                py_t, is_nullable = _py_type(prop_schema, known_schemas)
                is_req = (prop_name in required_set) and not force_opt and ("default" not in prop_schema)
                if force_opt and not py_t.startswith("Optional[") and py_t != "Any":
                    py_t = f"Optional[{py_t}]"
                if is_req:
                    req_fields.append(f"    {prop_name}: {py_t}")
                else:
                    if not py_t.startswith("Optional[") and py_t != "Any" and "default" not in prop_schema:
                        py_t = f"Optional[{py_t}]"
                    default_val = None if force_opt else prop_schema.get("default")
                    default_expr = _py_default_repr(default_val, py_t)
                    opt_fields.append(f"    {prop_name}: {py_t} = {default_expr}")
            lines.extend(req_fields)
            lines.extend(opt_fields)

        lines.extend(
            [
                "",
                "",
                "class StreamTicket(SentinelModel):",
                '    """Short-lived stream authorization ticket returned by POST /api/stream/ticket."""',
                "",
                "    ticket: str",
                "    expires_in: int = 60",
                "",
                "",
                "class VersionCompatibility(SentinelModel):",
                '    """Result of comparing SDK API contract version against live server headers/status."""',
                "",
                "    compatible: bool",
                "    exact_api_match: bool",
                "    sdk_version: str",
                "    sdk_api_version: str",
                "    server_version: str",
                "    server_api_version: Optional[str] = None",
                "    openapi_sha256: str = OPENAPI_SHA256",
                '    reason: str = ""',
                "",
                "",
                "# Canonical aliases matching public SDK contracts",
                "SystemStatus = ServiceStatusResponse",
                "Camera = CameraResponse",
                "Alert = AlertResponse",
                "Incident = IncidentResponse",
                "",
                f"SCHEMA_MANIFEST: List[Dict[str, Any]] = {json.dumps(manifest, indent=2)}",
                "",
            ]
        )
        return "\n".join(lines)

    def _render_typescript_types(
        self,
        schema: dict[str, Any],
        openapi_sha256: str,
    ) -> str:
        components = (schema.get("components") or {}).get("schemas") or {}
        ordered_names = _topological_schema_order(components)
        known_schemas = set(ordered_names)

        lines: list[str] = [
            "/* Auto-generated TypeScript types derived from Sentinel OpenAPI schema. */",
            "",
            f'export const SDK_VERSION = "{__version__}";',
            f'export const API_VERSION = "{API_VERSION}";',
            f'export const OPENAPI_SHA256 = "{openapi_sha256}";',
            "",
            "export interface SchemaEndpoint {",
            "  path: string;",
            "  method: string;",
            "  operation_id: string;",
            "  summary: string;",
            "  tags: string[];",
            "}",
            "",
        ]

        for name in ordered_names:
            defn = components[name]
            props = defn.get("properties") or {}
            required_set = set(defn.get("required") or [])
            lines.append(f"export interface {name} {{")
            for prop_name, prop_schema in props.items():
                force_opt = _OPTIONAL_FIELD_OVERRIDES.get((name, prop_name), False)
                ts_t, _is_nullable = _ts_type(prop_schema, known_schemas)
                is_req = (prop_name in required_set) and not force_opt
                if force_opt and "null" not in ts_t and ts_t != "unknown":
                    ts_t = f"{ts_t} | null"
                opt_mark = "" if is_req else "?"
                lines.append(f"  {prop_name}{opt_mark}: {ts_t};")
            lines.append("}")
            lines.append("")

        lines.extend(
            [
                "export interface StreamTicket {",
                "  ticket: string;",
                "  expires_in: number;",
                "}",
                "",
                "export interface VersionCompatibility {",
                "  compatible: boolean;",
                "  exact_api_match: boolean;",
                "  sdk_version: string;",
                "  sdk_api_version: string;",
                "  server_version: string;",
                "  server_api_version: string | null;",
                "  openapi_sha256: string;",
                "  reason: string;",
                "}",
                "",
                "export type SystemStatus = ServiceStatusResponse;",
                "export type Camera = CameraResponse;",
                "export type Alert = AlertResponse;",
                "export type Incident = IncidentResponse;",
                "",
            ]
        )
        return "\n".join(lines)

    def _render_go_types(self, schema: dict[str, Any]) -> str:
        components = (schema.get("components") or {}).get("schemas") or {}
        ordered_names = _topological_schema_order(components)
        known_schemas = set(ordered_names)

        lines: list[str] = [
            "// Code generated from authoritative Sentinel OpenAPI schema. DO NOT EDIT.",
            "package sentinel",
            "",
        ]

        for name in ordered_names:
            defn = components[name]
            props = defn.get("properties") or {}
            required_set = set(defn.get("required") or [])
            lines.append(f"type {name} struct {{")
            for prop_name, prop_schema in props.items():
                force_opt = _OPTIONAL_FIELD_OVERRIDES.get((name, prop_name), False)
                go_t, is_nullable = _go_type(
                    prop_schema,
                    known_schemas,
                    force_non_pointer_scalar=force_opt,
                )
                go_name = _go_field_name(prop_name)
                omit = ",omitempty" if (force_opt or is_nullable or prop_name not in required_set) else ""
                lines.append(f'\t{go_name} {go_t} `json:"{prop_name}{omit}"`')
            lines.append("}")
            lines.append("")

        lines.extend(
            [
                "type StreamTicket struct {",
                '\tTicket    string `json:"ticket"`',
                '\tExpiresIn int    `json:"expires_in"`',
                "}",
                "",
                "type VersionCompatibility struct {",
                '\tCompatible       bool   `json:"compatible"`',
                '\tExactAPIMatch    bool   `json:"exact_api_match"`',
                '\tSDKVersion       string `json:"sdk_version"`',
                '\tSDKAPIVersion    string `json:"sdk_api_version"`',
                '\tServerVersion    string `json:"server_version"`',
                '\tServerAPIVersion string `json:"server_api_version,omitempty"`',
                '\tOpenAPISHA256    string `json:"openapi_sha256"`',
                '\tReason           string `json:"reason"`',
                "}",
                "",
                "type SystemStatus = ServiceStatusResponse",
                "type Camera = CameraResponse",
                "type Alert = AlertResponse",
                "type Incident = IncidentResponse",
                "",
            ]
        )
        return "\n".join(lines)

    def generate_python_sdk(
        self, openapi_schema: dict[str, Any] | None = None
    ) -> dict[str, str]:
        """Generate complete typed Python async client SDK from authoritative OpenAPI."""
        schema = self._resolve_openapi_schema(openapi_schema)
        openapi_json = self.canonical_openapi_json(schema)
        openapi_sha256 = hashlib.sha256(openapi_json.encode("utf-8")).hexdigest()
        manifest = self.build_schema_manifest(schema)
        contracts = self._inspect_contracts(schema)
        stream_ticket_path = contracts["stream_ticket_path"]

        ordered_names = _topological_schema_order(
            (schema.get("components") or {}).get("schemas") or {}
        )
        exported_models = ", ".join(ordered_names)
        exported_all = ", ".join(
            f'"{n}"'
            for n in [
                "SDK_VERSION",
                "API_VERSION",
                "OPENAPI_SHA256",
                "SCHEMA_MANIFEST",
                "SentinelClient",
                "SentinelAPIError",
                "SystemStatus",
                "Camera",
                "Alert",
                "Incident",
                "StreamTicket",
                "VersionCompatibility",
                *ordered_names,
            ]
        )

        files: dict[str, str] = {}
        files["openapi.json"] = openapi_json
        files["schema_manifest.json"] = json.dumps(manifest, indent=2) + "\n"

        files["pyproject.toml"] = f"""[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "sentinel-client-python"
version = "{__version__}"
description = "Official Python Async Client for Sentinel {API_VERSION} AI Edge Vision Appliance (OpenAPI {openapi_sha256[:12]})"
readme = "README.md"
requires-python = ">=3.9"
dependencies = [
    "httpx>=0.27.0",
    "pydantic>=2.0.0",
]
"""

        files["README.md"] = f"""# Sentinel AI Python Client SDK

Official typed asynchronous Python client generated from Sentinel's authoritative OpenAPI schema.

- **SDK Version:** `{__version__}`
- **API Version:** `{API_VERSION}`
- **OpenAPI SHA-256:** `{openapi_sha256}`
- **Documented Endpoints:** `{len(manifest)}`

```python
import asyncio
from sentinel_client import SentinelClient

async def main():
    async with SentinelClient(base_url="http://localhost:8000") as client:
        await client.login("admin@sentinel.local", "Admin1234!")
        compat = await client.check_version_compatibility()
        print("Compatible:", compat.compatible, compat.server_version)
        cameras = await client.list_cameras()
        print("Active cameras:", cameras)

asyncio.run(main())
```
"""

        files["sentinel_client/__init__.py"] = f'''"""Sentinel AI Client SDK (OpenAPI-generated)."""
from sentinel_client.client import SentinelClient
from sentinel_client.errors import SentinelAPIError
from sentinel_client.models import (
    API_VERSION,
    OPENAPI_SHA256,
    SCHEMA_MANIFEST,
    SDK_VERSION,
    Alert,
    Camera,
    Incident,
    StreamTicket,
    SystemStatus,
    VersionCompatibility,
    {exported_models},
)

__version__ = SDK_VERSION

__all__ = [{exported_all}]
'''

        files["sentinel_client/errors.py"] = '''"""Typed API exceptions for the Sentinel SDK."""
from __future__ import annotations

from typing import Any, Optional


class SentinelAPIError(Exception):
    """Structured error raised for non-2xx Sentinel HTTP responses."""

    def __init__(
        self,
        status_code: int,
        detail: Any,
        request_id: Optional[str] = None,
        body: Any = None,
    ) -> None:
        self.status_code = int(status_code)
        self.detail = detail
        self.request_id = request_id
        self.body = body
        super().__init__(self._format_message())

    def _format_message(self) -> str:
        if isinstance(self.detail, list):
            parts = []
            for item in self.detail:
                if isinstance(item, dict):
                    loc = ".".join(str(p) for p in item.get("loc", []))
                    msg = str(item.get("msg", item))
                    parts.append(f"{loc}: {msg}" if loc else msg)
                else:
                    parts.append(str(item))
            detail_str = "; ".join(parts)
        else:
            detail_str = str(self.detail)
        suffix = f" [request_id={self.request_id}]" if self.request_id else ""
        return f"Sentinel API error {self.status_code}: {detail_str}{suffix}"
'''

        files["sentinel_client/models.py"] = self._render_python_models(
            schema, openapi_sha256, manifest
        )

        files["sentinel_client/client.py"] = f'''"""Asynchronous Sentinel API Client (OpenAPI-generated)."""
from __future__ import annotations

from typing import Any, AsyncIterator, Dict, List, Optional
from urllib.parse import quote, urlsplit

import httpx

from sentinel_client.errors import SentinelAPIError
from sentinel_client.models import (
    API_VERSION,
    OPENAPI_SHA256,
    SDK_VERSION,
    Alert,
    AlertDetailResponse,
    Camera,
    Incident,
    IncidentListResponse,
    StreamTicket,
    SystemStatus,
    TokenResponse,
    UserResponse,
    VersionCompatibility,
)

_STATE_CHANGING_METHODS = frozenset({{"POST", "PUT", "PATCH", "DELETE"}})


def _derive_origin(base_url: str) -> str:
    parts = urlsplit(base_url)
    if parts.scheme in ("http", "https") and parts.netloc:
        return f"{{parts.scheme}}://{{parts.netloc}}"
    return base_url.rstrip("/")


def _extract_error_payload(response: httpx.Response) -> tuple[Any, Any]:
    body: Any
    try:
        body = response.json()
    except Exception:
        body = response.text
    if isinstance(body, dict) and "detail" in body:
        return body["detail"], body
    if isinstance(body, str) and body.strip():
        return body.strip(), body
    return response.reason_phrase or f"HTTP {{response.status_code}}", body


class SentinelClient:
    """Typed async client for Sentinel API with auth refresh, CSRF Origin, and error parsing."""

    sdk_version: str = SDK_VERSION
    api_version: str = API_VERSION
    openapi_sha256: str = OPENAPI_SHA256

    def __init__(
        self,
        base_url: str = "http://localhost:8000",
        timeout: float = 15.0,
        *,
        http_client: Optional[httpx.AsyncClient] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        auth_mode: str = "bearer",
        origin: Optional[str] = None,
        auto_refresh: bool = True,
    ) -> None:
        if auth_mode not in ("bearer", "cookie"):
            raise ValueError("auth_mode must be 'bearer' or 'cookie'")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.auth_mode = auth_mode
        self.origin = (origin or _derive_origin(self.base_url)).rstrip("/")
        self.auto_refresh = auto_refresh
        self.access_token: Optional[str] = None
        self.refresh_token: Optional[str] = None
        self.last_api_version: Optional[str] = None
        self.last_request_id: Optional[str] = None
        self._owns_client = http_client is None
        if http_client is not None:
            self._http = http_client
        else:
            self._http = httpx.AsyncClient(
                base_url=self.base_url,
                timeout=self.timeout,
                transport=transport,
            )

    def _build_headers(
        self,
        method: str,
        *,
        include_auth: bool = True,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, str]:
        headers: Dict[str, str] = {{"Accept": "application/json"}}
        if extra_headers:
            headers.update(extra_headers)
        if include_auth and self.auth_mode == "bearer" and self.access_token:
            headers["Authorization"] = f"Bearer {{self.access_token}}"
        if method.upper() in _STATE_CHANGING_METHODS and (
            self.auth_mode == "cookie" or not include_auth or not self.access_token
        ):
            if self.origin:
                headers.setdefault("Origin", self.origin)
        return headers

    def _raise_for_response(self, response: httpx.Response) -> None:
        if response.status_code >= 400:
            detail, body = _extract_error_payload(response)
            raise SentinelAPIError(
                status_code=response.status_code,
                detail=detail,
                request_id=response.headers.get("x-request-id"),
                body=body,
            )

    async def _request_raw(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        retry_on_401: bool = True,
        include_auth: bool = True,
        headers: Optional[Dict[str, str]] = None,
    ) -> httpx.Response:
        req_headers = self._build_headers(
            method, include_auth=include_auth, extra_headers=headers
        )
        res = await self._http.request(
            method,
            path,
            params=params,
            json=json_body,
            headers=req_headers,
        )
        self.last_api_version = res.headers.get("x-api-version")
        self.last_request_id = res.headers.get("x-request-id")

        if (
            res.status_code == 401
            and retry_on_401
            and self.auto_refresh
            and path not in ("/api/auth/login", "/api/auth/refresh")
            and (self.refresh_token is not None or self.auth_mode == "cookie")
        ):
            await self.refresh()
            return await self._request_raw(
                method,
                path,
                params=params,
                json_body=json_body,
                retry_on_401=False,
                include_auth=include_auth,
                headers=headers,
            )

        self._raise_for_response(res)
        return res

    async def login(
        self,
        email: Optional[str] = None,
        password: str = "",
        *,
        username: Optional[str] = None,
    ) -> TokenResponse:
        """Authenticate and retain access + refresh tokens (and HttpOnly cookies)."""
        resolved_email = email if email is not None else username
        if not resolved_email:
            raise ValueError("email (or username) is required")
        res = await self._request_raw(
            "POST",
            "/api/auth/login",
            json_body={{"email": resolved_email, "password": password}},
            retry_on_401=False,
            include_auth=False,
        )
        token = TokenResponse.model_validate(res.json())
        self.access_token = token.access_token
        self.refresh_token = token.refresh_token
        return token

    async def refresh(
        self, refresh_token: Optional[str] = None
    ) -> TokenResponse:
        """Rotate refresh token via /api/auth/refresh and update active credentials."""
        token_to_send = refresh_token if refresh_token is not None else self.refresh_token
        body: Dict[str, Any] = {{}}
        if token_to_send is not None and self.auth_mode == "bearer":
            body["refresh_token"] = token_to_send
        elif token_to_send is not None and "sentinel_refresh" not in self._http.cookies:
            body["refresh_token"] = token_to_send

        res = await self._request_raw(
            "POST",
            "/api/auth/refresh",
            json_body=body,
            retry_on_401=False,
            include_auth=False,
        )
        token = TokenResponse.model_validate(res.json())
        self.access_token = token.access_token
        self.refresh_token = token.refresh_token
        return token

    async def logout(self) -> None:
        """Revoke the active session and clear locally held tokens."""
        body: Dict[str, Any] = {{}}
        if self.refresh_token:
            body["refresh_token"] = self.refresh_token
        await self._request_raw(
            "POST",
            "/api/auth/logout",
            json_body=body,
            retry_on_401=False,
        )
        self.access_token = None
        self.refresh_token = None

    async def get_me(self) -> UserResponse:
        res = await self._request_raw("GET", "/api/auth/me")
        return UserResponse.model_validate(res.json())

    async def get_system_status(self) -> SystemStatus:
        """Return live service status matching ServiceStatusResponse."""
        res = await self._request_raw(
            "GET", "/api/system/status", retry_on_401=False, include_auth=False
        )
        return SystemStatus.model_validate(res.json())

    async def check_version_compatibility(self) -> VersionCompatibility:
        """Verify X-API-Version and /api/system/status version against this SDK."""
        res = await self._request_raw(
            "GET", "/api/system/status", retry_on_401=False, include_auth=False
        )
        status_obj = SystemStatus.model_validate(res.json())
        header_api = res.headers.get("x-api-version")
        inferred_api = ".".join(status_obj.version.split(".")[:2]) if status_obj.version else None
        effective_server_api = header_api or inferred_api or ""
        try:
            sdk_major = int(API_VERSION.split(".")[0])
            server_major = int(effective_server_api.split(".")[0])
            compatible = sdk_major == server_major
        except (ValueError, IndexError):
            compatible = False
        exact = effective_server_api == API_VERSION
        if exact:
            reason = f"Exact API version match ({{effective_server_api}})"
        elif compatible:
            reason = f"Major-compatible API versions (sdk={{API_VERSION}}, server={{effective_server_api}})"
        else:
            reason = f"Incompatible API major version (sdk={{API_VERSION}}, server={{effective_server_api or 'unknown'}})"
        return VersionCompatibility(
            compatible=compatible,
            exact_api_match=exact,
            sdk_version=SDK_VERSION,
            sdk_api_version=API_VERSION,
            server_version=status_obj.version,
            server_api_version=header_api,
            openapi_sha256=OPENAPI_SHA256,
            reason=reason,
        )

    async def list_cameras(self, include_deleted: bool = False) -> List[Camera]:
        params = {{"include_deleted": "true"}} if include_deleted else None
        res = await self._request_raw("GET", "/api/cameras", params=params)
        return [Camera.model_validate(c) for c in res.json()]

    async def get_camera(self, camera_id: int) -> Camera:
        res = await self._request_raw("GET", f"/api/cameras/{{camera_id}}")
        return Camera.model_validate(res.json())

    async def list_alerts(
        self,
        limit: int = 50,
        offset: int = 0,
        *,
        camera_id: Optional[int] = None,
        severity: Optional[str] = None,
        alert_type: Optional[str] = None,
    ) -> List[Alert]:
        """List alerts with exact limit/offset pagination matching GET /api/alerts."""
        params: Dict[str, Any] = {{"limit": limit, "offset": offset}}
        if camera_id is not None:
            params["camera_id"] = camera_id
        if severity is not None:
            params["severity"] = severity
        if alert_type is not None:
            params["alert_type"] = alert_type
        res = await self._request_raw("GET", "/api/alerts", params=params)
        payload = res.json()
        items = payload["items"] if isinstance(payload, dict) and "items" in payload else payload
        return [Alert.model_validate(a) for a in items]

    async def iter_alerts(
        self,
        page_size: int = 50,
        *,
        camera_id: Optional[int] = None,
        severity: Optional[str] = None,
        alert_type: Optional[str] = None,
    ) -> AsyncIterator[Alert]:
        """Iterate across all alert pages using limit/offset pagination."""
        offset = 0
        while True:
            page = await self.list_alerts(
                limit=page_size,
                offset=offset,
                camera_id=camera_id,
                severity=severity,
                alert_type=alert_type,
            )
            if not page:
                break
            for item in page:
                yield item
            if len(page) < page_size:
                break
            offset += len(page)

    async def get_alert(self, alert_id: int) -> AlertDetailResponse:
        res = await self._request_raw("GET", f"/api/alerts/{{alert_id}}")
        return AlertDetailResponse.model_validate(res.json())

    async def list_incidents(
        self,
        limit: int = 50,
        offset: int = 0,
        *,
        status: Optional[str] = None,
    ) -> IncidentListResponse:
        """List incidents returning the paginated IncidentListResponse envelope."""
        params: Dict[str, Any] = {{"limit": limit, "offset": offset}}
        if status is not None:
            params["status"] = status
        res = await self._request_raw("GET", "/api/incidents", params=params)
        return IncidentListResponse.model_validate(res.json())

    async def get_incident(self, incident_id: int) -> Incident:
        res = await self._request_raw("GET", f"/api/incidents/{{incident_id}}")
        return Incident.model_validate(res.json())

    async def create_stream_ticket(
        self, camera_id: int, purpose: str = "live"
    ) -> StreamTicket:
        """Request a short-lived single-use stream ticket."""
        res = await self._request_raw(
            "POST",
            "{stream_ticket_path}",
            json_body={{"camera_id": camera_id, "purpose": purpose}},
        )
        return StreamTicket.model_validate(res.json())

    def build_live_ws_url(self, camera_id: int, ticket: str) -> str:
        """Build the authenticated WebSocket URL for /ws/live/{{camera_id}}."""
        parts = urlsplit(self.base_url)
        ws_scheme = "wss" if parts.scheme == "https" else "ws"
        encoded_ticket = quote(ticket, safe="")
        base_path = parts.path.rstrip("/")
        return f"{{ws_scheme}}://{{parts.netloc}}{{base_path}}/ws/live/{{camera_id}}?ticket={{encoded_ticket}}"

    async def verify_c2pa(self, mp4_base64: str) -> Dict[str, Any]:
        res = await self._request_raw(
            "POST",
            "/api/trust/provenance/verify-c2pa",
            json_body={{"mp4_base64": mp4_base64}},
        )
        return res.json()

    async def predict_handover(
        self, camera_id: int, centroid_xy: List[float], velocity_xy: List[float]
    ) -> Dict[str, Any]:
        res = await self._request_raw(
            "POST",
            "/api/reid/predict-handover",
            json_body={{
                "camera_id": camera_id,
                "centroid_xy": centroid_xy,
                "velocity_xy": velocity_xy,
            }},
        )
        return res.json()

    async def list_ota_bundles(self) -> Dict[str, Any]:
        res = await self._request_raw("GET", "/api/fleet/ota/bundles")
        return res.json()

    async def close(self) -> None:
        if self._owns_client:
            await self._http.aclose()

    async def __aenter__(self) -> SentinelClient:
        return self

    async def __aexit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        await self.close()
'''
        return files

    def generate_typescript_sdk(
        self, openapi_schema: dict[str, Any] | None = None
    ) -> dict[str, str]:
        """Generate complete typed TypeScript client SDK from authoritative OpenAPI."""
        schema = self._resolve_openapi_schema(openapi_schema)
        openapi_json = self.canonical_openapi_json(schema)
        openapi_sha256 = hashlib.sha256(openapi_json.encode("utf-8")).hexdigest()
        manifest = self.build_schema_manifest(schema)
        contracts = self._inspect_contracts(schema)
        stream_ticket_path = contracts["stream_ticket_path"]

        files: dict[str, str] = {}
        files["openapi.json"] = openapi_json
        files["schema_manifest.json"] = json.dumps(manifest, indent=2) + "\n"

        files["package.json"] = f"""{{
  "name": "@sentinel-ai/client",
  "version": "{__version__}",
  "description": "Official TypeScript/JavaScript Client SDK for Sentinel {API_VERSION} AI",
  "main": "dist/index.js",
  "types": "dist/index.d.ts",
  "sentinel": {{
    "apiVersion": "{API_VERSION}",
    "openapiSha256": "{openapi_sha256}"
  }},
  "scripts": {{
    "build": "tsc"
  }},
  "dependencies": {{}},
  "devDependencies": {{
    "typescript": "^5.0.0"
  }}
}}
"""

        files["tsconfig.json"] = """{
  "compilerOptions": {
    "target": "ES2022",
    "lib": ["ES2022", "DOM"],
    "module": "CommonJS",
    "moduleResolution": "node",
    "declaration": true,
    "outDir": "./dist",
    "strict": true,
    "esModuleInterop": true,
    "skipLibCheck": true
  },
  "include": ["src/**/*"]
}
"""

        files["src/types.ts"] = self._render_typescript_types(schema, openapi_sha256)

        files["src/manifest.ts"] = (
            "import { SchemaEndpoint } from './types';\n\n"
            f"export const SCHEMA_MANIFEST: readonly SchemaEndpoint[] = {json.dumps(manifest, indent=2)};\n"
        )

        files["src/errors.ts"] = """export class SentinelAPIError extends Error {
  public readonly statusCode: number;
  public readonly detail: unknown;
  public readonly requestId: string | null;
  public readonly body: unknown;

  constructor(
    statusCode: number,
    detail: unknown,
    requestId: string | null = null,
    body: unknown = null,
  ) {
    const detailText =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail
              .map((item) => {
                if (item && typeof item === 'object') {
                  const rec = item as Record<string, unknown>;
                  const loc = Array.isArray(rec.loc) ? rec.loc.join('.') : '';
                  const msg = String(rec.msg ?? item);
                  return loc ? `${loc}: ${msg}` : msg;
                }
                return String(item);
              })
              .join('; ')
          : JSON.stringify(detail);
    const suffix = requestId ? ` [request_id=${requestId}]` : '';
    super(`Sentinel API error ${statusCode}: ${detailText}${suffix}`);
    this.name = 'SentinelAPIError';
    this.statusCode = statusCode;
    this.detail = detail;
    this.requestId = requestId;
    this.body = body;
  }
}
"""

        files["src/index.ts"] = """export * from './types';
export * from './manifest';
export * from './errors';
export * from './client';
"""

        files["src/client.ts"] = f"""import {{
  API_VERSION,
  OPENAPI_SHA256,
  SDK_VERSION,
  Alert,
  AlertDetailResponse,
  Camera,
  Incident,
  IncidentListResponse,
  StreamTicket,
  SystemStatus,
  TokenResponse,
  UserResponse,
  VersionCompatibility,
}} from './types';
import {{ SentinelAPIError }} from './errors';

export type AuthMode = 'bearer' | 'cookie';

export interface SentinelClientOptions {{
  authMode?: AuthMode;
  origin?: string;
  autoRefresh?: boolean;
  fetchImpl?: typeof fetch;
}}

export interface ListAlertsOptions {{
  limit?: number;
  offset?: number;
  camera_id?: number;
  severity?: string;
  alert_type?: string;
}}

export interface ListIncidentsOptions {{
  limit?: number;
  offset?: number;
  status?: string;
}}

const STATE_CHANGING = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

function deriveOrigin(baseUrl: string): string {{
  try {{
    const u = new URL(baseUrl);
    return u.origin;
  }} catch {{
    return baseUrl.replace(/\\/$/, '');
  }}
}}

async function extractErrorPayload(res: Response): Promise<{{ detail: unknown; body: unknown }}> {{
  const text = await res.text();
  if (text) {{
    try {{
      const parsed: unknown = JSON.parse(text);
      if (parsed && typeof parsed === 'object' && 'detail' in parsed) {{
        return {{ detail: (parsed as Record<string, unknown>).detail, body: parsed }};
      }}
      return {{ detail: text, body: parsed }};
    }} catch {{
      return {{ detail: text, body: text }};
    }}
  }}
  return {{ detail: res.statusText || `HTTP ${{res.status}}`, body: null }};
}}

export class SentinelClient {{
  public static readonly SDK_VERSION = SDK_VERSION;
  public static readonly API_VERSION = API_VERSION;
  public static readonly OPENAPI_SHA256 = OPENAPI_SHA256;

  private readonly baseUrl: string;
  private readonly authMode: AuthMode;
  private readonly origin: string;
  private readonly autoRefresh: boolean;
  private readonly fetchImpl: typeof fetch;

  private accessToken: string | null = null;
  private refreshToken: string | null = null;
  public lastApiVersion: string | null = null;
  public lastRequestId: string | null = null;

  constructor(
    baseUrl: string = 'http://localhost:8000',
    options: SentinelClientOptions = {{}},
  ) {{
    this.baseUrl = baseUrl.replace(/\\/$/, '');
    this.authMode = options.authMode ?? 'bearer';
    this.origin = (options.origin ?? deriveOrigin(this.baseUrl)).replace(/\\/$/, '');
    this.autoRefresh = options.autoRefresh ?? true;
    this.fetchImpl = options.fetchImpl ?? fetch;
  }}

  setAuthToken(token: string | null): void {{
    this.accessToken = token;
  }}

  setRefreshToken(token: string | null): void {{
    this.refreshToken = token;
  }}

  private buildHeaders(method: string, includeAuth: boolean): Record<string, string> {{
    const headers: Record<string, string> = {{
      Accept: 'application/json',
      'Content-Type': 'application/json',
    }};
    if (includeAuth && this.authMode === 'bearer' && this.accessToken) {{
      headers['Authorization'] = `Bearer ${{this.accessToken}}`;
    }}
    if (STATE_CHANGING.has(method.toUpperCase()) && (this.authMode === 'cookie' || !includeAuth || !this.accessToken)) {{
      if (this.origin) {{
        headers['Origin'] = this.origin;
      }}
    }}
    return headers;
  }}

  private async requestRaw(
    method: string,
    path: string,
    options: {{
      body?: unknown;
      retryOn401?: boolean;
      includeAuth?: boolean;
    }} = {{}},
  ): Promise<Response> {{
    const retryOn401 = options.retryOn401 ?? true;
    const includeAuth = options.includeAuth ?? true;
    const init: RequestInit = {{
      method,
      headers: this.buildHeaders(method, includeAuth),
      credentials: this.authMode === 'cookie' ? 'include' : 'same-origin',
    }};
    if (options.body !== undefined) {{
      init.body = JSON.stringify(options.body);
    }}
    const res = await this.fetchImpl(`${{this.baseUrl}}${{path}}`, init);
    this.lastApiVersion = res.headers.get('x-api-version');
    this.lastRequestId = res.headers.get('x-request-id');

    if (
      res.status === 401 &&
      retryOn401 &&
      this.autoRefresh &&
      path !== '/api/auth/login' &&
      path !== '/api/auth/refresh' &&
      (this.refreshToken !== null || this.authMode === 'cookie')
    ) {{
      await this.refresh();
      return this.requestRaw(method, path, {{
        body: options.body,
        retryOn401: false,
        includeAuth,
      }});
    }}

    if (!res.ok) {{
      const {{ detail, body }} = await extractErrorPayload(res);
      throw new SentinelAPIError(res.status, detail, this.lastRequestId, body);
    }}
    return res;
  }}

  async login(email: string, password: string): Promise<TokenResponse> {{
    const res = await this.requestRaw('POST', '/api/auth/login', {{
      body: {{ email, password }},
      retryOn401: false,
      includeAuth: false,
    }});
    const data = (await res.json()) as TokenResponse;
    this.accessToken = data.access_token;
    this.refreshToken = data.refresh_token;
    return data;
  }}

  async refresh(refreshToken?: string): Promise<TokenResponse> {{
    const tokenToSend = refreshToken ?? this.refreshToken;
    const payload =
      this.authMode === 'bearer' && tokenToSend
        ? {{ refresh_token: tokenToSend }}
        : tokenToSend
          ? {{ refresh_token: tokenToSend }}
          : {{}};
    const res = await this.requestRaw('POST', '/api/auth/refresh', {{
      body: payload,
      retryOn401: false,
      includeAuth: false,
    }});
    const data = (await res.json()) as TokenResponse;
    this.accessToken = data.access_token;
    this.refreshToken = data.refresh_token;
    return data;
  }}

  async logout(): Promise<void> {{
    const payload = this.refreshToken ? {{ refresh_token: this.refreshToken }} : {{}};
    await this.requestRaw('POST', '/api/auth/logout', {{
      body: payload,
      retryOn401: false,
    }});
    this.accessToken = null;
    this.refreshToken = null;
  }}

  async getMe(): Promise<UserResponse> {{
    const res = await this.requestRaw('GET', '/api/auth/me');
    return (await res.json()) as UserResponse;
  }}

  async getSystemStatus(): Promise<SystemStatus> {{
    const res = await this.requestRaw('GET', '/api/system/status', {{
      retryOn401: false,
      includeAuth: false,
    }});
    return (await res.json()) as SystemStatus;
  }}

  async checkVersionCompatibility(): Promise<VersionCompatibility> {{
    const res = await this.requestRaw('GET', '/api/system/status', {{
      retryOn401: false,
      includeAuth: false,
    }});
    const status = (await res.json()) as SystemStatus;
    const headerApi = res.headers.get('x-api-version');
    const inferredApi = status.version ? status.version.split('.').slice(0, 2).join('.') : '';
    const effective = headerApi ?? inferredApi;
    const sdkMajor = Number.parseInt(API_VERSION.split('.')[0] ?? '', 10);
    const serverMajor = Number.parseInt(effective.split('.')[0] ?? '', 10);
    const compatible = !Number.isNaN(sdkMajor) && !Number.isNaN(serverMajor) && sdkMajor === serverMajor;
    const exact = effective === API_VERSION;
    const reason = exact
      ? `Exact API version match (${{effective}})`
      : compatible
        ? `Major-compatible API versions (sdk=${{API_VERSION}}, server=${{effective}})`
        : `Incompatible API major version (sdk=${{API_VERSION}}, server=${{effective || 'unknown'}})`;
    return {{
      compatible,
      exact_api_match: exact,
      sdk_version: SDK_VERSION,
      sdk_api_version: API_VERSION,
      server_version: status.version,
      server_api_version: headerApi,
      openapi_sha256: OPENAPI_SHA256,
      reason,
    }};
  }}

  async listCameras(includeDeleted: boolean = false): Promise<Camera[]> {{
    const qs = includeDeleted ? '?include_deleted=true' : '';
    const res = await this.requestRaw('GET', `/api/cameras${{qs}}`);
    return (await res.json()) as Camera[];
  }}

  async getCamera(cameraId: number): Promise<Camera> {{
    const res = await this.requestRaw('GET', `/api/cameras/${{cameraId}}`);
    return (await res.json()) as Camera;
  }}

  async listAlerts(options: ListAlertsOptions = {{}}): Promise<Alert[]> {{
    const params = new URLSearchParams();
    params.set('limit', String(options.limit ?? 50));
    params.set('offset', String(options.offset ?? 0));
    if (options.camera_id !== undefined) params.set('camera_id', String(options.camera_id));
    if (options.severity !== undefined) params.set('severity', options.severity);
    if (options.alert_type !== undefined) params.set('alert_type', options.alert_type);
    const res = await this.requestRaw('GET', `/api/alerts?${{params.toString()}}`);
    return (await res.json()) as Alert[];
  }}

  async getAlert(alertId: number): Promise<AlertDetailResponse> {{
    const res = await this.requestRaw('GET', `/api/alerts/${{alertId}}`);
    return (await res.json()) as AlertDetailResponse;
  }}

  async listIncidents(options: ListIncidentsOptions = {{}}): Promise<IncidentListResponse> {{
    const params = new URLSearchParams();
    params.set('limit', String(options.limit ?? 50));
    params.set('offset', String(options.offset ?? 0));
    if (options.status !== undefined) params.set('status', options.status);
    const res = await this.requestRaw('GET', `/api/incidents?${{params.toString()}}`);
    return (await res.json()) as IncidentListResponse;
  }}

  async getIncident(incidentId: number): Promise<Incident> {{
    const res = await this.requestRaw('GET', `/api/incidents/${{incidentId}}`);
    return (await res.json()) as Incident;
  }}

  async createStreamTicket(
    cameraId: number,
    purpose: 'stream' | 'preview' | 'live' | 'whep' = 'live',
  ): Promise<StreamTicket> {{
    const res = await this.requestRaw('POST', '{stream_ticket_path}', {{
      body: {{ camera_id: cameraId, purpose }},
    }});
    return (await res.json()) as StreamTicket;
  }}

  buildLiveWsUrl(cameraId: number, ticket: string): string {{
    const parsed = new URL(this.baseUrl);
    const wsProtocol = parsed.protocol === 'https:' ? 'wss:' : 'ws:';
    const basePath = parsed.pathname.replace(/\\/$/, '');
    return `${{wsProtocol}}//${{parsed.host}}${{basePath}}/ws/live/${{cameraId}}?ticket=${{encodeURIComponent(ticket)}}`;
  }}

  async verifyC2pa(mp4Base64: string): Promise<Record<string, unknown>> {{
    const res = await this.requestRaw('POST', '/api/trust/provenance/verify-c2pa', {{
      body: {{ mp4_base64: mp4Base64 }},
    }});
    return (await res.json()) as Record<string, unknown>;
  }}

  async predictHandover(
    cameraId: number,
    centroidXY: number[],
    velocityXY: number[],
  ): Promise<Record<string, unknown>> {{
    const res = await this.requestRaw('POST', '/api/reid/predict-handover', {{
      body: {{ camera_id: cameraId, centroid_xy: centroidXY, velocity_xy: velocityXY }},
    }});
    return (await res.json()) as Record<string, unknown>;
  }}

  async listOtaBundles(): Promise<Record<string, unknown>> {{
    const res = await this.requestRaw('GET', '/api/fleet/ota/bundles');
    return (await res.json()) as Record<string, unknown>;
  }}
}}
"""
        return files

    def generate_go_sdk(
        self, openapi_schema: dict[str, Any] | None = None
    ) -> dict[str, str]:
        """Generate complete typed Go client SDK from authoritative OpenAPI."""
        schema = self._resolve_openapi_schema(openapi_schema)
        openapi_json = self.canonical_openapi_json(schema)
        openapi_sha256 = hashlib.sha256(openapi_json.encode("utf-8")).hexdigest()
        manifest = self.build_schema_manifest(schema)
        contracts = self._inspect_contracts(schema)
        stream_ticket_path = contracts["stream_ticket_path"]

        go_manifest_entries: list[str] = []
        for entry in manifest:
            tags_lit = ", ".join(json.dumps(t) for t in entry["tags"])
            go_manifest_entries.append(
                f'\t{{Path: {json.dumps(entry["path"])}, Method: {json.dumps(entry["method"])}, '
                f'OperationID: {json.dumps(entry["operation_id"])}, Summary: {json.dumps(entry["summary"])}, '
                f'Tags: []string{{{tags_lit}}}}},'
            )
        go_manifest_block = "\n".join(go_manifest_entries)

        files: dict[str, str] = {}
        files["openapi.json"] = openapi_json
        files["schema_manifest.json"] = json.dumps(manifest, indent=2) + "\n"

        files["go.mod"] = """module github.com/sentinel-ai/sentinel-go

go 1.21
"""

        files["version.go"] = f"""// Code generated from authoritative Sentinel OpenAPI schema. DO NOT EDIT.
package sentinel

const (
\tSDKVersion    = "{__version__}"
\tAPIVersion    = "{API_VERSION}"
\tOpenAPISHA256 = "{openapi_sha256}"
)

type SchemaEndpoint struct {{
\tPath        string   `json:"path"`
\tMethod      string   `json:"method"`
\tOperationID string   `json:"operation_id"`
\tSummary     string   `json:"summary"`
\tTags        []string `json:"tags"`
}}

var SchemaManifest = []SchemaEndpoint{{
{go_manifest_block}
}}
"""

        files["errors.go"] = """package sentinel

import (
\t"encoding/json"
\t"fmt"
)

type SentinelAPIError struct {
\tStatusCode int    `json:"status_code"`
\tDetail     any    `json:"detail"`
\tRequestID  string `json:"request_id,omitempty"`
\tBody       any    `json:"body,omitempty"`
}

func (e *SentinelAPIError) Error() string {
\tdetailStr := ""
\tswitch v := e.Detail.(type) {
\tcase string:
\t\tdetailStr = v
\tdefault:
\t\tif encoded, err := json.Marshal(v); err == nil {
\t\t\tdetailStr = string(encoded)
\t\t} else {
\t\t\tdetailStr = fmt.Sprintf("%v", v)
\t\t}
\t}
\tif e.RequestID != "" {
\t\treturn fmt.Sprintf("Sentinel API error %d: %s [request_id=%s]", e.StatusCode, detailStr, e.RequestID)
\t}
\treturn fmt.Sprintf("Sentinel API error %d: %s", e.StatusCode, detailStr)
}
"""

        files["types.go"] = self._render_go_types(schema)

        files["client.go"] = f"""package sentinel

import (
\t"bytes"
\t"context"
\t"encoding/json"
\t"fmt"
\t"io"
\t"net/http"
\t"net/http/cookiejar"
\t"net/url"
\t"strconv"
\t"strings"
\t"time"
)

type ListAlertsParams struct {{
\tLimit     int
\tOffset    int
\tCameraID  *int
\tSeverity  string
\tAlertType string
}}

type ListIncidentsParams struct {{
\tLimit  int
\tOffset int
\tStatus string
}}

type Client struct {{
\tBaseURL        string
\tHTTPClient     *http.Client
\tAccessToken    string
\tRefreshToken   string
\tToken          string
\tAuthMode       string
\tOrigin         string
\tAutoRefresh    bool
\tLastAPIVersion string
\tLastRequestID  string
}}

func deriveOrigin(baseURL string) string {{
\tparsed, err := url.Parse(baseURL)
\tif err != nil || parsed.Scheme == "" || parsed.Host == "" {{
\t\treturn strings.TrimRight(baseURL, "/")
\t}}
\treturn parsed.Scheme + "://" + parsed.Host
}}

func NewClient(baseURL string) *Client {{
\tjar, _ := cookiejar.New(nil)
\ttrimmed := strings.TrimRight(baseURL, "/")
\treturn &Client{{
\t\tBaseURL:  trimmed,
\t\tAuthMode: "bearer",
\t\tOrigin:   deriveOrigin(trimmed),
\t\tAutoRefresh: true,
\t\tHTTPClient: &http.Client{{
\t\t\tTimeout: 15 * time.Second,
\t\t\tJar:     jar,
\t\t}},
\t}}
}}

func isStateChanging(method string) bool {{
\tswitch strings.ToUpper(method) {{
\tcase http.MethodPost, http.MethodPut, http.MethodPatch, http.MethodDelete:
\t\treturn true
\tdefault:
\t\treturn false
\t}}
}}

func parseAPIError(resp *http.Response, rawBody []byte) *SentinelAPIError {{
\tvar parsed any
\tvar detail any
\tif len(rawBody) > 0 {{
\t\tif err := json.Unmarshal(rawBody, &parsed); err == nil {{
\t\t\tif m, ok := parsed.(map[string]any); ok {{
\t\t\t\tif d, exists := m["detail"]; exists {{
\t\t\t\t\tdetail = d
\t\t\t\t}}
\t\t\t}}
\t\t\tif detail == nil {{
\t\t\t\tdetail = string(rawBody)
\t\t\t}}
\t\t}} else {{
\t\t\tparsed = string(rawBody)
\t\t\tdetail = strings.TrimSpace(string(rawBody))
\t\t}}
\t}}
\tif detail == nil || detail == "" {{
\t\tdetail = resp.Status
\t}}
\treturn &SentinelAPIError{{
\t\tStatusCode: resp.StatusCode,
\t\tDetail:     detail,
\t\tRequestID:  resp.Header.Get("X-Request-ID"),
\t\tBody:       parsed,
\t}}
}}

func (c *Client) doJSON(
\tctx context.Context,
\tmethod string,
\tpath string,
\treqBody any,
\tout any,
\tincludeAuth bool,
\tretryOn401 bool,
) (http.Header, error) {{
\tvar payloadBytes []byte
\tif reqBody != nil {{
\t\tvar err error
\t\tpayloadBytes, err = json.Marshal(reqBody)
\t\tif err != nil {{
\t\t\treturn nil, err
\t\t}}
\t}}

\tvar reader io.Reader
\tif payloadBytes != nil {{
\t\treader = bytes.NewReader(payloadBytes)
\t}}

\treq, err := http.NewRequestWithContext(ctx, method, c.BaseURL+path, reader)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treq.Header.Set("Accept", "application/json")
\tif payloadBytes != nil {{
\t\treq.Header.Set("Content-Type", "application/json")
\t}}

\tactiveToken := c.AccessToken
\tif activeToken == "" {{
\t\tactiveToken = c.Token
\t}}
\tif includeAuth && c.AuthMode != "cookie" && activeToken != "" {{
\t\treq.Header.Set("Authorization", "Bearer "+activeToken)
\t}}
\tif isStateChanging(method) && (c.AuthMode == "cookie" || !includeAuth || activeToken == "") && c.Origin != "" {{
\t\treq.Header.Set("Origin", c.Origin)
\t}}

\tresp, err := c.HTTPClient.Do(req)
\tif err != nil {{
\t\treturn nil, err
\t}}
\tdefer resp.Body.Close()

\tc.LastAPIVersion = resp.Header.Get("X-API-Version")
\tc.LastRequestID = resp.Header.Get("X-Request-ID")

\trawBody, err := io.ReadAll(resp.Body)
\tif err != nil {{
\t\treturn resp.Header, err
\t}}

\tif resp.StatusCode == http.StatusUnauthorized &&
\t\tretryOn401 &&
\t\tc.AutoRefresh &&
\t\tpath != "/api/auth/login" &&
\t\tpath != "/api/auth/refresh" &&
\t\t(c.RefreshToken != "" || c.AuthMode == "cookie") {{
\t\tif _, refreshErr := c.Refresh(ctx); refreshErr != nil {{
\t\t\treturn resp.Header, refreshErr
\t\t}}
\t\treturn c.doJSON(ctx, method, path, reqBody, out, includeAuth, false)
\t}}

\tif resp.StatusCode >= 400 {{
\t\treturn resp.Header, parseAPIError(resp, rawBody)
\t}}

\tif out != nil && len(rawBody) > 0 {{
\t\tif err := json.Unmarshal(rawBody, out); err != nil {{
\t\t\treturn resp.Header, err
\t\t}}
\t}}
\treturn resp.Header, nil
}}

func (c *Client) Login(ctx context.Context, email, password string) (*TokenResponse, error) {{
\tvar data TokenResponse
\t_, err := c.doJSON(ctx, http.MethodPost, "/api/auth/login", LoginRequest{{
\t\tEmail:    email,
\t\tPassword: password,
\t}}, &data, false, false)
\tif err != nil {{
\t\treturn nil, err
\t}}
\tc.AccessToken = data.AccessToken
\tc.Token = data.AccessToken
\tc.RefreshToken = data.RefreshToken
\treturn &data, nil
}}

func (c *Client) Refresh(ctx context.Context) (*TokenResponse, error) {{
\tbody := map[string]any{{}}
\tif c.RefreshToken != "" {{
\t\tbody["refresh_token"] = c.RefreshToken
\t}}
\tvar data TokenResponse
\t_, err := c.doJSON(ctx, http.MethodPost, "/api/auth/refresh", body, &data, false, false)
\tif err != nil {{
\t\treturn nil, err
\t}}
\tc.AccessToken = data.AccessToken
\tc.Token = data.AccessToken
\tc.RefreshToken = data.RefreshToken
\treturn &data, nil
}}

func (c *Client) Logout(ctx context.Context) error {{
\tbody := map[string]any{{}}
\tif c.RefreshToken != "" {{
\t\tbody["refresh_token"] = c.RefreshToken
\t}}
\t_, err := c.doJSON(ctx, http.MethodPost, "/api/auth/logout", body, nil, true, false)
\tif err != nil {{
\t\treturn err
\t}}
\tc.AccessToken = ""
\tc.Token = ""
\tc.RefreshToken = ""
\treturn nil
}}

func (c *Client) GetMe(ctx context.Context) (*UserResponse, error) {{
\tvar user UserResponse
\t_, err := c.doJSON(ctx, http.MethodGet, "/api/auth/me", nil, &user, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn &user, nil
}}

func (c *Client) GetSystemStatus(ctx context.Context) (*SystemStatus, error) {{
\tvar status SystemStatus
\t_, err := c.doJSON(ctx, http.MethodGet, "/api/system/status", nil, &status, false, false)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn &status, nil
}}

func (c *Client) CheckVersionCompatibility(ctx context.Context) (*VersionCompatibility, error) {{
\tvar status SystemStatus
\theaders, err := c.doJSON(ctx, http.MethodGet, "/api/system/status", nil, &status, false, false)
\tif err != nil {{
\t\treturn nil, err
\t}}
\theaderAPI := headers.Get("X-API-Version")
\teffective := headerAPI
\tif effective == "" && status.Version != "" {{
\t\tparts := strings.Split(status.Version, ".")
\t\tif len(parts) >= 2 {{
\t\t\teffective = parts[0] + "." + parts[1]
\t\t}}
\t}}
\tsdkMajor := strings.Split(APIVersion, ".")[0]
\tserverMajor := strings.Split(effective, ".")[0]
\tcompatible := sdkMajor != "" && sdkMajor == serverMajor
\texact := effective == APIVersion
\treason := fmt.Sprintf("Incompatible API major version (sdk=%s, server=%s)", APIVersion, effective)
\tif exact {{
\t\treason = fmt.Sprintf("Exact API version match (%s)", effective)
\t}} else if compatible {{
\t\treason = fmt.Sprintf("Major-compatible API versions (sdk=%s, server=%s)", APIVersion, effective)
\t}}
\treturn &VersionCompatibility{{
\t\tCompatible:       compatible,
\t\tExactAPIMatch:    exact,
\t\tSDKVersion:       SDKVersion,
\t\tSDKAPIVersion:    APIVersion,
\t\tServerVersion:    status.Version,
\t\tServerAPIVersion: headerAPI,
\t\tOpenAPISHA256:    OpenAPISHA256,
\t\tReason:           reason,
\t}}, nil
}}

func (c *Client) ListCameras(ctx context.Context) ([]Camera, error) {{
\tvar cameras []Camera
\t_, err := c.doJSON(ctx, http.MethodGet, "/api/cameras", nil, &cameras, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn cameras, nil
}}

func (c *Client) GetCamera(ctx context.Context, cameraID int) (*Camera, error) {{
\tvar cam Camera
\t_, err := c.doJSON(ctx, http.MethodGet, fmt.Sprintf("/api/cameras/%d", cameraID), nil, &cam, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn &cam, nil
}}

func (c *Client) ListAlerts(ctx context.Context, params ListAlertsParams) ([]Alert, error) {{
\tqs := url.Values{{}}
\tlimit := params.Limit
\tif limit <= 0 {{
\t\tlimit = 50
\t}}
\tqs.Set("limit", strconv.Itoa(limit))
\tqs.Set("offset", strconv.Itoa(params.Offset))
\tif params.CameraID != nil {{
\t\tqs.Set("camera_id", strconv.Itoa(*params.CameraID))
\t}}
\tif params.Severity != "" {{
\t\tqs.Set("severity", params.Severity)
\t}}
\tif params.AlertType != "" {{
\t\tqs.Set("alert_type", params.AlertType)
\t}}
\tvar alerts []Alert
\t_, err := c.doJSON(ctx, http.MethodGet, "/api/alerts?"+qs.Encode(), nil, &alerts, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn alerts, nil
}}

func (c *Client) GetAlert(ctx context.Context, alertID int) (*AlertDetailResponse, error) {{
\tvar alert AlertDetailResponse
\t_, err := c.doJSON(ctx, http.MethodGet, fmt.Sprintf("/api/alerts/%d", alertID), nil, &alert, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn &alert, nil
}}

func (c *Client) ListIncidents(ctx context.Context, params ListIncidentsParams) (*IncidentListResponse, error) {{
\tqs := url.Values{{}}
\tlimit := params.Limit
\tif limit <= 0 {{
\t\tlimit = 50
\t}}
\tqs.Set("limit", strconv.Itoa(limit))
\tqs.Set("offset", strconv.Itoa(params.Offset))
\tif params.Status != "" {{
\t\tqs.Set("status", params.Status)
\t}}
\tvar out IncidentListResponse
\t_, err := c.doJSON(ctx, http.MethodGet, "/api/incidents?"+qs.Encode(), nil, &out, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn &out, nil
}}

func (c *Client) CreateStreamTicket(ctx context.Context, cameraID int, purpose string) (*StreamTicket, error) {{
\tif purpose == "" {{
\t\tpurpose = "live"
\t}}
\tvar ticket StreamTicket
\t_, err := c.doJSON(ctx, http.MethodPost, "{stream_ticket_path}", StreamTicketRequest{{
\t\tCameraID: cameraID,
\t\tPurpose:  purpose,
\t}}, &ticket, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn &ticket, nil
}}

func (c *Client) BuildLiveWSURL(cameraID int, ticket string) (string, error) {{
\tparsed, err := url.Parse(c.BaseURL)
\tif err != nil {{
\t\treturn "", err
\t}}
\twsScheme := "ws"
\tif parsed.Scheme == "https" {{
\t\twsScheme = "wss"
\t}}
\tbasePath := strings.TrimRight(parsed.Path, "/")
\treturn fmt.Sprintf("%s://%s%s/ws/live/%d?ticket=%s", wsScheme, parsed.Host, basePath, cameraID, url.QueryEscape(ticket)), nil
}}

func (c *Client) VerifyC2PA(ctx context.Context, mp4Base64 string) (map[string]any, error) {{
\tvar out map[string]any
\t_, err := c.doJSON(ctx, http.MethodPost, "/api/trust/provenance/verify-c2pa", map[string]string{{
\t\t"mp4_base64": mp4Base64,
\t}}, &out, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn out, nil
}}

func (c *Client) PredictHandover(ctx context.Context, cameraID int, centroidXY, velocityXY []float64) (map[string]any, error) {{
\tvar out map[string]any
\t_, err := c.doJSON(ctx, http.MethodPost, "/api/reid/predict-handover", map[string]any{{
\t\t"camera_id":   cameraID,
\t\t"centroid_xy": centroidXY,
\t\t"velocity_xy": velocityXY,
\t}}, &out, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn out, nil
}}

func (c *Client) ListOTABundles(ctx context.Context) (map[string]any, error) {{
\tvar out map[string]any
\t_, err := c.doJSON(ctx, http.MethodGet, "/api/fleet/ota/bundles", nil, &out, true, true)
\tif err != nil {{
\t\treturn nil, err
\t}}
\treturn out, nil
}}
"""
        return files

    def build_zip_bundle(
        self,
        language: str,
        openapi_schema: dict[str, Any] | None = None,
    ) -> bytes:
        """Create an in-memory deterministic zip bundle for a given language SDK."""
        lang = language.lower()
        if lang == "python":
            file_map = self.generate_python_sdk(openapi_schema=openapi_schema)
            bundle_lang = "python"
        elif lang in ("typescript", "ts", "javascript", "js"):
            file_map = self.generate_typescript_sdk(openapi_schema=openapi_schema)
            bundle_lang = lang
        elif lang == "go":
            file_map = self.generate_go_sdk(openapi_schema=openapi_schema)
            bundle_lang = "go"
        else:
            raise ValueError(f"Unsupported SDK language: {language}")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for file_path in sorted(file_map.keys()):
                zf.writestr(f"sentinel-{bundle_lang}-sdk/{file_path}", file_map[file_path])

        buf.seek(0)
        return buf.read()


# Global SDK Generator Singleton (resolves app.openapi() lazily when called standalone)
global_sdk_generator = SDKGenerator()
