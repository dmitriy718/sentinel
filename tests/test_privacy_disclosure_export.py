"""Rank 27 tests: pixel-level redaction leak proofs, verifiable manifests, tamper detection & failure-safe disclosure exports."""

from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import zipfile

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519
import cv2
import numpy as np
import pytest
from sqlalchemy import select
import torch

from sentinel.inference import privacy_redactor as pr_mod
from sentinel.inference.privacy_redactor import (
    DISCLOSURE_SCHEMA_VERSION,
    REDACTION_METHOD_PIXEL_BLOCK,
    PrivacyRedactor,
    build_disclosure_pack_zip,
    verify_disclosure_pack_zip,
)
from sentinel.models.alert import Alert
from sentinel.models.base import get_session
from sentinel.models.camera import Camera
from sentinel.models.disclosure import DisclosurePack
from sentinel.models.tenant import Tenant
from sentinel.models.user import User
from sentinel.security.hardware_rot import HardwareRootOfTrust
from sentinel.utils.security import hash_password
from tests.conftest import _make_client, _seed_viewer


def _checkerboard_bgr(h: int = 128, w: int = 128) -> np.ndarray:
    """High-frequency 0/255 alternating checkerboard across all 3 BGR channels."""
    yy, xx = np.mgrid[0:h, 0:w]
    pat = (((xx + yy) % 2) * 255).astype(np.uint8)
    # Channel-offset check: B=pat, G=255-pat, R=pat so each channel has alternating 0/255.
    return np.stack([pat, (255 - pat).astype(np.uint8), pat], axis=-1)


def _rewrite_zip_entry(zip_path: Path, target_name: str, new_bytes: bytes) -> None:
    """Replace a single entry in a ZIP archive on disk for tamper testing."""
    entries: list[tuple[str, bytes]] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for name in zf.namelist():
            entries.append((name, new_bytes if name == target_name else zf.read(name)))
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)


def test_pixel_level_leak_proof_cpu_and_tensor():
    """Every pixel_block cell inside redact_box collapses to uniform flat color (zero intra-cell variance)."""
    block = 16
    redactor = PrivacyRedactor(pixel_block=block)
    frame = _checkerboard_bgr(128, 128)
    x1, y1, x2, y2 = 16, 16, 80, 80

    out_np = redactor.redact_frame(frame, redact_boxes=[(x1, y1, x2, y2)])
    t_chw = torch.from_numpy(frame).permute(2, 0, 1)
    out_t = redactor.redact_tensor_chw(t_chw, redact_boxes=[(x1, y1, x2, y2)])
    out_t_np = out_t.permute(1, 2, 0).cpu().numpy()

    for candidate in (out_np, out_t_np):
        # Every 16x16 cell inside redact_box must have zero intra-cell range per channel
        # and uniform luminance matching the 0/255 checkerboard average (~127.5 -> 128).
        for cy in range(y1, y2, block):
            for cx in range(x1, x2, block):
                cell = candidate[cy : cy + block, cx : cx + block]
                for ch in range(3):
                    ch_min = int(cell[:, :, ch].min())
                    ch_max = int(cell[:, :, ch].max())
                    assert ch_max - ch_min == 0, (
                        f"High-frequency pixel detail leaked in cell ({cx},{cy}) ch={ch}: "
                        f"min={ch_min}, max={ch_max}"
                    )
                    assert abs(float(cell[:, :, ch].mean()) - 127.5) <= 1.0

        # Pixels outside redact_box must remain bit-for-bit identical.
        assert np.array_equal(candidate[0:16, 0:128], frame[0:16, 0:128])
        assert np.array_equal(candidate[80:128, 0:128], frame[80:128, 0:128])

    # CPU NumPy and PyTorch tensor paths must agree identically.
    assert np.array_equal(out_np, out_t_np)


