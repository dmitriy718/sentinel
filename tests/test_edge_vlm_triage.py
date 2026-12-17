"""Sentinel 4.0 Task 9 tests (F4.07): Edge VLM forensic triage, 8GB VRAM exclusivity, privacy & API."""

from __future__ import annotations

import ast
from pathlib import Path

import numpy as np
import pytest

from sentinel.gpu_runtime.vram_ledger import (
    SLOT_YOLO_PYTORCH,
    VRAMLedger,
)
from sentinel.services.edge_vlm import (
    EdgeVLMTriageService,
    redact_banned_words,
    validate_local_vlm_endpoint,
)


def test_edge_vlm_enforces_8gb_exclusivity_and_privacy_isolation():
    src = (Path(__file__).resolve().parent.parent / "sentinel" / "services" / "edge_vlm.py").read_text()
    tree = ast.parse(src)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("sentinel.faces")
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("sentinel.faces")

    # Never allows external cloud VLM endpoints
    with pytest.raises(ValueError, match="local"):
        validate_local_vlm_endpoint("https://api.openai.com/v1/chat/completions")
    validate_local_vlm_endpoint("http://127.0.0.1:8090/v1/chat/completions")

    # 8 GB ledger with live YOLO active refuses co-resident VLM calmly unless suspend_mode=True
    ledger_8g = VRAMLedger(total_memory_mb=8192, device_index=0)
    ledger_8g.reserve(SLOT_YOLO_PYTORCH, "yolo", 512)
    svc = EdgeVLMTriageService(
        vram_ledger=ledger_8g,
        vram_budget_mb=2048,
        inference_fn=lambda img, prompt: {"summary": "Two people near doorway.", "severity_hint": "medium"},
    )
    skipped = svc.triage_incident(incident_id=10, frames=[np.zeros((32, 32, 3), dtype=np.uint8)])
    assert skipped["status"] == "skipped_vram_exclusive"
    assert ledger_8g.allocated_mb == 512  # undisturbed

    # Suspended mode after freeing YOLO runs cleanly and releases VLM VRAM
    ledger_8g.release(SLOT_YOLO_PYTORCH, "yolo")
    ok_susp = svc.triage_incident(
        incident_id=10,
        frames=[np.zeros((32, 32, 3), dtype=np.uint8)],
        suspend_mode=True,
    )
    assert ok_susp["status"] == "completed"
    assert ledger_8g.allocated_mb == 0

    # >= 14 GB / 16 GB SKU allows co-resident triage while YOLO active
    ledger_16g = VRAMLedger(total_memory_mb=16384, device_index=0)
    ledger_16g.reserve(SLOT_YOLO_PYTORCH, "yolo", 512)
    svc_16g = EdgeVLMTriageService(
        vram_ledger=ledger_16g,
        vram_budget_mb=2048,
        inference_fn=lambda img, prompt: {
            "summary": "Possible violent person approaching crate near exit.",
            "severity_hint": "high",
        },
    )
    out = svc_16g.triage_incident(
        incident_id=11,
        frames=[np.full((64, 64, 3), 180, dtype=np.uint8)],
        face_boxes=[(10, 10, 20, 20)],
    )
    assert out["status"] == "completed"
    # Banned words must be sanitized cleanly
    assert "violent" not in out["summary"].lower()
    assert ledger_16g.allocated_mb == 512


def test_banned_word_redaction():
    cleaned = redact_banned_words("Suspect shows violent intent toward staff")
    assert "violent" not in cleaned.lower()


@pytest.mark.asyncio
async def test_incident_vlm_triage_endpoint_roundtrip(authed_client, viewer_client):
    viewer, _other = viewer_client
    inc = await authed_client.post(
        "/api/incidents",
        json={"title": "Gate perimeter review", "description": "Check loading bay event", "alert_ids": []},
    )
    assert inc.status_code == 201
    inc_id = inc.json()["id"]

    # Viewer cannot trigger triage
    denied = await viewer.post(f"/api/incidents/{inc_id}/vlm-triage")
    assert denied.status_code == 403

    res = await authed_client.post(f"/api/incidents/{inc_id}/vlm-triage")
    assert res.status_code == 200
    body = res.json()
    assert body["incident_id"] == inc_id
    assert body["triage"]["status"] in {"completed", "skipped_vram_exclusive", "unavailable"}
