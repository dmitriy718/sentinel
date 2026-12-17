"""Sentinel 4.0 Task 20 tests (F4.18): Selective CUDA PrivacyRedactor & DisclosurePack ZIP."""

from __future__ import annotations

import zipfile

import numpy as np
import pytest
import torch

from sentinel.inference.privacy_redactor import (
    PrivacyRedactor,
    build_disclosure_pack_zip,
)


def _high_freq_frame(h: int = 128, w: int = 128) -> np.ndarray:
    yy, xx = np.mgrid[0:h, 0:w]
    pat = (((xx + yy) % 2) * 255).astype(np.uint8)
    return np.stack([pat, pat, pat], axis=-1)


def test_privacy_redactor_blurs_bystanders_keeps_exempt_sharp(tmp_path):
    redactor = PrivacyRedactor(pixel_block=16)
    img = _high_freq_frame(128, 128)

    # Box A [8,8..56,56] is bystander (must be blurred/pixelated); Box B [72,72..120,120] is exempt
    out = redactor.redact_frame(
        img,
        redact_boxes=[(8, 8, 56, 56)],
        exempt_boxes=[(72, 72, 120, 120)],
    )
    # Bystander box variance drops sharply; exempt box preserves crisp checkerboard!
    bystander_std = float(np.std(out[12:52, 12:52].astype(np.float32)))
    exempt_std = float(np.std(out[76:116, 76:116].astype(np.float32)))
    assert bystander_std < 35.0
    assert exempt_std > 110.0

    # GPU CHW tensor redaction path works cleanly too
    t_chw = torch.from_numpy(img).permute(2, 0, 1)
    if torch.cuda.is_available():
        t_chw = t_chw.cuda()
    out_t = redactor.redact_tensor_chw(t_chw, redact_boxes=[(8, 8, 56, 56)], exempt_boxes=[(72, 72, 120, 120)])
    assert tuple(out_t.shape) == (3, 128, 128)
    assert float(out_t[:, 12:52, 12:52].float().std().item()) < 35.0

    # Build signed DisclosurePack ZIP
    zip_path = tmp_path / "pack_1.zip"
    meta = build_disclosure_pack_zip(
        zip_path,
        incident_id=7,
        legal_basis="court_subpoena",
        recipient_identifier="case-42-prosecutor",
        raw_frames_bgr=[img],
        redact_boxes_per_frame=[[(8, 8, 56, 56)]],
        exempt_boxes_per_frame=[[(72, 72, 120, 120)]],
        redactor=redactor,
    )
    assert zip_path.exists() and len(meta["redacted_sha256"]) == 64
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        assert "manifest.json" in names
        assert "frame_0001_redacted.png" in names


@pytest.mark.asyncio
async def test_disclosure_pack_api_owner_only_and_tenant_scoped(authed_client, viewer_client, monkeypatch, tmp_path):
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(tmp_path / "exports"))
    viewer, _ = viewer_client
    inc = await authed_client.post(
        "/api/incidents",
        json={"title": "FOIA disclosure case", "description": "Dock incident", "alert_ids": []},
    )
    inc_id = inc.json()["id"]

    denied = await viewer.post(
        "/api/privacy/disclosure-packs",
        json={
            "incident_id": inc_id,
            "legal_basis": "gdpr_sar",
            "recipient_identifier": "subject@example.com",
        },
    )
    assert denied.status_code == 403

    res = await authed_client.post(
        "/api/privacy/disclosure-packs",
        json={
            "incident_id": inc_id,
            "legal_basis": "gdpr_sar",
            "recipient_identifier": "subject@example.com",
        },
    )
    assert res.status_code == 201
    body = res.json()
    assert body["incident_id"] == inc_id
    assert len(body["recipient_sha256"]) == 64
    # Must NEVER echo raw email back cleanly
    assert "subject@example.com" not in str(body)
