"""Real Signed ONNX Subprocess Sandbox & Plugin Isolation Tests (Rank 36 / F-19)."""

from __future__ import annotations

import os
from pathlib import Path
import time
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
import numpy as np
import onnx
from onnx import TensorProto, helper
import pytest

from sentinel.gpu_runtime.vram_ledger import SLOT_PLUGIN_SANDBOX, VRAMLedger
from sentinel.models.base import get_session
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.plugins.base import PluginManifest, PluginType
from sentinel.plugins.registry import (
    CPU_EP,
    PluginCapabilityError,
    PluginNotExecutableError,
    PluginRegistry,
    PluginSignatureError,
    PluginTimeoutError,
    SandboxedONNXPluginRunner,
    SignedONNXBundle,
    global_plugin_registry,
    resolve_trusted_plugin_public_key_pem,
)
from sentinel.plugins.sandbox import (
    DEFAULT_SANDBOX_MAX_MEMORY_MB,
    compute_file_sha256,
    sign_onnx_plugin_manifest,
    verify_signed_onnx_bundle,
)
from sentinel.utils.security import hash_password
from tests.conftest import _make_client, _seed_base, _setup_db


def _build_real_onnx_detector_model(
    target_path: Path,
    *,
    bbox_offset: tuple[float, float, float, float] = (12.0, 24.0, 140.0, 220.0),
    score: float = 0.92,
    class_idx: float = 0.0,
) -> Path:
    """Create a real, valid ONNX graph that computes detections from the input tensor.

    Input ``frame_features`` has shape ``[1, 4]`` (``[h, w, c, mean_intensity]``).
    The graph computes ``scaled = frame_features * 0.0`` (actually consuming the input
    in ONNX Runtime) and emits a ``[1, 6]`` detection tensor ``[x1, y1, x2, y2, score, cls]``.
    """
    x_info = helper.make_tensor_value_info("frame_features", TensorProto.FLOAT, [1, 4])
    y_info = helper.make_tensor_value_info("detections", TensorProto.FLOAT, [1, 6])

    # Project [1, 4] -> [1, 6] via MatMul with weight matrix (4, 6) + Add bias (1, 6)
    # so the ONNX graph genuinely executes linear algebra on the input frame features.
    weights = np.zeros((4, 6), dtype=np.float32)
    weights[3, 4] = 0.01  # tiny dependence on mean frame intensity
    bias = np.array(
        [[bbox_offset[0], bbox_offset[1], bbox_offset[2], bbox_offset[3], score, class_idx]],
        dtype=np.float32,
    )

    w_tensor = helper.make_tensor("W", TensorProto.FLOAT, [4, 6], weights.flatten().tolist())
    b_tensor = helper.make_tensor("B", TensorProto.FLOAT, [1, 6], bias.flatten().tolist())

    mm_node = helper.make_node("MatMul", inputs=["frame_features", "W"], outputs=["proj"])
    add_node = helper.make_node("Add", inputs=["proj", "B"], outputs=["detections"])

    graph = helper.make_graph(
        [mm_node, add_node],
        "sentinel_tiny_detector",
        [x_info],
        [y_info],
        initializer=[w_tensor, b_tensor],
    )
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
    model.ir_version = 8
    onnx.checker.check_model(model)
    onnx.save(model, str(target_path))
    return target_path


def _generate_signing_keypair() -> tuple[Ed25519PrivateKey, str]:
    priv = Ed25519PrivateKey.generate()
    pub_pem = priv.public_key().public_bytes(
        Encoding.PEM, PublicFormat.SubjectPublicKeyInfo
    ).decode("ascii")
    return priv, pub_pem


def _make_signed_bundle_payload(
    *,
    model_path: Path,
    priv_key: Ed25519PrivateKey,
    pub_pem: str,
    plugin_id: str,
    version: str = "1.0.0",
    plugin_type: str = "vision_detector",
    output_classes: list[str] | None = None,
    capabilities: list[str] | None = None,
    max_memory_mb: int = DEFAULT_SANDBOX_MAX_MEMORY_MB,
    timeout_ms: int = 8000,
) -> dict[str, Any]:
    classes = output_classes if output_classes is not None else ["forklift", "pallet"]
    caps = capabilities if capabilities is not None else ["vision_detect", "read_frame_readonly"]
    sha = compute_file_sha256(model_path)
    sig_b64 = sign_onnx_plugin_manifest(
        private_key=priv_key,
        plugin_id=plugin_id,
        version=version,
        plugin_type=plugin_type,
        onnx_sha256=sha,
        capabilities=caps,
        output_classes=classes,
        max_memory_mb=max_memory_mb,
        timeout_ms=timeout_ms,
    )
    return {
        "onnx_model_path": str(model_path),
        "onnx_sha256": sha,
        "manifest_signature_b64": sig_b64,
        "signing_public_key_pem": pub_pem,
        "capabilities": caps,
        "max_memory_mb": max_memory_mb,
        "timeout_ms": timeout_ms,
    }


