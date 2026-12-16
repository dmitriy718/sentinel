"""Plugin Registry, GPU Sandbox Validator, and SLA Circuit-Breaker Manager."""

from __future__ import annotations

import ast
import importlib.util
import inspect
import logging
import os
import tempfile
import textwrap
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

try:
    import numpy as np
except ImportError:
    np = None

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

logger = logging.getLogger("sentinel.plugins.registry")

CUDA_EP = "CUDAExecutionProvider"
DEFAULT_PLUGIN_VRAM_MB = 128
MAX_TENANT_PLUGIN_VRAM_MB = 256
DEFAULT_PLUGIN_SLA_MS = 15.0
MAX_PLUGIN_SLA_MS = 250.0
DEFAULT_MAX_SLA_BREACHES = 3


class PluginSandboxError(VRAMAllocationError, ValueError):
    """Raised when a plugin violates GPU provider pinning, VRAM cap, or biometric isolation."""


@dataclass
class PluginSandboxState:
    """Per-plugin GPU sandbox reservation and runtime SLA circuit-breaker state."""

    plugin_id: str
    vram_mb: int
    latency_sla_ms: float
    execution_provider: str = CUDA_EP
    max_sla_breaches: int = DEFAULT_MAX_SLA_BREACHES
    tenant_id: int | None = None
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
    roots: list[Path] = [
        Path(__file__).resolve().parent,
        (Path(__file__).resolve().parents[2] / "plugins").resolve(),
    ]
    custom_dir = (os.environ.get("SENTINEL_PLUGINS_DIR") or "").strip()
    if custom_dir:
        roots.append(Path(custom_dir).resolve())
    env = (
        os.environ.get("SENTINEL_ENVIRONMENT")
        or os.environ.get("SENTINEL_ENV")
        or "development"
    ).strip().lower()
    if env != "production":
        roots.append(Path(tempfile.gettempdir()).resolve())
    return roots


def _is_under_allowed_plugin_root(path: Path) -> bool:
    resolved = path.resolve()
    return any(
        resolved == root or root in resolved.parents
        for root in _allowed_plugin_roots()
    )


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
        raise PluginSandboxError(f"Plugin source in {origin} has invalid Python syntax: {exc}") from exc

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

    if plugin_instance is not None and type(plugin_instance) is not ExamplePPEDetector:
        try:
            cls_src = inspect.getsource(type(plugin_instance))
            sources.append((type(plugin_instance).__qualname__, cls_src))
        except (OSError, TypeError):
            pass
    return sources


