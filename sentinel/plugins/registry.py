"""Plugin Registry, Declarative Sandbox Protocol, and SLA Circuit-Breaker Manager."""

from __future__ import annotations

import ast
from dataclasses import dataclass
import importlib.util
import inspect
import logging
from pathlib import Path
import textwrap
import time
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.gpu_runtime.vram_ledger import (
    SLOT_PLUGIN_SANDBOX,
    VRAMAllocationError,
    VRAMLedger,
)
from sentinel.models.plugin import InstalledPlugin
from sentinel.plugins.base import (
    BasePlugin,
    ExamplePPEDetector,
    PluginManifest,
    PluginType,
    VisionDetectorPlugin,
)
from sentinel.plugins.sandbox import (
    ALLOWED_CAPABILITY_GRANTS,
    BUILTIN_PLUGIN_IDS,
    CPU_EP,
    DEFAULT_ONNX_CAPABILITIES,
    PluginCapabilityError,
    PluginCapabilityGrant,
    PluginExecutionMode,
    PluginNotExecutableError,
    PluginSandboxError,
    PluginSandboxExecutionError,
    PluginSignatureError,
    PluginTimeoutError,
    SandboxedONNXPluginRunner,
    SignedONNXBundle,
    allowed_plugin_roots,
    is_under_allowed_plugin_root,
    parse_signed_onnx_bundle,
    resolve_trusted_plugin_public_key_pem,
    validate_capabilities,
    verify_signed_onnx_bundle,
)

logger = logging.getLogger("sentinel.plugins.registry")

CUDA_EP = "CUDAExecutionProvider"
DEFAULT_PLUGIN_VRAM_MB = 128
MAX_TENANT_PLUGIN_VRAM_MB = 256
DEFAULT_PLUGIN_SLA_MS = 15.0
MAX_PLUGIN_SLA_MS = 250.0
DEFAULT_MAX_SLA_BREACHES = 3

__all__ = [
    "ALLOWED_CAPABILITY_GRANTS",
    "BUILTIN_PLUGIN_IDS",
    "CPU_EP",
    "CUDA_EP",
    "DEFAULT_MAX_SLA_BREACHES",
    "DEFAULT_ONNX_CAPABILITIES",
    "DEFAULT_PLUGIN_SLA_MS",
    "DEFAULT_PLUGIN_VRAM_MB",
    "MAX_PLUGIN_SLA_MS",
    "MAX_TENANT_PLUGIN_VRAM_MB",
    "PluginCapabilityError",
    "PluginCapabilityGrant",
    "PluginExecutionMode",
    "PluginNotExecutableError",
    "PluginRegistry",
    "PluginSandboxError",
    "PluginSandboxExecutionError",
    "PluginSandboxState",
    "PluginSignatureError",
    "PluginTimeoutError",
    "SandboxedONNXPluginRunner",
    "SignedONNXBundle",
    "global_plugin_registry",
    "resolve_trusted_plugin_public_key_pem",
    "validate_plugin_ast_no_faces",
]


@dataclass
class PluginSandboxState:
    """Per-plugin execution mode, VRAM reservation, and runtime SLA circuit-breaker state."""

    plugin_id: str
    vram_mb: int
    latency_sla_ms: float
    execution_provider: str = CUDA_EP
    max_sla_breaches: int = DEFAULT_MAX_SLA_BREACHES
    tenant_id: int | None = None
    execution_mode: PluginExecutionMode = "metadata_only"
    is_active: bool = False
    capabilities: tuple[str, ...] = ()
    reserved_vram_mb: int = 0
    declared_vram_mb: int = 0
    sla_breaches: int = 0
    errors: int = 0
    executions: int = 0
    skipped_open: int = 0
    last_latency_ms: float = 0.0
    breaker_state: str = "closed"  # "closed" | "open"
    trip_reason: str | None = None
    tripped_at: float | None = None

    @property
    def is_open(self) -> bool:
        return self.breaker_state == "open"

    def trip(self, reason: str, now: float) -> None:
        self.breaker_state = "open"
        self.trip_reason = reason[:240]
        self.tripped_at = float(now)

    def reset(self) -> None:
        self.sla_breaches = 0
        self.errors = 0
        self.breaker_state = "closed"
        self.trip_reason = None
        self.tripped_at = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "tenant_id": self.tenant_id,
            "execution_mode": self.execution_mode,
            "is_active": self.is_active,
            "capabilities": list(self.capabilities),
            "reserved_vram_mb": self.reserved_vram_mb,
            "vram_mb": self.vram_mb,
            "latency_sla_ms": self.latency_sla_ms,
            "execution_provider": self.execution_provider,
            "max_sla_breaches": self.max_sla_breaches,
            "sla_breaches": self.sla_breaches,
            "errors": self.errors,
            "executions": self.executions,
            "skipped_open": self.skipped_open,
            "last_latency_ms": round(self.last_latency_ms, 3),
            "breaker_state": self.breaker_state,
            "trip_reason": self.trip_reason,
            "tripped_at": self.tripped_at,
        }


