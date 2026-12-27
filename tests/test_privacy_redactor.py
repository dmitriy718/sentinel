"""Sentinel 4.0/4.5 Task 20 & Rank 27 tests (F4.18): Selective PrivacyRedactor & DisclosurePack ZIP."""

from __future__ import annotations

import zipfile

import cv2
import numpy as np
import pytest
from sqlalchemy import select
import torch

from sentinel.inference.privacy_redactor import (
    PrivacyRedactor,
    build_disclosure_pack_zip,
    verify_disclosure_pack_zip,
)
from sentinel.models.alert import Alert
from sentinel.models.base import get_session
from sentinel.models.disclosure import DisclosurePack
from tests.conftest import _make_client, _seed_viewer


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
    # Bystander box variance drops to zero; exempt box preserves crisp checkerboard!
    bystander_std = float(np.std(out[12:52, 12:52].astype(np.float32)))
    exempt_std = float(np.std(out[76:116, 76:116].astype(np.float32)))
    assert bystander_std < 1.0
    assert exempt_std > 110.0

    # GPU/CPU CHW tensor redaction path works cleanly too
    t_chw = torch.from_numpy(img).permute(2, 0, 1)
    if torch.cuda.is_available():
        t_chw = t_chw.cuda()
    out_t = redactor.redact_tensor_chw(
        t_chw,
        redact_boxes=[(8, 8, 56, 56)],
        exempt_boxes=[(72, 72, 120, 120)],
    )
    assert tuple(out_t.shape) == (3, 128, 128)
    assert float(out_t[:, 12:52, 12:52].float().std().item()) < 1.0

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
        assert "manifest_signature.json" in names
        assert "public_key.pem" in names
        assert "frame_0001_redacted.png" in names

    untrusted = verify_disclosure_pack_zip(zip_path)
    assert untrusted.valid is False
    assert untrusted.signature_valid is False

    report = verify_disclosure_pack_zip(zip_path, allow_self_signed_bundle=True)
    assert report.valid is True
    assert report.signature_valid is True
    assert report.frames_valid is True
    assert report.total_frames == 1
    assert report.total_redacted_regions == 1


@pytest.mark.asyncio
async def test_disclosure_pack_api_owner_only_and_tenant_scoped(db_engine, monkeypatch, tmp_path):
    engine, tenant, camera = db_engine
    await _seed_viewer(engine, tenant.id)

    clips_dir = tmp_path / "clips"
    exports_dir = tmp_path / "exports"
    tenant_clips = clips_dir / str(tenant.id)
    tenant_clips.mkdir(parents=True, exist_ok=True)
    snap_path = tenant_clips / "incident_snapshot.png"
    frame = _high_freq_frame(96, 128)
    assert cv2.imwrite(str(snap_path), frame)

    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(exports_dir))

    async for session in get_session(engine):
        alert = Alert(
            tenant_id=tenant.id,
            camera_id=camera.id,
            alert_type="person",
            severity="high",
            confidence=0.92,
            metadata_={
                "snapshot_path": str(snap_path),
                "face_boxes": [[16, 16, 64, 64]],
            },
        )
        session.add(alert)
        await session.commit()
        alert_id = alert.id

    owner = await _make_client(engine, email="test@test.com")
    viewer = await _make_client(engine, email="viewer@test.com")
    try:
        inc = await owner.post(
            "/api/incidents",
            json={
                "title": "FOIA disclosure case",
                "description": "Dock incident",
                "alert_ids": [alert_id],
            },
        )
        assert inc.status_code in (200, 201)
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

        res = await owner.post(
            "/api/privacy/disclosure-packs",
            json={
                "incident_id": inc_id,
                "legal_basis": "gdpr_sar",
                "recipient_identifier": "subject@example.com",
            },
        )
        assert res.status_code == 201, res.text
        body = res.json()
        assert body["incident_id"] == inc_id
        assert body["status"] == "completed"
        assert body["total_frames"] == 1
        assert body["total_redacted_regions"] == 1
        assert len(body["recipient_sha256"]) == 64
        # Must NEVER echo raw email back cleanly
        assert "subject@example.com" not in str(body)

        verify_res = await owner.get(f"/api/privacy/disclosure-packs/{body['id']}/verify")
        assert verify_res.status_code == 200
        assert verify_res.json()["valid"] is True

        dl_res = await owner.get(f"/api/privacy/disclosure-packs/{body['id']}/download")
        assert dl_res.status_code == 200
        assert dl_res.headers["content-type"] == "application/zip"
    finally:
        await viewer.aclose()
        await owner.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_disclosure_pack_api_fails_closed_for_frameless_incident(
    db_engine, monkeypatch, tmp_path
):
    engine, tenant, _camera = db_engine
    clips_dir = tmp_path / "clips"
    exports_dir = tmp_path / "exports"
    clips_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(exports_dir))

    owner = await _make_client(engine, email="test@test.com")
    try:
        inc = await owner.post(
            "/api/incidents",
            json={
                "title": "Frameless incident",
                "description": "No linked alerts or snapshots",
                "alert_ids": [],
            },
        )
        assert inc.status_code in (200, 201)
        inc_id = inc.json()["id"]

        res = await owner.post(
            "/api/privacy/disclosure-packs",
            json={
                "incident_id": inc_id,
                "legal_basis": "gdpr_sar",
                "recipient_identifier": "requester@example.com",
            },
        )
        assert res.status_code == 422

        async for session in get_session(engine):
            packs = (
                await session.execute(
                    select(DisclosurePack).where(
                        DisclosurePack.tenant_id == tenant.id,
                        DisclosurePack.incident_id == inc_id,
                    )
                )
            ).scalars().all()
            assert len(packs) == 1
            assert packs[0].status == "failed"
            assert packs[0].failure_reason
            assert packs[0].redacted_archive_path is None
            assert packs[0].redacted_sha256 is None

        # Zero ZIP or temporary files left behind on disk.
        assert list(exports_dir.rglob("*.zip")) == []
        assert list(exports_dir.rglob("*.tmp")) == []
    finally:
        await owner.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()
