"""Unit tests for Cryptographic Merkle Audit Trail and Tree Proofs."""

from datetime import datetime, timezone
from sentinel.models.audit_chain import MerkleAuditBlock
from sentinel.security.merkle_audit import (
    MerkleAuditEngine,
    MerkleTree,
    compute_block_hash,
)


def test_compute_block_hash_deterministic():
    now_iso = datetime.now(timezone.utc).isoformat()
    h1 = compute_block_hash(
        sequence_number=1,
        prev_hash="0" * 64,
        created_at_iso=now_iso,
        tenant_id=1,
        actor_id=10,
        action="camera.create",
        payload_json={"name": "North Gate", "rtsp": "rtsp://camera1"},
    )
    h2 = compute_block_hash(
        sequence_number=1,
        prev_hash="0" * 64,
        created_at_iso=now_iso,
        tenant_id=1,
        actor_id=10,
        action="camera.create",
        payload_json={"rtsp": "rtsp://camera1", "name": "North Gate"},  # Reordered keys
    )
    assert h1 == h2
    assert len(h1) == 64


def test_merkle_tree_proof_generation_and_verification():
    leaves = [
        "a" * 64,
        "b" * 64,
        "c" * 64,
        "d" * 64,
    ]
    tree = MerkleTree(leaves)
    assert len(tree.root) == 64

    # Verify inclusion proof for leaf 2 ("c"*64)
    proof_c = tree.get_proof(2)
    assert len(proof_c) == 2
    assert MerkleTree.verify_proof("c" * 64, proof_c, tree.root) is True

    # Tampered leaf fails verification
    assert MerkleTree.verify_proof("x" * 64, proof_c, tree.root) is False


def test_chain_integrity_tamper_detection():
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()

    # Block 1
    h1 = compute_block_hash(1, "0" * 64, now_iso, 1, 1, "login", {"ip": "127.0.0.1"})
    b1 = MerkleAuditBlock(
        tenant_id=1,
        sequence_number=1,
        prev_hash="0" * 64,
        block_hash=h1,
        actor_id=1,
        action="login",
        payload_json={"ip": "127.0.0.1"},
        timestamp_iso=now_iso,
        created_at=now,
    )

    # Block 2
    h2 = compute_block_hash(2, h1, now_iso, 1, 1, "stream.start", {"camera_id": 4})
    b2 = MerkleAuditBlock(
        tenant_id=1,
        sequence_number=2,
        prev_hash=h1,
        block_hash=h2,
        actor_id=1,
        action="stream.start",
        payload_json={"camera_id": 4},
        timestamp_iso=now_iso,
        created_at=now,
    )

    # 1. Valid chain passes
    valid, bad_seq, msg = MerkleAuditEngine.verify_chain_integrity([b1, b2])
    assert valid is True
    assert bad_seq is None

    # 2. Tampered payload in Block 1 fails
    b1_tampered = MerkleAuditBlock(
        tenant_id=1,
        sequence_number=1,
        prev_hash="0" * 64,
        block_hash=h1,
        actor_id=1,
        action="login",
        payload_json={"ip": "10.0.0.99"},  # Tampered IP
        timestamp_iso=now_iso,
        created_at=now,
    )
    valid_t, bad_seq_t, msg_t = MerkleAuditEngine.verify_chain_integrity([b1_tampered, b2])
    assert valid_t is False
    assert bad_seq_t == 1
    assert "Tampered block hash" in msg_t