def _scope_key(plugin_id: str, tenant_id: int | None) -> str:
    return plugin_id if tenant_id is None else f"tenant:{int(tenant_id)}:{plugin_id}"


def _allowed_plugin_roots() -> list[Path]:
    return allowed_plugin_roots()


def _is_under_allowed_plugin_root(path: Path) -> bool:
    return is_under_allowed_plugin_root(path)


def _is_forbidden_faces_module(module_name: str | None) -> bool:
    if not module_name:
        return False
    clean = module_name.strip()
    return clean == "sentinel.faces" or clean.startswith("sentinel.faces.")


def validate_plugin_ast_no_faces(source_code: str, *, origin: str = "<plugin>") -> None:
    """AST-scan plugin Python source and reject any ``sentinel.faces`` biometric import."""
    try:
        tree = ast.parse(textwrap.dedent(source_code), filename=origin)
    except SyntaxError as exc:
        raise PluginSandboxError(
            f"Plugin source in {origin} has invalid Python syntax: {exc}"
        ) from exc

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _is_forbidden_faces_module(alias.name):
                    raise PluginSandboxError(
                        f"Plugin {origin} violates biometric isolation: import {alias.name!r} is forbidden"
                    )
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if _is_forbidden_faces_module(mod):
                raise PluginSandboxError(
                    f"Plugin {origin} violates biometric isolation: from {mod!r} import is forbidden"
                )
            if mod == "sentinel" and any(alias.name == "faces" for alias in node.names):
                raise PluginSandboxError(
                    f"Plugin {origin} violates biometric isolation: 'from sentinel import faces' is forbidden"
                )
        elif isinstance(node, ast.Call):
            fn_name = ""
            if isinstance(node.func, ast.Name):
                fn_name = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fn_name = node.func.attr
            if fn_name in {"__import__", "import_module"} and node.args:
                first = node.args[0]
                if isinstance(first, ast.Constant) and isinstance(first.value, str):
                    if _is_forbidden_faces_module(first.value):
                        raise PluginSandboxError(
                            f"Plugin {origin} violates biometric isolation: dynamic import of "
                            f"{first.value!r} is forbidden"
                        )


def _extract_entrypoint_sources(
    manifest: PluginManifest,
    plugin_instance: BasePlugin | None = None,
) -> list[tuple[str, str]]:
    """Collect inspectable Python source strings for AST biometric isolation scanning."""
    sources: list[tuple[str, str]] = []
    cfg = manifest.runtime_config or {}
    inline_src = cfg.get("source_code")
    if isinstance(inline_src, str) and inline_src.strip():
        sources.append((f"{manifest.plugin_id}:runtime_config.source_code", inline_src))

    entrypoint = (manifest.entrypoint or "").strip()
    if entrypoint:
        if "\x00" in entrypoint:
            raise PluginSandboxError("Plugin entrypoint contains invalid NUL byte")
        file_part = entrypoint.split(":", 1)[0].strip()
        if (
            not file_part
            or ".." in Path(file_part).parts
            or ".." in file_part.split("/")
            or ".." in file_part.split("\\")
        ):
            raise PluginSandboxError(
                f"Plugin entrypoint {entrypoint!r} contains forbidden path traversal"
            )

        is_path_like = (
            "/" in file_part or "\\" in file_part or file_part.endswith(".py")
        )
        if is_path_like:
            cand_path = Path(file_part)
            if cand_path.suffix != ".py":
                raise PluginSandboxError(
                    f"Plugin entrypoint path {file_part!r} must target a .py file"
                )
            if not _is_under_allowed_plugin_root(cand_path):
                raise PluginSandboxError(
                    f"Plugin entrypoint path {file_part!r} is outside allowed plugin directories"
                )
            if cand_path.is_file():
                sources.append((str(cand_path), cand_path.read_text(encoding="utf-8")))
        else:
            segments = file_part.split(".")
            if not all(seg.isidentifier() for seg in segments):
                raise PluginSandboxError(
                    f"Plugin entrypoint module {file_part!r} is not a valid module identifier"
                )
            if _is_forbidden_faces_module(file_part):
                raise PluginSandboxError(
                    f"Plugin {manifest.plugin_id!r} violates biometric isolation: entrypoint {file_part!r} is forbidden"
                )
            if not (
                file_part.startswith("sentinel.plugins.")
                or file_part.startswith("plugins.")
            ):
                raise PluginSandboxError(
                    f"Plugin entrypoint module {file_part!r} is outside allowed plugin namespaces"
                )
            try:
                spec = importlib.util.find_spec(file_part)
            except Exception as exc:
                raise PluginSandboxError(
                    f"Plugin entrypoint module {file_part!r} could not be resolved"
                ) from exc
            if spec is not None and spec.origin and spec.origin.endswith(".py"):
                origin_path = Path(spec.origin)
                if not _is_under_allowed_plugin_root(origin_path):
                    raise PluginSandboxError(
                        f"Plugin entrypoint module {file_part!r} resolves outside allowed plugin directories"
                    )
                if origin_path.is_file():
                    sources.append((str(origin_path), origin_path.read_text(encoding="utf-8")))

    if (
        plugin_instance is not None
        and type(plugin_instance) not in {ExamplePPEDetector, SandboxedONNXPluginRunner}
    ):
        try:
            cls_src = inspect.getsource(type(plugin_instance))
            sources.append((type(plugin_instance).__qualname__, cls_src))
        except (OSError, TypeError):
            pass
    return sources