def test_bystander_overlap_50pct_and_midblock_zero_pixel_leak():
    """Bystander overlapping exempt box by >=50% must NEVER leak non-exempt bystander pixels."""
    block = 16
    redactor = PrivacyRedactor(pixel_block=block)
    frame = _checkerboard_bgr(128, 128)

    # Case 1: Exact 50% overlap (previously >=40% skipped the ENTIRE bystander box!).
    bystander_box = (16, 16, 80, 80)  # 64x64
    exempt_box = (48, 16, 80, 80)     # right half 32x64 (50% overlap)

    out_np, stats = redactor.redact_frame_with_stats(
        frame,
        redact_boxes=[bystander_box],
        exempt_boxes=[exempt_box],
    )
    out_t_np = (
        redactor.redact_tensor_chw(
            torch.from_numpy(frame).permute(2, 0, 1),
            redact_boxes=[bystander_box],
            exempt_boxes=[exempt_box],
        )
        .permute(1, 2, 0)
        .cpu()
        .numpy()
    )

    assert stats.redacted_region_count == 1
    assert stats.exempt_region_count == 1
    assert stats.redacted_pixel_count == 64 * 32

    for candidate in (out_np, out_t_np):
        # Non-exempt left half [16:80, 16:48] MUST be 100% block-redacted!
        for cy in range(16, 80, block):
            for cx in range(16, 48, block):
                cell = candidate[cy : cy + block, cx : cx + block]
                assert int(cell.max() - cell.min()) == 0
                assert abs(float(cell.mean()) - 127.5) <= 1.0

        # Exempt right half [16:80, 48:80] MUST remain bit-for-bit untouched!
        assert np.array_equal(candidate[16:80, 48:80], frame[16:80, 48:80])

    # Case 2: Mid-cell 62.5% overlap cutting through cell [32:48] at x=40.
    # Fill exempt region with bright solid red (0, 0, 255) to also prove exempt pixels
    # never bleed into the bystander sliver [32:40].
    frame2 = _checkerboard_bgr(128, 128)
    frame2[16:80, 40:80] = np.array([0, 0, 255], dtype=np.uint8)
    out2_np = redactor.redact_frame(
        frame2,
        redact_boxes=[(16, 16, 80, 80)],
        exempt_boxes=[(40, 16, 80, 80)],
    )
    out2_t_np = (
        redactor.redact_tensor_chw(
            torch.from_numpy(frame2).permute(2, 0, 1),
            redact_boxes=[(16, 16, 80, 80)],
            exempt_boxes=[(40, 16, 80, 80)],
        )
        .permute(1, 2, 0)
        .cpu()
        .numpy()
    )
    for candidate in (out2_np, out2_t_np):
        # Bystander sliver [16:80, 32:40] must collapse to uniform checkerboard average ~128
        # with zero red bleed from the adjacent exempt box!
        sliver = candidate[16:80, 32:40]
        assert int(sliver.max() - sliver.min()) == 0
        assert abs(float(sliver[:, :, 2].mean()) - 127.5) <= 1.0
        # Exempt region stays bit-for-bit untouched.
        assert np.array_equal(candidate[16:80, 40:80], frame2[16:80, 40:80])


