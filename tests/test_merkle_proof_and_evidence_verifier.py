"""Rank 16 tests: F-01 Merkle inclusion proof tamper resistance & offline evidence bundle verifier."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import zipfile

import pytest
from sqlalchemy import select, text

from sentinel.cli.sentinelctl import main as sentinelctl_main
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.models.base import get_session
from sentinel.provenance.quorum_sig import seal_provenance_receipt
from sentinel.provenance.verifier import (
    package_evidence_bundle,
    verify_evidence_bundle,
)
from sentinel.security.hardware_rot import EvidenceSigner, HardwareRootOfTrust
from sentinel.security.merkle_audit import (
    MerkleAuditEngine,
    MerkleTree,
    compute_block_hash,
    global_merkle_engine,
)
from tests.conftest import _make_client


async def _drop_append_only_triggers(engine) -> None:
    """Simulate an offline/rogue DB attacker bypassing SQLite append-only triggers."""
    async with engine.begin() as conn:
        await conn.exec_driver_sql("DROP TRIGGER IF EXISTS merkle_audit_blocks_no_update")
        await conn.exec_driver_sql("DROP TRIGGER IF EXISTS merkle_audit_blocks_no_delete")


async def _seed_chain_and_seal(engine, tenant_id: int, count: int = 4, *, seal: bool = True):
    blocks: list[MerkleAuditBlock] = []
    async for session in get_session(engine):
        for idx in range(count):
            blk = await global_merkle_engine.append_block(
                session,
                tenant_id=tenant_id,
                action=f"evidence.clip_{idx + 1}",
                payload={"clip_index": idx + 1, "camera_id": 1},
                actor_id=1,
            )
            blocks.append(blk)
        epoch_seal = None
        if seal:
            epoch_seal = await global_merkle_engine.seal_epoch(
                session, tenant_id=tenant_id, start_seq=1, end_seq=count
            )
        return blocks, epoch_seal


# ---------------------------------------------------------------------------
# F-01: GET /api/audit/chain/proof/{sequence_number} tamper-detection tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f01_valid_sealed_block_proof(db_engine):
    engine, tenant, _camera = db_engine
    blocks, seal = await _seed_chain_and_seal(engine, tenant.id, count=4, seal=True)
    client = await _make_client(engine)
    try:
        res = await client.get("/api/audit/chain/proof/2")
        assert res.status_code == 200
        data = res.json()

        assert data["sequence_number"] == 2
        assert data["sealed"] is True
        assert data["block_hash_valid"] is True
        assert data["range_valid"] is True
        assert data["inclusion_valid"] is True
        assert data["root_matches_seal"] is True
        assert data["seal_verified"] is True
        assert data["valid"] is True
        assert data["seal_merkle_root"] == seal.merkle_root
        assert data["computed_merkle_root"] == seal.merkle_root
        assert data["merkle_root"] == seal.merkle_root
        assert data["block_hash"] == blocks[1].block_hash
        assert data["proof_path"] == data["proof"]
        assert data["seal"]["epoch_index"] == seal.epoch_index
        assert data["errors"] == []
    finally:
        await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_f01_tampered_payload_json_fails_block_hash_and_valid(db_engine):
    engine, tenant, _camera = db_engine
    await _seed_chain_and_seal(engine, tenant.id, count=4, seal=True)
    await _drop_append_only_triggers(engine)

    # Tamper payload_json in DB while keeping stored block_hash unchanged (exact F-01 bug!)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE merkle_audit_blocks SET payload_json = :payload "
                "WHERE tenant_id = :tid AND sequence_number = 2"
            ),
            {"payload": json.dumps({"clip_index": 999, "tampered": True}), "tid": tenant.id},
        )

    client = await _make_client(engine)
    try:
        res = await client.get("/api/audit/chain/proof/2")
        assert res.status_code == 200
        data = res.json()

        assert data["sealed"] is True
        assert data["block_hash_valid"] is False
        assert data["root_matches_seal"] is False
        assert data["inclusion_valid"] is False
        assert data["valid"] is False
    finally:
        await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_f01_tampered_stored_block_hash_and_forged_block_fail_root_matches_seal(db_engine):
    engine, tenant, _camera = db_engine
    blocks, seal = await _seed_chain_and_seal(engine, tenant.id, count=4, seal=True)
    await _drop_append_only_triggers(engine)

    # Case 1: Coherently rewrite last sealed block (payload_json + recomputed block_hash)
    # so block_hash_valid and range_valid still pass, proving root_matches_seal catches it!
    last_blk = blocks[-1]
    forged_payload = {"clip_index": 4, "camera_id": 1, "forged": "after-seal"}
    forged_hash = compute_block_hash(
        sequence_number=last_blk.sequence_number,
        prev_hash=last_blk.prev_hash,
        created_at_iso=last_blk.timestamp_iso,
        tenant_id=last_blk.tenant_id,
        actor_id=last_blk.actor_id,
        action=last_blk.action,
        payload_json=forged_payload,
    )
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE merkle_audit_blocks "
                "SET payload_json = :payload, block_hash = :bhash "
                "WHERE tenant_id = :tid AND sequence_number = 4"
            ),
            {"payload": json.dumps(forged_payload), "bhash": forged_hash, "tid": tenant.id},
        )

    client = await _make_client(engine)
    try:
        res = await client.get("/api/audit/chain/proof/4")
        assert res.status_code == 200
        data = res.json()

        assert data["sealed"] is True
        assert data["block_hash_valid"] is True
        assert data["range_valid"] is True
        assert data["computed_merkle_root"] != seal.merkle_root
        assert data["root_matches_seal"] is False
        assert data["inclusion_valid"] is False
        assert data["valid"] is False

        # Case 2: Mutate ONLY stored block_hash on block 4 (payload untouched relative to forged)
        bogus_hash = "f" * 64
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE merkle_audit_blocks SET block_hash = :bhash "
                    "WHERE tenant_id = :tid AND sequence_number = 4"
                ),
                {"bhash": bogus_hash, "tid": tenant.id},
            )
        res2 = await client.get("/api/audit/chain/proof/4")
        assert res2.status_code == 200
        data2 = res2.json()
        assert data2["block_hash_valid"] is False
        assert data2["root_matches_seal"] is False
        assert data2["valid"] is False
    finally:
        await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_f01_missing_deleted_leaf_in_sealed_range_fails_range_valid(db_engine):
    engine, tenant, _camera = db_engine
    await _seed_chain_and_seal(engine, tenant.id, count=4, seal=True)
    await _drop_append_only_triggers(engine)

    # Delete leaf 3 inside sealed range [1, 4]
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "DELETE FROM merkle_audit_blocks "
                "WHERE tenant_id = :tid AND sequence_number = 3"
            ),
            {"tid": tenant.id},
        )

    client = await _make_client(engine)
    try:
        res = await client.get("/api/audit/chain/proof/2")
        assert res.status_code == 200
        data = res.json()

        assert data["sealed"] is True
        assert data["range_valid"] is False
        assert data["root_matches_seal"] is False
        assert data["valid"] is False
    finally:
        await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_f01_broken_prev_hash_and_reordered_leaf_fail_range_valid(db_engine):
    engine, tenant, _camera = db_engine
    blocks, seal = await _seed_chain_and_seal(engine, tenant.id, count=4, seal=True)

    # Direct engine check: reordered leaves [1, 3, 2, 4] MUST fail range_valid
    reordered = [blocks[0], blocks[2], blocks[1], blocks[3]]
    res_reordered = global_merkle_engine.verify_inclusion_proof(
        target_block=blocks[1],
        blocks=reordered,
        range_start=1,
        expected_end=4,
        seal=seal,
    )
    assert res_reordered.range_valid is False
    assert res_reordered.valid is False

    # DB + API check: break prev_hash linkage on block 3
    await _drop_append_only_triggers(engine)
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE merkle_audit_blocks SET prev_hash = :ph "
                "WHERE tenant_id = :tid AND sequence_number = 3"
            ),
            {"ph": "a" * 64, "tid": tenant.id},
        )

    client = await _make_client(engine)
    try:
        res = await client.get("/api/audit/chain/proof/2")
        assert res.status_code == 200
        data = res.json()

        assert data["sealed"] is True
        assert data["range_valid"] is False
        assert data["valid"] is False
    finally:
        await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_f01_forged_epoch_seal_signature_fails_seal_verified(db_engine):
    engine, tenant, _camera = db_engine
    await _seed_chain_and_seal(engine, tenant.id, count=4, seal=True)

    forged_sig = base64.b64encode(b"\x00" * 64).decode("ascii")
    async with engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE merkle_epoch_seals SET signature_base64 = :sig "
                "WHERE tenant_id = :tid AND epoch_index = 1"
            ),
            {"sig": forged_sig, "tid": tenant.id},
        )

    client = await _make_client(engine)
    try:
        res = await client.get("/api/audit/chain/proof/2")
        assert res.status_code == 200
        data = res.json()

        assert data["sealed"] is True
        assert data["block_hash_valid"] is True
        assert data["range_valid"] is True
        assert data["root_matches_seal"] is True
        assert data["seal_verified"] is False
        assert data["valid"] is False
    finally:
        await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_f01_unsealed_block_valid_and_tamper_detection(db_engine):
    engine, tenant, _camera = db_engine
    await _seed_chain_and_seal(engine, tenant.id, count=3, seal=False)
    client = await _make_client(engine)
    try:
        # Valid unsealed block -> sealed=False, root_matches_seal=None, seal_verified=None, valid=True
        res = await client.get("/api/audit/chain/proof/2")
        assert res.status_code == 200
        data = res.json()
        assert data["sealed"] is False
        assert data["block_hash_valid"] is True
        assert data["range_valid"] is True
        assert data["inclusion_valid"] is True
        assert data["root_matches_seal"] is None
        assert data["seal_verified"] is None
        assert data["seal_merkle_root"] is None
        assert len(data["computed_merkle_root"]) == 64
        assert data["valid"] is True

        # Tamper payload on unsealed block -> block_hash_valid=False, valid=False
        await _drop_append_only_triggers(engine)
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "UPDATE merkle_audit_blocks SET payload_json = :payload "
                    "WHERE tenant_id = :tid AND sequence_number = 2"
                ),
                {"payload": json.dumps({"tampered_unsealed": True}), "tid": tenant.id},
            )

        res_tampered = await client.get("/api/audit/chain/proof/2")
        assert res_tampered.status_code == 200
        data_t = res_tampered.json()
        assert data_t["sealed"] is False
        assert data_t["block_hash_valid"] is False
        assert data_t["root_matches_seal"] is None
        assert data_t["seal_verified"] is None
        assert data_t["valid"] is False
    finally:
        await client.aclose()
        from sentinel.main import app

        app.dependency_overrides.clear()


# ---------------------------------------------------------------------------
# Offline Evidence Bundle Verifier & `sentinelctl evidence verify`
# ---------------------------------------------------------------------------


async def _build_full_evidence_artifacts(engine, tenant_id: int, camera_id: int, tmp_path: Path):
    """Create a real clip, signed ProvenanceReceipt, Merkle audit block, proof, and signed epoch seal."""
    rot = HardwareRootOfTrust(key_dir=tmp_path / "rot_vault")
    merkle = MerkleAuditEngine(rot=rot)

    clip_bytes = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isomSENTINEL_EVIDENCE_CLIP_BYTES"
    clip_sha256 = hashlib.sha256(clip_bytes).hexdigest()
    clip_path = tmp_path / "alert_clip_42.mp4"
    clip_path.write_bytes(clip_bytes)

    async for session in get_session(engine):
        receipt = await seal_provenance_receipt(
            session,
            tenant_id=tenant_id,
            camera_id=camera_id,
            clip_path=str(clip_path),
            clip_sha256=clip_sha256,
            gop_count=3,
            gop_merkle_root="1" * 64,
            sei_chain_head="2" * 64,
            sei_chain_valid=True,
            alert_id=42,
            rot=rot,
        )
        await merkle.append_block(
            session,
            tenant_id=tenant_id,
            action="footage.prelude",
            payload={"camera_id": camera_id},
            actor_id=1,
        )
        target_block = await merkle.append_block(
            session,
            tenant_id=tenant_id,
            action="footage.clip_sealed",
            payload={"alert_id": 42, "clip_sha256": clip_sha256},
            actor_id=1,
        )
        await merkle.append_block(
            session,
            tenant_id=tenant_id,
            action="footage.epilogue",
            payload={"camera_id": camera_id},
            actor_id=1,
        )
        seal = await merkle.seal_epoch(session, tenant_id=tenant_id, start_seq=1, end_seq=3)

        all_blocks = list(
            (
                await session.execute(
                    select(MerkleAuditBlock)
                    .where(MerkleAuditBlock.tenant_id == tenant_id)
                    .order_by(MerkleAuditBlock.sequence_number.asc())
                )
            )
            .scalars()
            .all()
        )
        tree = MerkleTree([b.block_hash for b in all_blocks])
        proof_path = tree.get_proof(1)
        merkle_proof = {
            "sequence_number": target_block.sequence_number,
            "block_hash": target_block.block_hash,
            "merkle_root": seal.merkle_root,
            "proof_path": proof_path,
        }
        return rot, clip_path, clip_bytes, receipt, target_block, merkle_proof, seal


@pytest.mark.asyncio
async def test_offline_evidence_bundle_clean_and_reproducible_and_cli(
    db_engine, tmp_path: Path, capsys
):
    engine, tenant, camera = db_engine
    rot, clip_path, _clip_bytes, receipt, target_block, merkle_proof, seal = (
        await _build_full_evidence_artifacts(engine, tenant.id, camera.id, tmp_path)
    )

    bundle_zip = tmp_path / "evidence_bundle.zip"
    bundle_zip_2 = tmp_path / "evidence_bundle_copy.zip"
    pubkey_path = tmp_path / "pinned_rot.pem"
    pubkey_path.write_text(rot.public_key_pem, encoding="utf-8")

    package_evidence_bundle(
        bundle_zip,
        clip_path=clip_path,
        receipt=receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=merkle_proof,
        epoch_seal=seal,
        audit_block=target_block,
    )
    package_evidence_bundle(
        bundle_zip_2,
        clip_path=clip_path,
        receipt=receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=merkle_proof,
        epoch_seal=seal,
        audit_block=target_block,
    )
    # Reproducible packaging check
    assert bundle_zip.read_bytes() == bundle_zip_2.read_bytes()

    # Direct Python API verification (both .zip and extracted directory)
    report = verify_evidence_bundle(bundle_zip, public_key_pem=rot.public_key_pem)
    assert report.valid is True
    assert report.clip_sha256_valid is True
    assert report.receipt_signature_valid is True
    assert report.block_hash_valid is True
    assert report.merkle_inclusion_valid is True
    assert report.seal_signature_valid is True
    assert report.errors == []

    extracted_dir = tmp_path / "extracted_bundle"
    with zipfile.ZipFile(bundle_zip, "r") as zf:
        zf.extractall(extracted_dir)
    untrusted_dir_report = verify_evidence_bundle(extracted_dir)
    assert untrusted_dir_report.valid is False
    assert untrusted_dir_report.receipt_signature_valid is False

    dir_report = verify_evidence_bundle(extracted_dir, allow_self_signed_bundle=True)
    assert dir_report.valid is True
    assert dir_report.details["key_source"] == "bundle"

    # CLI check: sentinelctl evidence verify <bundle> --pubkey <pem> --json
    exit_code = sentinelctl_main(
        ["evidence", "verify", str(bundle_zip), "--pubkey", str(pubkey_path), "--json"]
    )
    assert exit_code == 0
    cli_payload = json.loads(capsys.readouterr().out)
    assert cli_payload["valid"] is True
    assert cli_payload["clip_sha256_valid"] is True
    assert cli_payload["receipt_signature_valid"] is True
    assert cli_payload["block_hash_valid"] is True
    assert cli_payload["merkle_inclusion_valid"] is True
    assert cli_payload["seal_signature_valid"] is True


@pytest.mark.asyncio
async def test_offline_evidence_bundle_tamper_cases_and_cli_exit_1(
    db_engine, tmp_path: Path, capsys
):
    engine, tenant, camera = db_engine
    rot, clip_path, clip_bytes, receipt, target_block, merkle_proof, seal = (
        await _build_full_evidence_artifacts(engine, tenant.id, camera.id, tmp_path)
    )
    pubkey_path = tmp_path / "pinned_rot.pem"
    pubkey_path.write_text(rot.public_key_pem, encoding="utf-8")

    # 1. 1-byte flip in clip -> clip_sha256_valid=False, valid=False, exit 1
    flipped_clip = bytearray(clip_bytes)
    flipped_clip[-1] ^= 0x01
    clip_tampered_zip = tmp_path / "clip_tampered.zip"
    package_evidence_bundle(
        clip_tampered_zip,
        clip_bytes=bytes(flipped_clip),
        clip_filename=clip_path.name,
        receipt=receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=merkle_proof,
        epoch_seal=seal,
        audit_block=target_block,
    )
    code1 = sentinelctl_main(
        ["evidence", "verify", str(clip_tampered_zip), "--pubkey", str(pubkey_path), "--json"]
    )
    assert code1 == 1
    out1 = json.loads(capsys.readouterr().out)
    assert out1["clip_sha256_valid"] is False
    assert out1["valid"] is False

    # 2. Tampered receipt signature (even with `"verified": true` forged in JSON!)
    bad_receipt = {
        "clip_filename": clip_path.name,
        "clip_sha256": receipt.clip_sha256,
        "public_key_fingerprint": receipt.public_key_fingerprint,
        "signature_b64": base64.b64encode(b"\x55" * 64).decode("ascii"),
        "verified": True,
        "valid": True,
        "canonical_payload": dict(receipt.canonical_payload),
    }
    sig_tampered_zip = tmp_path / "receipt_sig_tampered.zip"
    package_evidence_bundle(
        sig_tampered_zip,
        clip_bytes=clip_bytes,
        clip_filename=clip_path.name,
        receipt=bad_receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=merkle_proof,
        epoch_seal=seal,
        audit_block=target_block,
    )
    code2 = sentinelctl_main(
        ["evidence", "verify", str(sig_tampered_zip), "--pubkey", str(pubkey_path), "--json"]
    )
    assert code2 == 1
    out2 = json.loads(capsys.readouterr().out)
    assert out2["clip_sha256_valid"] is True
    assert out2["receipt_signature_valid"] is False
    assert out2["valid"] is False

    # 3. Tampered Merkle proof sibling hash -> merkle_inclusion_valid=False, valid=False, exit 1
    bad_proof = {
        **merkle_proof,
        "proof_path": [
            {"position": step["position"], "hash": "0" * 64}
            for step in merkle_proof["proof_path"]
        ],
    }
    proof_tampered_zip = tmp_path / "merkle_proof_tampered.zip"
    package_evidence_bundle(
        proof_tampered_zip,
        clip_bytes=clip_bytes,
        clip_filename=clip_path.name,
        receipt=receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=bad_proof,
        epoch_seal=seal,
        audit_block=target_block,
    )
    code3 = sentinelctl_main(
        ["evidence", "verify", str(proof_tampered_zip), "--pubkey", str(pubkey_path), "--json"]
    )
    assert code3 == 1
    out3 = json.loads(capsys.readouterr().out)
    assert out3["merkle_inclusion_valid"] is False
    assert out3["valid"] is False

    # 4. Tampered epoch seal root / signature -> seal_signature_valid=False, valid=False, exit 1
    bad_seal = {
        "tenant_id": seal.tenant_id,
        "epoch_index": seal.epoch_index,
        "start_sequence": seal.start_sequence,
        "end_sequence": seal.end_sequence,
        "merkle_root": "9" * 64,
        "signature_base64": seal.signature_base64,
        "public_key_fingerprint": seal.public_key_fingerprint,
    }
    seal_tampered_zip = tmp_path / "epoch_seal_tampered.zip"
    package_evidence_bundle(
        seal_tampered_zip,
        clip_bytes=clip_bytes,
        clip_filename=clip_path.name,
        receipt=receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=merkle_proof,
        epoch_seal=bad_seal,
        audit_block=target_block,
    )
    code4 = sentinelctl_main(
        ["evidence", "verify", str(seal_tampered_zip), "--pubkey", str(pubkey_path), "--json"]
    )
    assert code4 == 1
    out4 = json.loads(capsys.readouterr().out)
    assert out4["seal_signature_valid"] is False
    assert out4["merkle_inclusion_valid"] is False
    assert out4["valid"] is False

    # 5. Tampered audit block payload_json inside merkle_proof.json (stored block_hash unchanged)
    tampered_block = {
        "sequence_number": target_block.sequence_number,
        "prev_hash": target_block.prev_hash,
        "block_hash": target_block.block_hash,
        "tenant_id": target_block.tenant_id,
        "actor_id": target_block.actor_id,
        "action": target_block.action,
        "payload_json": {"alert_id": 42, "clip_sha256": receipt.clip_sha256, "forged": True},
        "timestamp_iso": target_block.timestamp_iso,
    }
    blk_tampered_zip = tmp_path / "block_payload_tampered.zip"
    package_evidence_bundle(
        blk_tampered_zip,
        clip_bytes=clip_bytes,
        clip_filename=clip_path.name,
        receipt=receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=merkle_proof,
        epoch_seal=seal,
        audit_block=tampered_block,
    )
    report5 = verify_evidence_bundle(blk_tampered_zip, public_key_pem=rot.public_key_pem)
    assert report5.block_hash_valid is False
    assert report5.merkle_inclusion_valid is False
    assert report5.valid is False

    # 6. Wrong pinned public key -> fails closed even if bundle contains matching public_key.pem
    other_rot = HardwareRootOfTrust(key_dir=tmp_path / "other_rot_vault")
    clean_zip = tmp_path / "clean_for_wrong_key.zip"
    package_evidence_bundle(
        clean_zip,
        clip_bytes=clip_bytes,
        clip_filename=clip_path.name,
        receipt=receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=merkle_proof,
        epoch_seal=seal,
        audit_block=target_block,
    )
    report6 = verify_evidence_bundle(clean_zip, public_key_pem=other_rot.public_key_pem)
    assert report6.receipt_signature_valid is False
    assert report6.seal_signature_valid is False
    assert report6.valid is False

    # 7. Stripped epoch_seal.json when merkle_proof.json is present -> fails closed
    stripped_zip = tmp_path / "stripped_seal.zip"
    package_evidence_bundle(
        stripped_zip,
        clip_bytes=clip_bytes,
        clip_filename=clip_path.name,
        receipt=receipt,
        public_key_pem=rot.public_key_pem,
        merkle_proof=merkle_proof,
        epoch_seal=None,
        audit_block=target_block,
    )
    report7 = verify_evidence_bundle(stripped_zip, public_key_pem=rot.public_key_pem)
    assert report7.seal_signature_valid is False
    assert report7.valid is False


def test_offline_evidence_bundle_supports_evidence_signer_manifest(tmp_path: Path):
    """Also verify bundles packaged with EvidenceSigner manifests without Merkle files."""
    rot = HardwareRootOfTrust(key_dir=tmp_path / "rot_manifest")
    signer = EvidenceSigner(rot=rot)
    clip_bytes = b"sentinel-manifest-clip-bytes"
    manifest = signer.create_evidence_manifest(
        tenant_id=1,
        evidence_type="video_clip",
        payload_bytes=clip_bytes,
        metadata={"clip_filename": "clip.mp4"},
    )
    bundle_zip = tmp_path / "manifest_bundle.zip"
    package_evidence_bundle(
        bundle_zip,
        clip_bytes=clip_bytes,
        clip_filename="clip.mp4",
        receipt=manifest,
        public_key_pem=rot.public_key_pem,
    )
    report = verify_evidence_bundle(bundle_zip, public_key_pem=rot.public_key_pem)
    assert report.valid is True
    assert report.clip_sha256_valid is True
    assert report.receipt_signature_valid is True
    assert report.block_hash_valid is None
    assert report.merkle_inclusion_valid is None
    assert report.seal_signature_valid is None