class PluginRegistry:
    """Manages declarative plugin registration, signed ONNX subprocess isolation, and SLA breakers."""

    def __init__(
        self,
        *,
        vram_ledger: VRAMLedger | None = None,
        strict_gpu_manifest: bool = False,
        max_sla_breaches: int = DEFAULT_MAX_SLA_BREACHES,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._vram_ledger = vram_ledger or VRAMLedger()
        self._strict_gpu_manifest = bool(strict_gpu_manifest)
        self._max_sla_breaches = max(1, int(max_sla_breaches))
        self._clock = clock
        self._instances: dict[str, BasePlugin] = {}
        self._manifests: dict[str, PluginManifest] = {}
        self._sandbox: dict[str, PluginSandboxState] = {}
        self._tenant_breakers: dict[tuple[int | None, str], PluginSandboxState] = {}
        self._register_builtins()

    def _get_or_create_breaker_state(
        self,
        key: str,
        plugin_id: str,
        tenant_id: int | None,
    ) -> PluginSandboxState | None:
        base_state = self._sandbox.get(key)
        if base_state is None:
            return None
        if tenant_id is None or base_state.tenant_id == int(tenant_id):
            return base_state
        # Shared built-in plugin: isolate circuit-breaker state per (tenant_id, plugin_id)
        tb_key = (int(tenant_id), plugin_id)
        state = self._tenant_breakers.get(tb_key)
        if state is None:
            state = PluginSandboxState(
                plugin_id=base_state.plugin_id,
                tenant_id=int(tenant_id),
                execution_mode=base_state.execution_mode,
                is_active=base_state.is_active,
                capabilities=base_state.capabilities,
                reserved_vram_mb=base_state.reserved_vram_mb,
                declared_vram_mb=base_state.declared_vram_mb,
                vram_mb=base_state.vram_mb,
                latency_sla_ms=base_state.latency_sla_ms,
                execution_provider=base_state.execution_provider,
                max_sla_breaches=base_state.max_sla_breaches,
            )
            self._tenant_breakers[tb_key] = state
        return state

    @property
    def vram_ledger(self) -> VRAMLedger:
        return self._vram_ledger

    def _resolve_key(self, plugin_id: str, tenant_id: int | None = None) -> str:
        if tenant_id is not None:
            scoped = _scope_key(plugin_id, tenant_id)
            if scoped in self._manifests:
                return scoped
            if plugin_id in BUILTIN_PLUGIN_IDS and plugin_id in self._manifests:
                return plugin_id
            return scoped
        if plugin_id in self._manifests:
            return plugin_id
        suffix = f":{plugin_id}"
        matches = [
            key
            for key in self._manifests
            if key.startswith("tenant:") and key.endswith(suffix)
        ]
        if len(matches) == 1:
            return matches[0]
        return plugin_id

    def _register_builtins(self) -> None:
        """Register vetted built-in plugins inside the deterministic plugin VRAM slot."""
        ppe_manifest = PluginManifest(
            plugin_id="sentinel-ppe-compliance",
            name="PPE Safety Compliance Detector",
            version="1.0.0",
            plugin_type=PluginType.VISION_DETECTOR,
            description="Real-time detection of hard hats, high-vis vests, and safety goggles.",
            author="Sentinel Official",
            output_classes=["hard_hat", "safety_vest", "goggles", "no_gear"],
            runtime_config={
                "min_confidence": 0.45,
                "vram_mb": 128,
                "latency_sla_ms": 15.0,
                "require_cuda_ep": True,
                "execution_provider": CUDA_EP,
                "capabilities": list(DEFAULT_ONNX_CAPABILITIES),
            },
        )
        self.register_manifest(ppe_manifest, strict_gpu_manifest=False)

    def _validate_gpu_manifest(
        self,
        manifest: PluginManifest,
        *,
        strict: bool,
    ) -> tuple[int, float, str, int]:
        cfg = manifest.runtime_config if isinstance(manifest.runtime_config, dict) else {}

        if strict:
            missing = [
                k
                for k in ("vram_mb", "latency_sla_ms")
                if k not in cfg and getattr(manifest, k, None) is None
            ]
            has_ep = (
                "require_cuda_ep" in cfg
                or "execution_provider" in cfg
                or "providers" in cfg
            )
            if missing or not has_ep:
                raise PluginSandboxError(
                    f"Plugin {manifest.plugin_id!r} missing required GPU manifest fields: "
                    f"{missing + ([] if has_ep else ['require_cuda_ep/execution_provider'])}"
                )

        require_cuda = cfg.get("require_cuda_ep", True)
        if require_cuda is not True:
            raise PluginSandboxError(
                f"Plugin {manifest.plugin_id!r} rejected: require_cuda_ep must be True (CPU fallback forbidden)"
            )

        provider = str(cfg.get("execution_provider", CUDA_EP))
        providers_list = cfg.get("providers")
        if providers_list is not None:
            if not isinstance(providers_list, (list, tuple)) or not providers_list:
                raise PluginSandboxError(
                    f"Plugin {manifest.plugin_id!r} rejected: providers list must start with {CUDA_EP}"
                )
            first = providers_list[0]
            first_name = first[0] if isinstance(first, (list, tuple)) and first else first
            if first_name != CUDA_EP:
                raise PluginSandboxError(
                    f"Plugin {manifest.plugin_id!r} rejected: primary provider must be {CUDA_EP}, got {first_name!r}"
                )
            provider = CUDA_EP

        if provider != CUDA_EP:
            raise PluginSandboxError(
                f"Plugin {manifest.plugin_id!r} rejected: execution_provider must be {CUDA_EP}, got {provider!r}"
            )

        raw_vram = cfg.get("vram_mb", getattr(manifest, "vram_mb", DEFAULT_PLUGIN_VRAM_MB))
        try:
            vram_mb = int(raw_vram)
        except (TypeError, ValueError) as exc:
            raise PluginSandboxError(f"Invalid vram_mb={raw_vram!r}") from exc
        if vram_mb <= 0:
            raise PluginSandboxError(
                f"Plugin {manifest.plugin_id!r} rejected: vram_mb must be positive (got {vram_mb})"
            )

        raw_sla = cfg.get(
            "latency_sla_ms", getattr(manifest, "latency_sla_ms", DEFAULT_PLUGIN_SLA_MS)
        )
        try:
            sla_ms = float(raw_sla)
        except (TypeError, ValueError) as exc:
            raise PluginSandboxError(f"Invalid latency_sla_ms={raw_sla!r}") from exc
        if sla_ms <= 0.0 or sla_ms > MAX_PLUGIN_SLA_MS:
            raise PluginSandboxError(
                f"Plugin {manifest.plugin_id!r} rejected: latency_sla_ms must be in (0, {MAX_PLUGIN_SLA_MS}], got {sla_ms}"
            )

        max_breaches = max(1, int(cfg.get("max_sla_breaches", self._max_sla_breaches)))
        return vram_mb, sla_ms, provider, max_breaches

    def _validate_cpu_sandbox_manifest(
        self,
        manifest: PluginManifest,
        *,
        execution_provider: str = CPU_EP,
    ) -> tuple[int, float, str, int]:
        """Validate SLA/budget fields for an RLIMIT_AS CPU-sandboxed ONNX plugin (0 MB GPU VRAM)."""
        cfg = manifest.runtime_config if isinstance(manifest.runtime_config, dict) else {}

        raw_sla = cfg.get(
            "latency_sla_ms", getattr(manifest, "latency_sla_ms", DEFAULT_PLUGIN_SLA_MS)
        )
        try:
            sla_ms = float(raw_sla)
        except (TypeError, ValueError) as exc:
            raise PluginSandboxError(f"Invalid latency_sla_ms={raw_sla!r}") from exc
        if sla_ms <= 0.0 or sla_ms > MAX_PLUGIN_SLA_MS:
            raise PluginSandboxError(
                f"Plugin {manifest.plugin_id!r} rejected: latency_sla_ms must be in (0, {MAX_PLUGIN_SLA_MS}], got {sla_ms}"
            )

        max_breaches = max(1, int(cfg.get("max_sla_breaches", self._max_sla_breaches)))
        return 0, sla_ms, execution_provider, max_breaches

    def list_loaded_plugins(self, *, tenant_id: int | None = None) -> list[dict[str, Any]]:
        """List registered in-memory plugins with truthful execution mode and VRAM state."""
        items: list[dict[str, Any]] = []
        for key, m in self._manifests.items():
            sandbox_state = self._sandbox.get(key)
            entry_tid = sandbox_state.tenant_id if sandbox_state is not None else None
            if tenant_id is not None and entry_tid not in (None, int(tenant_id)):
                continue
            execution_mode = (
                sandbox_state.execution_mode if sandbox_state is not None else "metadata_only"
            )
            is_active = sandbox_state.is_active if sandbox_state is not None else False
            capabilities = list(sandbox_state.capabilities) if sandbox_state is not None else []
            reserved_vram_mb = (
                sandbox_state.reserved_vram_mb if sandbox_state is not None else 0
            )
            items.append(
                {
                    "plugin_id": m.plugin_id,
                    "tenant_id": entry_tid,
                    "execution_mode": execution_mode,
                    "execution_provider": (
                        sandbox_state.execution_provider if sandbox_state is not None else None
                    ),
                    "is_active": is_active,
                    "capabilities": capabilities,
                    "reserved_vram_mb": reserved_vram_mb,
                    "manifest": m.to_dict(),
                    "is_initialized": self._instances.get(key, None) is not None,
                    "sandbox": sandbox_state.to_dict() if sandbox_state is not None else None,
                }
            )
        return items

    def get_plugin_state(
        self, plugin_id: str, *, tenant_id: int | None = None
    ) -> PluginSandboxState | None:
        """Return the ``PluginSandboxState`` for ``(tenant_id, plugin_id)`` if registered."""
        key = self._resolve_key(plugin_id, tenant_id)
        return self._get_or_create_breaker_state(key, plugin_id, tenant_id)

    def get_last_execution_telemetry(
        self, plugin_id: str, *, tenant_id: int | None = None
    ) -> dict[str, Any] | None:
        """Return the latest subprocess isolation telemetry for a signed ONNX plugin."""
        key = self._resolve_key(plugin_id, tenant_id)
        inst = self._instances.get(key)
        if isinstance(inst, SandboxedONNXPluginRunner):
            return inst.last_execution_telemetry
        return None

    def get_plugin_health(
        self, plugin_id: str, *, tenant_id: int | None = None
    ) -> dict[str, Any]:
        key = self._resolve_key(plugin_id, tenant_id)
        state = self._get_or_create_breaker_state(key, plugin_id, tenant_id)
        if state is None:
            raise KeyError(f"Plugin '{plugin_id}' not found")
        return state.to_dict()

    def reset_circuit_breaker(
        self, plugin_id: str, *, tenant_id: int | None = None
    ) -> None:
        key = self._resolve_key(plugin_id, tenant_id)
        state = self._get_or_create_breaker_state(key, plugin_id, tenant_id)
        if state is None:
            raise KeyError(f"Plugin '{plugin_id}' not found")
        state.reset()

    def unregister_plugin(
        self, plugin_id: str, *, tenant_id: int | None = None
    ) -> bool:
        """Shutdown, release VRAM ledger reservation, and remove ``plugin_id``."""
        if tenant_id is not None:
            keys = [_scope_key(plugin_id, tenant_id)]
        elif plugin_id in self._manifests or plugin_id in self._instances:
            keys = [plugin_id]
        else:
            suffix = f":{plugin_id}"
            keys = [
                k
                for k in list(self._manifests.keys())
                if k.startswith("tenant:") and k.endswith(suffix)
            ] or [plugin_id]

        removed_any = False
        for key in keys:
            inst = self._instances.pop(key, None)
            if inst is not None:
                try:
                    inst.shutdown()
                except Exception:
                    pass
            had_manifest = self._manifests.pop(key, None) is not None
            self._sandbox.pop(key, None)
            for tb_key in [k for k in self._tenant_breakers if k[1] == plugin_id and (tenant_id is None or k[0] == int(tenant_id))]:
                self._tenant_breakers.pop(tb_key, None)
            freed = self._vram_ledger.release(SLOT_PLUGIN_SANDBOX, key)
            removed_any = removed_any or had_manifest or inst is not None or freed > 0
        return removed_any

    def _check_tenant_vram_quota(
        self,
        *,
        tenant_id: int | None,
        key: str,
        requested_vram_mb: int,
    ) -> None:
        if tenant_id is None or requested_vram_mb <= 0:
            return
        tid_int = int(tenant_id)
        used_vram = sum(
            max(state.reserved_vram_mb, state.declared_vram_mb)
            for s_key, state in self._sandbox.items()
            if state.tenant_id == tid_int and s_key != key
        )
        if used_vram + requested_vram_mb > MAX_TENANT_PLUGIN_VRAM_MB:
            raise PluginSandboxError(
                f"Tenant plugin VRAM quota exceeded ({used_vram + requested_vram_mb}MB > {MAX_TENANT_PLUGIN_VRAM_MB}MB)"
            )

    def register_manifest(
        self,
        manifest: PluginManifest,
        *,
        plugin_instance: BasePlugin | None = None,
        strict_gpu_manifest: bool | None = None,
        tenant_id: int | None = None,
    ) -> BasePlugin | None:
        """Validate declarative plugin protocol, enforce capabilities/signatures, and register plugin.

        Execution modes:
        - ``builtin``: vetted built-in plugin (or explicitly injected test ``plugin_instance``).
        - ``signed_onnx_sandbox``: Ed25519-signed ONNX bundle verified by signature + SHA-256 and
          executed inside an isolated ``multiprocessing("spawn")`` subprocess.
        - ``metadata_only``: custom registration without a verified signed ONNX bundle; persisted
          as ``is_active=False``, reserves ``0 MB`` in ``VRAMLedger``, and raises
          ``PluginNotExecutableError`` if executed.
        """
        cfg = manifest.runtime_config if isinstance(manifest.runtime_config, dict) else {}
        strict = (
            self._strict_gpu_manifest
            if strict_gpu_manifest is None
            else bool(strict_gpu_manifest)
        )

        # 1. Validate explicit top-level capability grants BEFORE touching VRAM or files.
        raw_top_caps = cfg.get("capabilities")
        top_caps = validate_capabilities(raw_top_caps, default_if_none=())

        # 2. AST biometric isolation & entrypoint path traversal check BEFORE VRAM reservation.
        for origin, src in _extract_entrypoint_sources(manifest, plugin_instance):
            validate_plugin_ast_no_faces(src, origin=origin)

        # 3. Parse signed ONNX bundle (if any signed bundle fields are present).
        signed_bundle = parse_signed_onnx_bundle(cfg)

        key = _scope_key(manifest.plugin_id, tenant_id)
        prev_inst = self._instances.get(key)
        prev_state = self._sandbox.get(key)

        # ── Case A: Built-in vetted plugin (or explicitly injected Python test instance) ──
        if plugin_instance is not None or manifest.plugin_id in BUILTIN_PLUGIN_IDS:
            is_cpu_sandbox_runner = (
                isinstance(plugin_instance, SandboxedONNXPluginRunner)
                and getattr(plugin_instance, "execution_provider", CPU_EP) != CUDA_EP
            )
            if is_cpu_sandbox_runner:
                vram_mb, sla_ms, provider, max_breaches = self._validate_cpu_sandbox_manifest(
                    manifest,
                    execution_provider=getattr(plugin_instance, "execution_provider", CPU_EP),
                )
                self._vram_ledger.release(SLOT_PLUGIN_SANDBOX, key)
            else:
                vram_mb, sla_ms, provider, max_breaches = self._validate_gpu_manifest(
                    manifest, strict=strict
                )
                self._check_tenant_vram_quota(
                    tenant_id=tenant_id, key=key, requested_vram_mb=vram_mb
                )
                try:
                    self._vram_ledger.reserve(SLOT_PLUGIN_SANDBOX, key, vram_mb)
                except VRAMAllocationError as exc:
                    raise PluginSandboxError(str(exc)) from exc

            if plugin_instance is None:
                plugin_instance = ExamplePPEDetector(manifest)

            try:
                plugin_instance.initialize(manifest.runtime_config)
            except Exception:
                if prev_state is not None and prev_state.reserved_vram_mb > 0:
                    self._vram_ledger.reserve(
                        SLOT_PLUGIN_SANDBOX, key, prev_state.reserved_vram_mb
                    )
                else:
                    self._vram_ledger.release(SLOT_PLUGIN_SANDBOX, key)
                raise

            if prev_inst is not None and prev_inst is not plugin_instance:
                try:
                    prev_inst.shutdown()
                except Exception:
                    pass

            caps = top_caps or DEFAULT_ONNX_CAPABILITIES
            self._manifests[key] = manifest
            self._instances[key] = plugin_instance
            self._sandbox[key] = PluginSandboxState(
                plugin_id=manifest.plugin_id,
                tenant_id=tenant_id,
                execution_mode=(
                    "signed_onnx_sandbox"
                    if isinstance(plugin_instance, SandboxedONNXPluginRunner)
                    else "builtin"
                ),
                is_active=True,
                capabilities=caps,
                reserved_vram_mb=vram_mb,
                declared_vram_mb=vram_mb,
                vram_mb=vram_mb,
                latency_sla_ms=sla_ms,
                execution_provider=provider,
                max_sla_breaches=max_breaches,
            )
            return plugin_instance

        # ── Case B: Verified Ed25519-Signed ONNX Subprocess Sandbox ──────────────────
        if signed_bundle is not None:
            if (manifest.entrypoint or "").strip() or cfg.get("source_code"):
                raise PluginSandboxError(
                    "Signed ONNX plugins are strictly declarative and must not specify Python entrypoints or source_code"
                )

            # Verify Ed25519 manifest signature + streaming ONNX SHA-256 BEFORE reserving VRAM!
            verified_model_path = verify_signed_onnx_bundle(
                bundle=signed_bundle,
                plugin_id=manifest.plugin_id,
                version=manifest.version,
                plugin_type=manifest.plugin_type.value,
                output_classes=manifest.output_classes,
            )

            runner = SandboxedONNXPluginRunner(
                manifest,
                bundle=signed_bundle,
                verified_model_path=verified_model_path,
            )
            effective_provider = runner.execution_provider
            if effective_provider == CUDA_EP:
                vram_mb, sla_ms, provider, max_breaches = self._validate_gpu_manifest(
                    manifest, strict=strict
                )
                self._check_tenant_vram_quota(
                    tenant_id=tenant_id, key=key, requested_vram_mb=vram_mb
                )
                try:
                    self._vram_ledger.reserve(SLOT_PLUGIN_SANDBOX, key, vram_mb)
                except VRAMAllocationError as exc:
                    raise PluginSandboxError(str(exc)) from exc
            else:
                # Sandboxed under RLIMIT_AS with CPUExecutionProvider: reserve 0 MB GPU VRAM
                # so VRAMLedger truthfully matches real GPU memory usage.
                vram_mb, sla_ms, provider, max_breaches = self._validate_cpu_sandbox_manifest(
                    manifest, execution_provider=effective_provider
                )
                self._vram_ledger.release(SLOT_PLUGIN_SANDBOX, key)

            try:
                runner.initialize(manifest.runtime_config)
            except Exception:
                if prev_state is not None and prev_state.reserved_vram_mb > 0:
                    self._vram_ledger.reserve(
                        SLOT_PLUGIN_SANDBOX, key, prev_state.reserved_vram_mb
                    )
                else:
                    self._vram_ledger.release(SLOT_PLUGIN_SANDBOX, key)
                raise

            if prev_inst is not None and prev_inst is not runner:
                try:
                    prev_inst.shutdown()
                except Exception:
                    pass

            self._manifests[key] = manifest
            self._instances[key] = runner
            self._sandbox[key] = PluginSandboxState(
                plugin_id=manifest.plugin_id,
                tenant_id=tenant_id,
                execution_mode="signed_onnx_sandbox",
                is_active=True,
                capabilities=signed_bundle.capabilities,
                reserved_vram_mb=vram_mb,
                declared_vram_mb=vram_mb,
                vram_mb=vram_mb,
                latency_sla_ms=sla_ms,
                execution_provider=provider,
                max_sla_breaches=max_breaches,
            )
            return runner

        # ── Case C: Metadata-Only Registration (0 MB VRAM, Not Executable) ───────────
        vram_mb, sla_ms, provider, max_breaches = self._validate_gpu_manifest(
            manifest, strict=strict
        )
        if strict:
            slot = self._vram_ledger.slot(SLOT_PLUGIN_SANDBOX)
            existing_alloc = slot.allocations.get(key, 0)
            available_mb = slot.cap_mb - (slot.allocated_mb - existing_alloc)
            if vram_mb > available_mb:
                raise PluginSandboxError(
                    f"Slot '{SLOT_PLUGIN_SANDBOX}' budget exceeded: requested "
                    f"{vram_mb}MB > {available_mb}MB available"
                )

        explicit_declared_vram = vram_mb if "vram_mb" in cfg else 0
        self._check_tenant_vram_quota(
            tenant_id=tenant_id, key=key, requested_vram_mb=explicit_declared_vram
        )

        # Metadata-only plugins NEVER reserve VRAM in VRAMLedger and NEVER instantiate a fake detector.
        if prev_inst is not None:
            try:
                prev_inst.shutdown()
            except Exception:
                pass
        self._instances.pop(key, None)
        self._vram_ledger.release(SLOT_PLUGIN_SANDBOX, key)

        self._manifests[key] = manifest
        self._sandbox[key] = PluginSandboxState(
            plugin_id=manifest.plugin_id,
            tenant_id=tenant_id,
            execution_mode="metadata_only",
            is_active=False,
            capabilities=top_caps,
            reserved_vram_mb=0,
            declared_vram_mb=explicit_declared_vram,
            vram_mb=0,
            latency_sla_ms=sla_ms,
            execution_provider=provider,
            max_sla_breaches=max_breaches,
        )
        return None

    def execute_detector(
        self,
        plugin_id: str,
        frame: Any,
        confidence_threshold: float = 0.4,
        *,
        tenant_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Invoke an active builtin or signed ONNX vision detector behind the SLA circuit breaker."""
        key = self._resolve_key(plugin_id, tenant_id)
        state = self._get_or_create_breaker_state(key, plugin_id, tenant_id)
        if state is not None and state.execution_mode == "metadata_only":
            raise PluginNotExecutableError("plugin_not_executable_metadata_only")

        plugin = self._instances.get(key)
        if not plugin or not isinstance(plugin, VisionDetectorPlugin):
            raise KeyError(f"Vision detector plugin '{plugin_id}' not found or not active")

        if state is not None and state.is_open:
            state.skipped_open += 1
            logger.warning(
                "Skipping quarantined plugin '%s' (circuit breaker open: %s)",
                plugin_id,
                state.trip_reason,
            )
            return []

        t0 = float(self._clock())
        try:
            detections = plugin.detect(frame, confidence_threshold)
        except PluginTimeoutError as exc:
            elapsed_ms = max(0.0, (float(self._clock()) - t0) * 1000.0)
            if state is not None:
                state.last_latency_ms = elapsed_ms
                state.errors += 1
                if state.errors >= state.max_sla_breaches:
                    state.trip(f"timeout: {str(exc)[:160]}", float(self._clock()))
            logger.error("Plugin '%s' timed out in sandbox: %s", plugin_id, exc)
            raise
        except (PluginNotExecutableError, PluginSignatureError, PluginCapabilityError):
            raise
        except Exception as exc:
            elapsed_ms = max(0.0, (float(self._clock()) - t0) * 1000.0)
            if state is not None:
                state.last_latency_ms = elapsed_ms
                state.errors += 1
                msg = str(exc)
                if "out of memory" in msg.lower() or state.errors >= state.max_sla_breaches:
                    state.trip(f"runtime_error: {msg[:160]}", float(self._clock()))
            logger.error("Plugin '%s' execution error: %s", plugin_id, exc)
            return []

        elapsed_ms = max(0.0, (float(self._clock()) - t0) * 1000.0)
        if state is not None:
            state.executions += 1
            state.last_latency_ms = elapsed_ms
            reported_vram = getattr(plugin, "runtime_vram_mb", None)
            if reported_vram is not None and float(reported_vram) > float(state.vram_mb):
                state.trip(
                    f"vram_cap_exceeded ({float(reported_vram):.1f}MB > {state.vram_mb}MB)",
                    float(self._clock()),
                )
                logger.error(
                    "Plugin '%s' tripped VRAM circuit breaker: %s",
                    plugin_id,
                    state.trip_reason,
                )
                return []

            if elapsed_ms > state.latency_sla_ms:
                state.sla_breaches += 1
                if state.sla_breaches >= state.max_sla_breaches:
                    state.trip(
                        f"latency_sla_exceeded ({elapsed_ms:.2f}ms > {state.latency_sla_ms:.2f}ms)",
                        float(self._clock()),
                    )
                    logger.warning(
                        "Plugin '%s' tripped SLA circuit breaker after %d breaches: %s",
                        plugin_id,
                        state.sla_breaches,
                        state.trip_reason,
                    )
            else:
                state.sla_breaches = 0

        return detections

    async def sync_installed_plugins_from_db(self, db: AsyncSession, tenant_id: int) -> None:
        """Synchronize installed DB plugins for ``tenant_id`` with in-memory registry state."""
        res = await db.execute(
            select(InstalledPlugin).where(InstalledPlugin.tenant_id == tenant_id)
        )
        db_plugins = res.scalars().all()
        db_by_id = {p.plugin_id: p for p in db_plugins}

        # Release any previously loaded tenant-scoped plugins that were removed or deactivated.
        prefix = f"tenant:{int(tenant_id)}:"
        for existing_key in list(self._manifests.keys()):
            if existing_key.startswith(prefix):
                pid = existing_key[len(prefix):]
                row = db_by_id.get(pid)
                existing_state = self._sandbox.get(existing_key)
                if row is None:
                    self.unregister_plugin(pid, tenant_id=tenant_id)
                elif (
                    not row.is_active
                    and existing_state is not None
                    and existing_state.execution_mode != "metadata_only"
                ):
                    self.unregister_plugin(pid, tenant_id=tenant_id)

        for p in db_plugins:
            if p.plugin_id in BUILTIN_PLUGIN_IDS:
                continue
            scoped_key = _scope_key(p.plugin_id, tenant_id)
            cfg = p.config_json if isinstance(p.config_json, dict) else {}
            has_bundle = any(
                cfg.get(k) is not None
                for k in (
                    "signed_onnx_bundle",
                    "onnx_model_path",
                    "onnx_sha256",
                    "manifest_signature_b64",
                    "signing_public_key_pem",
                )
            )
            # Only load active signed bundles or metadata-only records (0 MB VRAM).
            if not p.is_active and has_bundle:
                continue
            if scoped_key not in self._manifests:
                manifest = PluginManifest(
                    plugin_id=p.plugin_id,
                    name=p.name,
                    version=p.version,
                    plugin_type=PluginType(p.plugin_type),
                    description=p.description or "",
                    author=p.author or "",
                    entrypoint=p.entrypoint or "",
                    output_classes=p.output_classes or [],
                    runtime_config=cfg,
                )
                try:
                    self.register_manifest(manifest, tenant_id=tenant_id)
                except PluginSandboxError as exc:
                    logger.error("Refused unsafe DB plugin '%s': %s", p.plugin_id, exc)


# Global Plugin Registry Singleton
global_plugin_registry = PluginRegistry()