def test_verifiable_manifest_signature_and_tamper_detection(tmp_path):
    """Independent verification accepts clean packs and rejects PNG, manifest, key & path tampering."""
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault")
    redactor = PrivacyRedactor(pixel_block=16)
    f1 = _checkerboard_bgr(96, 128)
    f2 = _checkerboard_bgr(96, 128)

    zip_path = tmp_path / "pack_42.zip"
    meta = build_disclosure_pack_zip(
        zip_path,
        incident_id=99,
        legal_basis="court_subpoena",
        recipient_identifier="da-office@county.gov",
        raw_frames_bgr=[f1, f2],
        redact_boxes_per_frame=[[(16, 16, 64, 64)], [(0, 0, 32, 32), (64, 32, 112, 80)]],
        exempt_boxes_per_frame=[[(48, 16, 64, 64)], []],
        redactor=redactor,
        rot=rot,
        pack_id=42,
        tenant_id=7,
    )
    assert meta["total_frames"] == 2
    assert meta["total_redacted_regions"] == 3
    assert list(tmp_path.glob("*.tmp")) == []

    # Inspect manifest.json schema 2.0 fields directly
    with zipfile.ZipFile(zip_path, "r") as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        assert manifest["schema_version"] == DISCLOSURE_SCHEMA_VERSION
        assert manifest["pack_id"] == 42
        assert manifest["incident_id"] == 99
        assert manifest["tenant_id"] == 7
        assert manifest["redaction_method"] == REDACTION_METHOD_PIXEL_BLOCK
        assert manifest["pixel_block"] == 16
        assert manifest["total_frames"] == 2
        assert manifest["total_redacted_regions"] == 3
        assert len(manifest["frames"]) == 2
        assert manifest["frames"][0]["filename"] == "frame_0001_redacted.png"
        assert manifest["frames"][0]["redacted_region_count"] == 1
        assert manifest["frames"][0]["exempt_region_count"] == 1
        assert manifest["frames"][0]["redacted_pixel_count"] == 48 * 32
        assert manifest["frames"][0]["width"] == 128
        assert manifest["frames"][0]["height"] == 96
        assert "da-office@county.gov" not in json.dumps(manifest)

    # Default call without pinned key or RoT fails closed (H10)
    untrusted_bundle = verify_disclosure_pack_zip(zip_path)
    assert untrusted_bundle.valid is False
    assert untrusted_bundle.signature_valid is False

    # Clean verification (explicit self-signed opt-in, pinned key, and RoT enrollment)
    clean_bundle = verify_disclosure_pack_zip(zip_path, allow_self_signed_bundle=True)
    assert clean_bundle.valid is True
    assert clean_bundle.signature_valid is True
    assert clean_bundle.frames_valid is True
    assert clean_bundle.verified_frames == 2

    clean_pinned = verify_disclosure_pack_zip(zip_path, public_key_pem=rot.public_key_pem)
    assert clean_pinned.valid is True

    clean_rot = verify_disclosure_pack_zip(zip_path, rot=rot)
    assert clean_rot.valid is True

    # 1. Flip 1 byte in exported PNG -> fails frame hash check
    png_tampered = tmp_path / "pack_png_tampered.zip"
    png_tampered.write_bytes(zip_path.read_bytes())
    with zipfile.ZipFile(png_tampered, "r") as zf:
        raw_png = bytearray(zf.read("frame_0001_redacted.png"))
    raw_png[-1] ^= 0x01
    _rewrite_zip_entry(png_tampered, "frame_0001_redacted.png", bytes(raw_png))
    rep_png = verify_disclosure_pack_zip(png_tampered, public_key_pem=rot.public_key_pem)
    assert rep_png.valid is False
    assert rep_png.frames_valid is False
    assert any("SHA-256 mismatch" in err for err in rep_png.errors)

    # 2. Tamper manifest.json -> fails Ed25519 signature check
    manifest_tampered = tmp_path / "pack_manifest_tampered.zip"
    manifest_tampered.write_bytes(zip_path.read_bytes())
    with zipfile.ZipFile(manifest_tampered, "r") as zf:
        m = json.loads(zf.read("manifest.json").decode("utf-8"))
    m["pixel_block"] = 8
    _rewrite_zip_entry(
        manifest_tampered,
        "manifest.json",
        json.dumps(m, sort_keys=True, separators=(",", ":")).encode("utf-8"),
    )
    rep_manifest = verify_disclosure_pack_zip(manifest_tampered, public_key_pem=rot.public_key_pem)
    assert rep_manifest.valid is False
    assert rep_manifest.signature_valid is False

    # 3. Rogue self-signed key swap -> rejected when pinned key OR appliance RoT is checked
    rogue_zip = tmp_path / "pack_rogue_key.zip"
    rogue_zip.write_bytes(zip_path.read_bytes())
    rogue_priv = ed25519.Ed25519PrivateKey.generate()
    rogue_pub_pem = rogue_priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    with zipfile.ZipFile(rogue_zip, "r") as zf:
        raw_m = zf.read("manifest.json")
        sig_doc = json.loads(zf.read("manifest_signature.json").decode("utf-8"))
    sig_doc["signature_b64"] = base64.b64encode(rogue_priv.sign(raw_m)).decode("ascii")
    _rewrite_zip_entry(rogue_zip, "public_key.pem", rogue_pub_pem)
    _rewrite_zip_entry(rogue_zip, "manifest_signature.json", json.dumps(sig_doc).encode("utf-8"))
    assert verify_disclosure_pack_zip(rogue_zip, public_key_pem=rot.public_key_pem).valid is False
    assert verify_disclosure_pack_zip(rogue_zip, rot=rot).valid is False

    # 4. Path traversal entry inside ZIP -> rejected immediately
    trav_zip = tmp_path / "pack_traversal.zip"
    with zipfile.ZipFile(zip_path, "r") as src_zf, zipfile.ZipFile(trav_zip, "w") as dst_zf:
        for name in src_zf.namelist():
            dst_zf.writestr(name, src_zf.read(name))
        dst_zf.writestr("../escape.txt", b"evil")
    rep_trav = verify_disclosure_pack_zip(trav_zip)
    assert rep_trav.valid is False
    assert any("traversal" in err.lower() for err in rep_trav.errors)