class PluginRegistry:
    """Manages dynamic plugin registration, GPU sandbox validation, and SLA circuit breakers."""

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
        self._register_builtins()

    @property
    def vram_ledger(self) -> VRAMLedger:
        return self._vram_ledger

    def _resolve_key(self, plugin_id: str, tenant_id: int | None = None) -> str:
        if tenant_id is not None:
            scoped = _scope_key(plugin_id, tenant_id)
            if scoped in self._manifests:
                return scoped
            if plugin_id == "sentinel-ppe-compliance" and plugin_id in self._manifests:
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
        """Register built-in reference plugins inside the deterministic plugin VRAM slot."""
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

    def list_loaded_plugins(self, *, tenant_id: int | None = None) -> list[dict[str, Any]]:
        """List currently loaded in-memory plugins and their GPU sandbox state."""
        items: list[dict[str, Any]] = []
        for key, m in self._manifests.items():
            sandbox_state = self._sandbox.get(key)
            entry_tid = sandbox_state.tenant_id if sandbox_state is not None else None
            if tenant_id is not None and entry_tid not in (None, int(tenant_id)):
                continue
            items.append(
                {
                    "plugin_id": m.plugin_id,
                    "tenant_id": entry_tid,
                    "manifest": m.to_dict(),
                    "is_initialized": self._instances.get(key, None) is not None,
                    "sandbox": sandbox_state.to_dict() if sandbox_state is not None else None,
                }
            )
        return items

    def get_plugin_health(
        self, plugin_id: str, *, tenant_id: int | None = None
    ) -> dict[str, Any]:
        key = self._resolve_key(plugin_id, tenant_id)
        state = self._sandbox.get(key)
        if state is None:
            raise KeyError(f"Plugin '{plugin_id}' not found")
        return state.to_dict()

    def reset_circuit_breaker(
        self, plugin_id: str, *, tenant_id: int | None = None
    ) -> None:
        key = self._resolve_key(plugin_id, tenant_id)
        state = self._sandbox.get(key)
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
            self._manifests.pop(key, None)
            self._sandbox.pop(key, None)
            freed = self._vram_ledger.release(SLOT_PLUGIN_SANDBOX, key)
            removed_any = removed_any or inst is not None or freed > 0
        return removed_any

    def register_manifest(
        self,
        manifest: PluginManifest,
        *,
        plugin_instance: BasePlugin | None = None,
        strict_gpu_manifest: bool | None = None,
        tenant_id: int | None = None,
    ) -> BasePlugin:
        """Validate GPU sandbox contract, reserve VRAM, and instantiate plugin."""
        strict = self._strict_gpu_manifest if strict_gpu_manifest is None else bool(strict_gpu_manifest)
        vram_mb, sla_ms, provider, max_breaches = self._validate_gpu_manifest(
            manifest, strict=strict
        )

        # AST biometric isolation check BEFORE initializing or reserving VRAM.
        for origin, src in _extract_entrypoint_sources(manifest, plugin_instance):
            validate_plugin_ast_no_faces(src, origin=origin)

        key = _scope_key(manifest.plugin_id, tenant_id)
        prev_inst = self._instances.get(key)
        prev_state = self._sandbox.get(key)

        if tenant_id is not None:
            tid_int = int(tenant_id)
            used_vram = sum(
                state.vram_mb
                for s_key, state in self._sandbox.items()
                if state.tenant_id == tid_int and s_key != key
            )
            if used_vram + vram_mb > MAX_TENANT_PLUGIN_VRAM_MB:
                raise PluginSandboxError(
                    f"Tenant plugin VRAM quota exceeded ({used_vram + vram_mb}MB > {MAX_TENANT_PLUGIN_VRAM_MB}MB)"
                )

        # Deterministic 1,024 MB plugin sandbox reservation in VRAMLedger.
        try:
            self._vram_ledger.reserve(SLOT_PLUGIN_SANDBOX, key, vram_mb)
        except VRAMAllocationError as exc:
            raise PluginSandboxError(str(exc)) from exc

        if plugin_instance is None:
            if manifest.plugin_id == "sentinel-ppe-compliance":
                plugin_instance = ExamplePPEDetector(manifest)
            else:
                class GenericVisionDetector(VisionDetectorPlugin):
                    def detect(self, frame: Any, confidence_threshold: float = 0.4) -> list[dict[str, Any]]:
                        h, w = (
                            frame.shape[:2]
                            if (frame is not None and hasattr(frame, "shape"))
                            else (720, 1280)
                        )
                        classes = self.manifest.output_classes or ["custom_object"]
                        return [
                            {
                                "bbox": [int(w * 0.1), int(h * 0.1), int(w * 0.5), int(h * 0.5)],
                                "class_name": classes[0],
                                "confidence": 0.88,
                            }
                        ]

                plugin_instance = GenericVisionDetector(manifest)

        try:
            plugin_instance.initialize(manifest.runtime_config)
        except Exception:
            if prev_state is not None:
                self._vram_ledger.reserve(SLOT_PLUGIN_SANDBOX, key, prev_state.vram_mb)
            else:
                self._vram_ledger.release(SLOT_PLUGIN_SANDBOX, key)
            raise

        if prev_inst is not None and prev_inst is not plugin_instance:
            try:
                prev_inst.shutdown()
            except Exception:
                pass

        self._manifests[key] = manifest
        self._instances[key] = plugin_instance
        self._sandbox[key] = PluginSandboxState(
            plugin_id=manifest.plugin_id,
            tenant_id=tenant_id,
            vram_mb=vram_mb,
            latency_sla_ms=sla_ms,
            execution_provider=provider,
            max_sla_breaches=max_breaches,
        )
        return plugin_instance

    def execute_detector(
        self,
        plugin_id: str,
        frame: Any,
        confidence_threshold: float = 0.4,
        *,
        tenant_id: int | None = None,
    ) -> list[dict[str, Any]]:
        """Safely invoke custom vision detector plugin behind an SLA/VRAM circuit breaker."""
        key = self._resolve_key(plugin_id, tenant_id)
        plugin = self._instances.get(key)
        if not plugin or not isinstance(plugin, VisionDetectorPlugin):
            raise KeyError(f"Vision detector plugin '{plugin_id}' not found or not active")

        state = self._sandbox.get(key)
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
                logger.error("Plugin '%s' tripped VRAM circuit breaker: %s", plugin_id, state.trip_reason)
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
        """Load and instantiate all active plugins configured in the database for ``tenant_id``."""
        res = await db.execute(
            select(InstalledPlugin).where(
                InstalledPlugin.tenant_id == tenant_id,
                InstalledPlugin.is_active == True,  # noqa: E712
            )
        )
        db_plugins = res.scalars().all()
        active_ids = {p.plugin_id for p in db_plugins}

        # Release any previously loaded tenant-scoped plugins that were deactivated or removed.
        prefix = f"tenant:{int(tenant_id)}:"
        for existing_key in list(self._manifests.keys()):
            if existing_key.startswith(prefix):
                pid = existing_key[len(prefix):]
                if pid not in active_ids:
                    self.unregister_plugin(pid, tenant_id=tenant_id)

        for p in db_plugins:
            scoped_key = _scope_key(p.plugin_id, tenant_id)
            if scoped_key not in self._manifests and p.plugin_id != "sentinel-ppe-compliance":
                manifest = PluginManifest(
                    plugin_id=p.plugin_id,
                    name=p.name,
                    version=p.version,
                    plugin_type=PluginType(p.plugin_type),
                    description=p.description or "",
                    author=p.author or "",
                    entrypoint=p.entrypoint or "",
                    output_classes=p.output_classes or [],
                    runtime_config=p.config_json or {},
                )
                try:
                    self.register_manifest(manifest, tenant_id=tenant_id)
                except PluginSandboxError as exc:
                    logger.error("Refused unsafe DB plugin '%s': %s", p.plugin_id, exc)


# Global Plugin Registry Singleton
global_plugin_registry = PluginRegistry()