def _hanging_sandbox_worker(payload: dict[str, Any], conn: Any) -> None:
    """Top-level picklable spawn worker used solely to prove parent timeout kill."""
    del payload
    try:
        time.sleep(30.0)
    finally:
        try:
            conn.close()
        except Exception:
            pass


# ── (a) Real ONNX Model Executed Inside Isolated Spawn Subprocess ─────────


@pytest.mark.asyncio
async def test_signed_onnx_plugin_executes_in_isolated_spawn_subprocess(
    authed_client,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    model_path = _build_real_onnx_detector_model(
        tmp_path / "forklift_v1.onnx",
        bbox_offset=(15.0, 30.0, 180.0, 260.0),
        score=0.91,
        class_idx=0.0,
    )
    priv, pub_pem = _generate_signing_keypair()
    plugin_id = "signed-forklift-onnx-v1"
    bundle_payload = _make_signed_bundle_payload(
        model_path=model_path,
        priv_key=priv,
        pub_pem=pub_pem,
        plugin_id=plugin_id,
        output_classes=["forklift", "pallet"],
    )

    # Plant a secret canary in the parent environment to prove child env stripping.
    monkeypatch.setenv("SENTINEL_SANDBOX_SECRET_CANARY", "must-never-leak-to-worker")
    base_vram = global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb

    reg_res = await authed_client.post(
        "/api/plugins/register",
        json={
            "plugin_id": plugin_id,
            "name": "Signed Forklift ONNX Detector",
            "version": "1.0.0",
            "plugin_type": "vision_detector",
            "output_classes": ["forklift", "pallet"],
            "signed_onnx_bundle": bundle_payload,
            "config": {"vram_mb": 96},
        },
    )
    assert reg_res.status_code == 201, reg_res.text
    reg_body = reg_res.json()
    assert reg_body["execution_mode"] == "signed_onnx_sandbox"
    assert reg_body["is_active"] is True
    assert reg_body["status"] == "signed_onnx_sandbox_active"
    # CPUExecutionProvider sandbox under RLIMIT_AS reserves 0 MB of GPU VRAM.
    assert reg_body["reserved_vram_mb"] == 0
    assert set(reg_body["capabilities"]) == {"vision_detect", "read_frame_readonly"}
    assert (
        global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb
        == base_vram
    )

    # GET /api/plugins and GET /api/plugins/{id} expose truthful execution mode, provider & VRAM.
    get_res = await authed_client.get(f"/api/plugins/{plugin_id}")
    assert get_res.status_code == 200
    info = get_res.json()
    assert info["execution_mode"] == "signed_onnx_sandbox"
    assert info["is_active"] is True
    assert info["reserved_vram_mb"] == 0
    assert info["sandbox"]["execution_provider"] == CPU_EP

    # Execute REAL ONNX model in REAL spawn subprocess.
    exec_res = await authed_client.post(
        f"/api/plugins/{plugin_id}/execute",
        json={"confidence_threshold": 0.5, "frame_shape": [240, 320, 3]},
    )
    assert exec_res.status_code == 200, exec_res.text
    exec_data = exec_res.json()
    assert exec_data["execution_mode"] == "signed_onnx_sandbox"
    assert exec_data["detection_count"] == 1
    det = exec_data["detections"][0]
    assert det["class_name"] == "forklift"
    assert det["bbox"] == [15, 30, 180, 260]
    assert det["confidence"] == pytest.approx(0.91, abs=0.01)

    # Verify child process isolation telemetry: distinct PID, stripped env, RLIMIT_CORE == 0.
    telemetry = exec_data["sandbox_telemetry"]
    assert telemetry["worker_pid"] != os.getpid()
    assert "SENTINEL_SANDBOX_SECRET_CANARY" not in telemetry["env_keys"]
    assert set(telemetry["env_keys"]) <= {
        "PATH",
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
    }
    assert telemetry["rlimit_core"] == [0, 0]
    assert telemetry["onnx_sha256_verified"] is True
    assert telemetry["execution_provider"] == CPU_EP

    # Deactivate blocks execution; reactivate restores (still 0 MB GPU VRAM); uninstall cleans up.
    deact = await authed_client.post(f"/api/plugins/{plugin_id}/deactivate")
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False
    assert deact.json()["reserved_vram_mb"] == 0
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

    exec_deact = await authed_client.post(f"/api/plugins/{plugin_id}/execute", json={})
    assert exec_deact.status_code == 409

    act = await authed_client.post(f"/api/plugins/{plugin_id}/activate")
    assert act.status_code == 200
    assert act.json()["is_active"] is True
    assert act.json()["reserved_vram_mb"] == 0

    uninst = await authed_client.delete(f"/api/plugins/{plugin_id}")
    assert uninst.status_code == 200
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram


# ── (b) Tampered ONNX SHA-256 & Forged Ed25519 Signature Rejected (422) ───


@pytest.mark.asyncio
async def test_tampered_onnx_and_forged_signature_rejected_with_zero_vram(
    authed_client,
    tmp_path: Path,
) -> None:
    model_path = _build_real_onnx_detector_model(tmp_path / "tamper_test.onnx")
    priv, pub_pem = _generate_signing_keypair()
    wrong_priv, _wrong_pub_pem = _generate_signing_keypair()
    base_vram = global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb

    # 1. Forged Ed25519 signature (signed by wrong private key) -> 422, 0 MB reserved
    forged_bundle = _make_signed_bundle_payload(
        model_path=model_path,
        priv_key=wrong_priv,
        pub_pem=pub_pem,  # mismatched public key!
        plugin_id="forged-sig-plugin",
    )
    res_forged = await authed_client.post(
        "/api/plugins/register",
        json={
            "plugin_id": "forged-sig-plugin",
            "name": "Forged Signature Plugin",
            "version": "1.0.0",
            "output_classes": ["forklift", "pallet"],
            "signed_onnx_bundle": forged_bundle,
            "config": {"vram_mb": 128},
        },
    )
    assert res_forged.status_code == 422
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

    # 2. Tampered model.onnx bytes after signing -> 422, 0 MB reserved
    valid_bundle = _make_signed_bundle_payload(
        model_path=model_path,
        priv_key=priv,
        pub_pem=pub_pem,
        plugin_id="tampered-onnx-plugin",
    )
    # Tamper bytes on disk so SHA-256 no longer matches signed manifest
    model_path.write_bytes(model_path.read_bytes() + b"\x00TAMPERED")
    res_tampered = await authed_client.post(
        "/api/plugins/register",
        json={
            "plugin_id": "tampered-onnx-plugin",
            "name": "Tampered ONNX Plugin",
            "version": "1.0.0",
            "output_classes": ["forklift", "pallet"],
            "signed_onnx_bundle": valid_bundle,
            "config": {"vram_mb": 128},
        },
    )
    assert res_tampered.status_code == 422
    assert "SHA-256" in res_tampered.json()["detail"]
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

    # 3. Post-registration disk tamper caught by child worker TOCTOU re-hash!
    fresh_path = _build_real_onnx_detector_model(tmp_path / "toctou_test.onnx")
    toctou_bundle = _make_signed_bundle_payload(
        model_path=fresh_path,
        priv_key=priv,
        pub_pem=pub_pem,
        plugin_id="toctou-onnx-plugin",
    )
    reg_ok = await authed_client.post(
        "/api/plugins/register",
        json={
            "plugin_id": "toctou-onnx-plugin",
            "name": "TOCTOU Plugin",
            "version": "1.0.0",
            "output_classes": ["forklift", "pallet"],
            "signed_onnx_bundle": toctou_bundle,
            "config": {"vram_mb": 64},
        },
    )
    assert reg_ok.status_code == 201
    # Modify model file on disk AFTER registration
    fresh_path.write_bytes(fresh_path.read_bytes() + b"\x01EVIL")
    exec_tampered = await authed_client.post(
        "/api/plugins/toctou-onnx-plugin/execute", json={}
    )
    assert exec_tampered.status_code == 422
    assert "SHA-256" in exec_tampered.json()["detail"]
    await authed_client.delete("/api/plugins/toctou-onnx-plugin")
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram


# ── (c) Metadata-Only Registration -> 0 MB VRAM & 501 on /execute ─────────


@pytest.mark.asyncio
async def test_metadata_only_registration_reserves_zero_vram_and_returns_501(
    authed_client,
) -> None:
    base_vram = global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb

    reg = await authed_client.post(
        "/api/plugins/register",
        json={
            "plugin_id": "metadata-only-smoke-v1",
            "name": "Metadata Only Smoke Detector",
            "version": "1.0.0",
            "output_classes": ["smoke"],
        },
    )
    assert reg.status_code == 201
    body = reg.json()
    assert body["execution_mode"] == "metadata_only"
    assert body["is_active"] is False
    assert body["reserved_vram_mb"] == 0
    assert body["status"] == "registered_metadata_only"
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

    exec_res = await authed_client.post(
        "/api/plugins/metadata-only-smoke-v1/execute",
        json={"confidence_threshold": 0.4},
    )
    assert exec_res.status_code == 501
    assert exec_res.json()["detail"] == "plugin_not_executable_metadata_only"

    await authed_client.delete("/api/plugins/metadata-only-smoke-v1")
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram


# ── (d) Timeout Kill Enforcement on Hanging Subprocess Worker ─────────────


def test_sandbox_timeout_kills_hanging_worker_and_raises_plugin_timeout_error(
    tmp_path: Path,
) -> None:
    model_path = _build_real_onnx_detector_model(tmp_path / "timeout_test.onnx")
    priv, pub_pem = _generate_signing_keypair()
    sha = compute_file_sha256(model_path)
    sig_b64 = sign_onnx_plugin_manifest(
        private_key=priv,
        plugin_id="hanging-onnx-plugin",
        version="1.0.0",
        plugin_type="vision_detector",
        onnx_sha256=sha,
        capabilities=("vision_detect", "read_frame_readonly"),
        output_classes=["object"],
        max_memory_mb=DEFAULT_SANDBOX_MAX_MEMORY_MB,
        timeout_ms=200,
    )
    bundle = SignedONNXBundle(
        onnx_model_path=str(model_path),
        onnx_sha256=sha,
        manifest_signature_b64=sig_b64,
        signing_public_key_pem=pub_pem,
        capabilities=("vision_detect", "read_frame_readonly"),
        max_memory_mb=DEFAULT_SANDBOX_MAX_MEMORY_MB,
        timeout_ms=200,
    )
    manifest = PluginManifest(
        plugin_id="hanging-onnx-plugin",
        name="Hanging ONNX Plugin",
        version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR,
        output_classes=["object"],
    )
    runner = SandboxedONNXPluginRunner(
        manifest,
        bundle=bundle,
        verified_model_path=model_path.resolve(),
        _worker_target=_hanging_sandbox_worker,
    )

    ledger = VRAMLedger()
    registry = PluginRegistry(vram_ledger=ledger)
    registry.register_manifest(manifest, plugin_instance=runner)

    frame = np.zeros((64, 64, 3), dtype=np.uint8)
    t0 = time.monotonic()
    with pytest.raises(PluginTimeoutError, match="exceeded timeout"):
        registry.execute_detector("hanging-onnx-plugin", frame)
    elapsed = time.monotonic() - t0

    # Child slept for 30s but parent killed it cleanly within bounded timeout (< 3s).
    assert elapsed < 3.0
    health = registry.get_plugin_health("hanging-onnx-plugin")
    assert health["errors"] == 1


# ── (e) Forbidden Capabilities Rejected (422) & Cross-Tenant Isolation (404) ──


@pytest.mark.asyncio
async def test_forbidden_capabilities_and_cross_tenant_isolation(
    tmp_path: Path,
) -> None:
    engine = await _setup_db()
    await _seed_base(engine)
    # Seed a second isolated tenant + owner
    async for session in get_session(engine):
        tenant_b = Tenant(name="Tenant B", slug="tenant-b")
        session.add(tenant_b)
        await session.flush()
        user_b = User(
            tenant_id=tenant_b.id,
            email="owner_b@test.com",
            password_hash=hash_password("password123"),
            role="owner",
        )
        session.add(user_b)
        await session.commit()

    client_a = await _make_client(engine, email="test@test.com")
    client_b = await _make_client(engine, email="owner_b@test.com")
    base_vram = global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb

    try:
        # Forbidden capabilities ("faces", "network", "filesystem_write", "shell") -> 422
        for bad_cap in ("faces", "network", "filesystem_write", "shell"):
            bad_res = await client_a.post(
                "/api/plugins/register",
                json={
                    "plugin_id": f"cap-reject-{bad_cap}",
                    "name": f"Bad {bad_cap}",
                    "version": "1.0.0",
                    "capabilities": ["vision_detect", bad_cap],
                },
            )
            assert bad_res.status_code == 422, f"Expected 422 for capability {bad_cap}"
        assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

        # Tenant A registers a signed ONNX plugin
        model_path = _build_real_onnx_detector_model(tmp_path / "tenant_a.onnx")
        priv, pub_pem = _generate_signing_keypair()
        plugin_id = "tenant-a-private-onnx"
        bundle = _make_signed_bundle_payload(
            model_path=model_path,
            priv_key=priv,
            pub_pem=pub_pem,
            plugin_id=plugin_id,
            output_classes=["intruder"],
        )
        reg_a = await client_a.post(
            "/api/plugins/register",
            json={
                "plugin_id": plugin_id,
                "name": "Tenant A Private ONNX",
                "version": "1.0.0",
                "output_classes": ["intruder"],
                "signed_onnx_bundle": bundle,
                "config": {"vram_mb": 64},
            },
        )
        assert reg_a.status_code == 201

        # Tenant B cannot read, execute, activate, deactivate, or delete Tenant A's plugin -> 404
        assert (await client_b.get(f"/api/plugins/{plugin_id}")).status_code == 404
        assert (await client_b.post(f"/api/plugins/{plugin_id}/execute", json={})).status_code == 404
        assert (await client_b.post(f"/api/plugins/{plugin_id}/activate")).status_code == 404
        assert (await client_b.post(f"/api/plugins/{plugin_id}/deactivate")).status_code == 404
        assert (await client_b.delete(f"/api/plugins/{plugin_id}")).status_code == 404

        list_b = await client_b.get("/api/plugins")
        assert list_b.status_code == 200
        assert not any(p["plugin_id"] == plugin_id for p in list_b.json()["plugins"])

        # Tenant A cleans up
        assert (await client_a.delete(f"/api/plugins/{plugin_id}")).status_code == 200
        assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram
    finally:
        await client_a.aclose()
        await client_b.aclose()
        await engine.dispose()


def test_registry_rejects_python_entrypoint_on_signed_onnx_bundle(tmp_path: Path) -> None:
    model_path = _build_real_onnx_detector_model(tmp_path / "no_py.onnx")
    priv, pub_pem = _generate_signing_keypair()
    bundle = _make_signed_bundle_payload(
        model_path=model_path,
        priv_key=priv,
        pub_pem=pub_pem,
        plugin_id="no-py-onnx",
    )
    ledger = VRAMLedger()
    registry = PluginRegistry(vram_ledger=ledger)
    manifest = PluginManifest(
        plugin_id="no-py-onnx",
        name="Mixed ONNX and Python",
        version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR,
        entrypoint="sentinel.plugins.base:ExamplePPEDetector",
        output_classes=["forklift", "pallet"],
        runtime_config={"signed_onnx_bundle": bundle},
    )
    with pytest.raises((PluginSignatureError, PluginCapabilityError, ValueError)):
        registry.register_manifest(manifest)

    # Ensure metadata-only registry error matches protocol
    meta_manifest = PluginManifest(
        plugin_id="pure-meta",
        name="Pure Metadata",
        version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR,
    )
    registry.register_manifest(meta_manifest)
    with pytest.raises(PluginNotExecutableError):
        registry.execute_detector("pure-meta", np.zeros((32, 32, 3), dtype=np.uint8))


def test_plugin_signing_trust_anchor_enforcement_and_cpu_sandbox_vram(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Enforce SENTINEL_PLUGIN_SIGNING_KEY_FILE trust anchor, production fail-closed, and 0 MB CPU VRAM."""
    monkeypatch.delenv("SENTINEL_PLUGIN_SIGNING_KEY_FILE", raising=False)
    monkeypatch.delenv("SENTINEL_PLUGIN_SIGNING_KEY_PEM", raising=False)
    monkeypatch.delenv("SENTINEL_ENVIRONMENT", raising=False)

    model_path = _build_real_onnx_detector_model(tmp_path / "anchored_detector.onnx")
    trusted_priv, trusted_pub_pem = _generate_signing_keypair()
    attacker_priv, attacker_pub_pem = _generate_signing_keypair()

    plugin_id = "trust-anchored-onnx-v1"
    trusted_bundle = _make_signed_bundle_payload(
        model_path=model_path,
        priv_key=trusted_priv,
        pub_pem=trusted_pub_pem,
        plugin_id=plugin_id,
    )
    self_signed_attacker_bundle = _make_signed_bundle_payload(
        model_path=model_path,
        priv_key=attacker_priv,
        pub_pem=attacker_pub_pem,
        plugin_id=plugin_id,
    )

    # 1. Production without a configured trust anchor rejects self-signed caller keys.
    monkeypatch.setenv("SENTINEL_ENV", "production")
    with pytest.raises(PluginSignatureError, match="trust anchor"):
        resolve_trusted_plugin_public_key_pem()

    ledger = VRAMLedger()
    registry = PluginRegistry(vram_ledger=ledger)
    base_vram = ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb

    # Allow tmp_path as plugin root in production mode for this test.
    monkeypatch.setenv("SENTINEL_PLUGINS_DIR", str(tmp_path))

    attacker_manifest = PluginManifest(
        plugin_id=plugin_id,
        name="Self-Signed Attacker Plugin",
        version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR,
        output_classes=["forklift", "pallet"],
        runtime_config={"signed_onnx_bundle": self_signed_attacker_bundle, "vram_mb": 128},
    )
    with pytest.raises(PluginSignatureError, match="trust anchor"):
        registry.register_manifest(attacker_manifest)
    assert ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

    # 2. Configuring SENTINEL_PLUGIN_SIGNING_KEY_FILE enforces trust anchor in both dev/test and prod.
    key_file = tmp_path / "plugin_trust_anchor.pub.pem"
    key_file.write_text(trusted_pub_pem, encoding="utf-8")
    monkeypatch.setenv("SENTINEL_PLUGIN_SIGNING_KEY_FILE", str(key_file))
    assert resolve_trusted_plugin_public_key_pem() is not None

    for env_name in ("test", "production"):
        monkeypatch.setenv("SENTINEL_ENV", env_name)
        # Attacker self-signed bundle (valid against attacker's own pubkey, NOT operator anchor) is REJECTED!
        with pytest.raises(PluginSignatureError, match="Untrusted plugin signing public key"):
            registry.register_manifest(attacker_manifest)
        assert ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

    # 3. Bundle signed by operator trust anchor succeeds, exposes CPUExecutionProvider, and reserves 0 MB VRAM.
    trusted_manifest = PluginManifest(
        plugin_id=plugin_id,
        name="Trusted Operator ONNX Plugin",
        version="1.0.0",
        plugin_type=PluginType.VISION_DETECTOR,
        output_classes=["forklift", "pallet"],
        runtime_config={"signed_onnx_bundle": trusted_bundle, "vram_mb": 128},
    )
    runner = registry.register_manifest(trusted_manifest)
    assert isinstance(runner, SandboxedONNXPluginRunner)
    assert runner.execution_provider == CPU_EP

    state = registry.get_plugin_state(plugin_id)
    assert state is not None
    assert state.execution_mode == "signed_onnx_sandbox"
    assert state.execution_provider == CPU_EP
    assert state.reserved_vram_mb == 0
    assert state.vram_mb == 0
    assert ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

    # 4. Direct verify_signed_onnx_bundle also rejects forged signature claiming trusted pubkey.
    forged_claim = SignedONNXBundle(
        onnx_model_path=str(model_path),
        onnx_sha256=trusted_bundle["onnx_sha256"],
        manifest_signature_b64=self_signed_attacker_bundle["manifest_signature_b64"],
        signing_public_key_pem=trusted_pub_pem,
        capabilities=("vision_detect", "read_frame_readonly"),
        max_memory_mb=DEFAULT_SANDBOX_MAX_MEMORY_MB,
        timeout_ms=8000,
    )
    with pytest.raises(PluginSignatureError, match="Invalid plugin manifest Ed25519 signature"):
        verify_signed_onnx_bundle(
            bundle=forged_claim,
            plugin_id=plugin_id,
            version="1.0.0",
            plugin_type="vision_detector",
            output_classes=["forklift", "pallet"],
        )