def test_atomic_zip_write_cleans_temp_file_on_replace_failure(tmp_path, monkeypatch):
    """If atomic os.replace fails during build_disclosure_pack_zip, zero .tmp or partial .zip remains."""
    rot = HardwareRootOfTrust(key_dir=tmp_path / "vault_atomic")
    target_zip = tmp_path / "atomic_fail.zip"

    def _fail_replace(src, dst):
        raise OSError("simulated atomic replace I/O failure")

    monkeypatch.setattr(pr_mod.os, "replace", _fail_replace)
    with pytest.raises(OSError, match="simulated atomic replace"):
        build_disclosure_pack_zip(
            target_zip,
            incident_id=5,
            legal_basis="gdpr_sar",
            recipient_identifier="user@example.com",
            raw_frames_bgr=[_checkerboard_bgr(64, 64)],
            redact_boxes_per_frame=[[(0, 0, 32, 32)]],
            rot=rot,
        )

    assert not target_zip.exists()
    assert list(tmp_path.glob("*.tmp")) == []
    assert list(tmp_path.glob(".*.tmp")) == []


@pytest.mark.asyncio
async def test_api_export_verify_download_tamper_and_tenant_isolation(
    db_engine, monkeypatch, tmp_path
):
    """End-to-end API proof: real frame export, /verify, /download, tamper refusal & tenant isolation."""
    engine, tenant_a, camera_a = db_engine
    await _seed_viewer(engine, tenant_a.id)

    # Seed Tenant B + Owner B
    async for session in get_session(engine):
        tenant_b = Tenant(name="Tenant B", slug="tenant-b")
        session.add(tenant_b)
        await session.flush()
        user_b = User(
            tenant_id=tenant_b.id,
            email="owner-b@test.com",
            password_hash=hash_password("password123"),
            role="owner",
        )
        session.add(user_b)
        cam_b = Camera(
            tenant_id=tenant_b.id,
            name="CamB",
            source_type="usb",
            source_uri="/dev/video1",
        )
        session.add(cam_b)
        await session.commit()

    clips_dir = tmp_path / "clips"
    exports_dir = tmp_path / "exports"
    tenant_clips = clips_dir / str(tenant_a.id)
    tenant_clips.mkdir(parents=True, exist_ok=True)

    # Seed real checkerboard snapshot in Tenant A's clip directory
    snap_path = tenant_clips / "alert_snap.png"
    raw_frame = _checkerboard_bgr(128, 128)
    assert cv2.imwrite(str(snap_path), raw_frame)

    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(exports_dir))

    async for session in get_session(engine):
        alert = Alert(
            tenant_id=tenant_a.id,
            camera_id=camera_a.id,
            alert_type="person",
            severity="high",
            confidence=0.95,
            metadata_={
                "snapshot_path": str(snap_path),
                "face_boxes": [[16, 16, 80, 80]],
            },
        )
        session.add(alert)
        await session.commit()
        alert_id = alert.id

    owner_a = await _make_client(engine, email="test@test.com")
    viewer_a = await _make_client(engine, email="viewer@test.com")
    owner_b = await _make_client(engine, email="owner-b@test.com")

    try:
        inc_res = await owner_a.post(
            "/api/incidents",
            json={
                "title": "Loading bay disclosure",
                "description": "Real retained snapshot",
                "alert_ids": [alert_id],
            },
        )
        assert inc_res.status_code in (200, 201)
        inc_id = inc_res.json()["id"]

        # Create pack with 50% overlapping exempt box
        create_res = await owner_a.post(
            "/api/privacy/disclosure-packs",
            json={
                "incident_id": inc_id,
                "legal_basis": "gdpr_sar",
                "recipient_identifier": "bystander-request@example.org",
                "exempt_boxes_per_frame": [[[48, 16, 80, 80]]],
            },
        )
        assert create_res.status_code == 201, create_res.text
        pack = create_res.json()
        pack_id = pack["id"]
        assert pack["status"] == "completed"
        assert pack["verified"] is True
        assert pack["total_frames"] == 1
        assert pack["total_redacted_regions"] == 1
        assert "bystander-request@example.org" not in json.dumps(pack)

        # Clean /verify passes
        ver_res = await owner_a.get(f"/api/privacy/disclosure-packs/{pack_id}/verify")
        assert ver_res.status_code == 200
        ver = ver_res.json()
        assert ver["valid"] is True
        assert ver["signature_valid"] is True
        assert ver["frames_valid"] is True
        assert ver["verified_frames"] == 1

        # Clean /download succeeds and exported PNG passes pixel-level zero-leak proof
        dl_res = await owner_a.get(f"/api/privacy/disclosure-packs/{pack_id}/download")
        assert dl_res.status_code == 200
        assert dl_res.headers["content-type"] == "application/zip"
        with zipfile.ZipFile(io.BytesIO(dl_res.content), "r") as zf:
            exported_png = zf.read("frame_0001_redacted.png")
            decoded = cv2.imdecode(np.frombuffer(exported_png, dtype=np.uint8), cv2.IMREAD_COLOR)
            assert decoded is not None
            assert decoded.shape == (128, 128, 3)
            # Non-exempt bystander half [16:80, 16:48] is 100% block-redacted!
            for cy in range(16, 80, 16):
                for cx in range(16, 48, 16):
                    cell = decoded[cy : cy + 16, cx : cx + 16]
                    assert int(cell.max() - cell.min()) == 0
            # Exempt half [16:80, 48:80] remains crisp original checkerboard!
            assert np.array_equal(decoded[16:80, 48:80], raw_frame[16:80, 48:80])

        # Viewer in same tenant gets 403 on /verify and /download
        assert (await viewer_a.get(f"/api/privacy/disclosure-packs/{pack_id}/verify")).status_code == 403
        assert (await viewer_a.get(f"/api/privacy/disclosure-packs/{pack_id}/download")).status_code == 403

        # Tenant B owner gets 404 on Tenant A's pack metadata, /verify, and /download
        assert (await owner_b.get(f"/api/privacy/disclosure-packs/{pack_id}")).status_code == 404
        assert (await owner_b.get(f"/api/privacy/disclosure-packs/{pack_id}/verify")).status_code == 404
        assert (await owner_b.get(f"/api/privacy/disclosure-packs/{pack_id}/download")).status_code == 404

        # Tamper 1 byte inside exported PNG on disk -> /verify fails AND /download refuses!
        stored_zip = exports_dir / f"tenant_{tenant_a.id}" / "disclosure" / f"pack_{pack_id}.zip"
        assert stored_zip.is_file()
        with zipfile.ZipFile(stored_zip, "r") as zf:
            png_mut = bytearray(zf.read("frame_0001_redacted.png"))
        png_mut[-1] ^= 0x01
        _rewrite_zip_entry(stored_zip, "frame_0001_redacted.png", bytes(png_mut))

        tampered_ver = await owner_a.get(f"/api/privacy/disclosure-packs/{pack_id}/verify")
        assert tampered_ver.status_code == 200
        assert tampered_ver.json()["valid"] is False

        tampered_dl = await owner_a.get(f"/api/privacy/disclosure-packs/{pack_id}/download")
        assert tampered_dl.status_code == 409
    finally:
        await owner_b.aclose()
        await viewer_a.aclose()
        await owner_a.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_api_fails_closed_without_boxes_and_on_io_error(db_engine, monkeypatch, tmp_path):
    """Fail-closed when no redaction boxes exist, and failure-safe DB/disk state on I/O error."""
    engine, tenant, camera = db_engine
    clips_dir = tmp_path / "clips"
    exports_dir = tmp_path / "exports"
    tenant_clips = clips_dir / str(tenant.id)
    tenant_clips.mkdir(parents=True, exist_ok=True)

    snap_path = tenant_clips / "unboxed_snap.png"
    assert cv2.imwrite(str(snap_path), _checkerboard_bgr(64, 64))

    monkeypatch.setenv("SENTINEL_STORAGE__CLIPS_DIR", str(clips_dir))
    monkeypatch.setenv("SENTINEL_STORAGE__EXPORTS_DIR", str(exports_dir))

    async for session in get_session(engine):
        alert = Alert(
            tenant_id=tenant.id,
            camera_id=camera.id,
            alert_type="person",
            severity="medium",
            confidence=0.88,
            metadata_={"snapshot_path": str(snap_path)},  # NO face_boxes!
        )
        session.add(alert)
        await session.commit()
        alert_id = alert.id

    owner = await _make_client(engine, email="test@test.com")
    try:
        inc = await owner.post(
            "/api/incidents",
            json={"title": "Unboxed snapshot incident", "alert_ids": [alert_id]},
        )
        inc_id = inc.json()["id"]

        # 1. Default redact_unlisted_faces=True + no boxes -> fail closed (422, status="failed")
        res_no_boxes = await owner.post(
            "/api/privacy/disclosure-packs",
            json={
                "incident_id": inc_id,
                "legal_basis": "gdpr_sar",
                "recipient_identifier": "audit@example.com",
            },
        )
        assert res_no_boxes.status_code == 422
        assert list(exports_dir.rglob("*.zip")) == []
        assert list(exports_dir.rglob("*.tmp")) == []

        # 2. Explicit full_frame_fallback=True -> succeeds and redacts full frame
        res_fallback = await owner.post(
            "/api/privacy/disclosure-packs",
            json={
                "incident_id": inc_id,
                "legal_basis": "gdpr_sar",
                "recipient_identifier": "audit@example.com",
                "full_frame_fallback": True,
            },
        )
        assert res_fallback.status_code == 201, res_fallback.text
        fallback_pack_id = res_fallback.json()["id"]
        assert res_fallback.json()["status"] == "completed"

        # 3. Simulated I/O error during atomic ZIP write leaves status="failed" and zero orphaned files
        def _boom(*args, **kwargs):
            # Simulate a partial temp file created before an I/O crash
            out_path = Path(args[0])
            out_path.parent.mkdir(parents=True, exist_ok=True)
            partial_tmp = out_path.parent / f".{out_path.name}.crash.tmp"
            partial_tmp.write_bytes(b"partial-corrupt")
            raise OSError("simulated disk full")

        monkeypatch.setattr(pr_mod, "build_disclosure_pack_zip", _boom)

        res_io_err = await owner.post(
            "/api/privacy/disclosure-packs",
            json={
                "incident_id": inc_id,
                "legal_basis": "gdpr_sar",
                "recipient_identifier": "audit@example.com",
                "full_frame_fallback": True,
            },
        )
        assert res_io_err.status_code == 500

        async for session in get_session(engine):
            packs = (
                await session.execute(
                    select(DisclosurePack)
                    .where(DisclosurePack.tenant_id == tenant.id)
                    .order_by(DisclosurePack.id.asc())
                )
            ).scalars().all()
            assert len(packs) == 3
            assert packs[0].status == "failed"
            assert packs[1].status == "completed"
            assert packs[2].status == "failed"
            assert packs[2].failure_reason == "disclosure_export_failed:OSError"
            assert "disk full" not in (packs[2].failure_reason or "")
            assert packs[2].redacted_archive_path is None
            failed_pack_id = packs[2].id

        # Only the completed pack's ZIP should exist; ZERO .tmp files or failed pack ZIPs!
        zips = sorted(p.name for p in exports_dir.rglob("*.zip"))
        assert zips == [f"pack_{fallback_pack_id}.zip"]
        assert list(exports_dir.rglob("*.tmp")) == []

        # /download refuses failed pack and /verify reports valid=False
        assert (await owner.get(f"/api/privacy/disclosure-packs/{failed_pack_id}/download")).status_code == 409
        ver_failed = await owner.get(f"/api/privacy/disclosure-packs/{failed_pack_id}/verify")
        assert ver_failed.status_code == 200
        assert ver_failed.json()["valid"] is False
    finally:
        await owner.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()
