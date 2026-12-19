"""API integration tests for Plugin Architecture endpoints."""

from __future__ import annotations

import pytest

from sentinel.gpu_runtime.vram_ledger import SLOT_PLUGIN_SANDBOX
from sentinel.plugins.registry import global_plugin_registry


@pytest.mark.asyncio
async def test_plugin_api_lifecycle(authed_client) -> None:
    base_vram = global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb

    # 1. Register custom vision detector plugin without a signed ONNX bundle -> metadata_only
    reg_res = await authed_client.post(
        "/api/plugins/register",
        json={
            "plugin_id": "test-wildlife-v1",
            "name": "Perimeter Wildlife Detector",
            "version": "1.0.0",
            "plugin_type": "vision_detector",
            "description": "Custom edge model detecting deer and coyotes.",
            "author": "BioEdge Labs",
            "output_classes": ["deer", "coyote", "bear"],
            "config": {"min_conf": 0.45},
        },
    )
    assert reg_res.status_code == 201
    reg_body = reg_res.json()
    assert reg_body["plugin_id"] == "test-wildlife-v1"
    assert reg_body["execution_mode"] == "metadata_only"
    assert reg_body["is_active"] is False
    assert reg_body["reserved_vram_mb"] == 0
    assert reg_body["status"] == "registered_metadata_only"
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram

    # 2. List & Get installed plugins truthfully expose metadata_only status and 0 MB VRAM
    list_res = await authed_client.get("/api/plugins")
    assert list_res.status_code == 200
    plugins = list_res.json()["plugins"]
    wildlife = next(p for p in plugins if p["plugin_id"] == "test-wildlife-v1")
    assert wildlife["execution_mode"] == "metadata_only"
    assert wildlife["is_active"] is False
    assert wildlife["reserved_vram_mb"] == 0

    get_res = await authed_client.get("/api/plugins/test-wildlife-v1")
    assert get_res.status_code == 200
    detail = get_res.json()
    assert detail["execution_mode"] == "metadata_only"
    assert detail["is_active"] is False
    assert detail["reserved_vram_mb"] == 0

    # 3. Execute metadata-only plugin -> 501 Not Implemented (NO synthetic bounding boxes!)
    exec_res = await authed_client.post(
        "/api/plugins/test-wildlife-v1/execute",
        json={"confidence_threshold": 0.4},
    )
    assert exec_res.status_code == 501
    assert exec_res.json()["detail"] == "plugin_not_executable_metadata_only"

    # 4. Activating a metadata-only plugin also refuses honestly with 501; deactivate stays inactive
    act_res = await authed_client.post("/api/plugins/test-wildlife-v1/activate")
    assert act_res.status_code == 501
    assert act_res.json()["detail"] == "plugin_not_executable_metadata_only"

    deact_res = await authed_client.post("/api/plugins/test-wildlife-v1/deactivate")
    assert deact_res.status_code == 200
    assert deact_res.json()["is_active"] is False
    assert deact_res.json()["reserved_vram_mb"] == 0

    # 5. Uninstall plugin
    del_res = await authed_client.delete("/api/plugins/test-wildlife-v1")
    assert del_res.status_code == 200
    assert del_res.json()["status"] == "uninstalled"
    assert global_plugin_registry.vram_ledger.slot(SLOT_PLUGIN_SANDBOX).allocated_mb == base_vram
