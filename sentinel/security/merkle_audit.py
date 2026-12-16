"""Cryptographic Merkle Hash-Chained Audit Trail and Epoch Sealing Engine."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.models.audit_chain import MerkleAuditBlock, MerkleEpochSeal
from sentinel.security.hardware_rot import HardwareRootOfTrust, global_hardware_rot

logger = logging.getLogger("sentinel.security.merkle")

GENESIS_PREV_HASH = "0" * 64


def canonical_json(data: Any) -> str:
    """Serialize dictionary to deterministic canonical JSON."""
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def compute_block_hash(
    sequence_number: int,
    prev_hash: str,
    created_at_iso: str,
    tenant_id: int,
    actor_id: int | None,
    action: str,
    payload_json: dict[str, Any],
) -> str:
    """Calculate cryptographic SHA-256 hash of an audit log block."""
    payload_str = canonical_json(payload_json)
    payload_hash = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()

    header = (
        f"{sequence_number}|{prev_hash}|{created_at_iso}|{tenant_id}|"
        f"{actor_id or 0}|{action}|{payload_hash}"
    )
    return hashlib.sha256(header.encode("utf-8")).hexdigest()


class MerkleTree:
    """RFC 6962 domain-separated binary Merkle Tree (no odd-leaf duplication collisions)."""

    @staticmethod
    def _hash_leaf(leaf_value: str) -> str:
        return hashlib.sha256(b"\x00" + leaf_value.encode("utf-8")).hexdigest()

    @staticmethod
    def _hash_node(left: str, right: str) -> str:
        return hashlib.sha256(b"\x01" + left.encode("utf-8") + right.encode("utf-8")).hexdigest()

    def __init__(self, leaf_hashes: list[str]) -> None:
        if not leaf_hashes:
            raise ValueError("Cannot construct MerkleTree with empty leaves")
        self.raw_leaves = list(leaf_hashes)
        self.leaves = [self._hash_leaf(h) for h in leaf_hashes]
        self.levels: list[list[str]] = [self.leaves]
        self._build()

    def _build(self) -> None:
        current = self.leaves
        while len(current) > 1:
            next_level: list[str] = []
            for i in range(0, len(current), 2):
                if i + 1 < len(current):
                    next_level.append(self._hash_node(current[i], current[i + 1]))
                else:
                    # Promote trailing odd node cleanly so [A, B, C] != [A, B, C, C]
                    next_level.append(current[i])
            self.levels.append(next_level)
            current = next_level

    @property
    def root(self) -> str:
        """Root hash of the Merkle Tree."""
        return self.levels[-1][0]

    def get_proof(self, leaf_index: int) -> list[dict[str, str]]:
        """Generate audit inclusion proof path for a leaf index."""
        if leaf_index < 0 or leaf_index >= len(self.leaves):
            raise IndexError(f"Leaf index {leaf_index} out of range")

        proof: list[dict[str, str]] = []
        idx = leaf_index
        for level in self.levels[:-1]:
            is_right = idx % 2 == 1
            sibling_idx = idx - 1 if is_right else idx + 1
            if sibling_idx < len(level):
                proof.append({
                    "position": "left" if is_right else "right",
                    "hash": level[sibling_idx],
                })
            idx //= 2
        return proof

    @staticmethod
    def verify_proof(leaf_hash: str, proof: list[dict[str, str]], expected_root: str) -> bool:
        """Verify that a leaf hash belongs to the domain-separated Merkle tree with given root."""
        current = MerkleTree._hash_leaf(leaf_hash)
        for step in proof:
            sibling = step["hash"]
            if step["position"] == "left":
                current = MerkleTree._hash_node(sibling, current)
            else:
                current = MerkleTree._hash_node(current, sibling)
        return current == expected_root


class MerkleAuditEngine:
    """Manages appending, validating, and sealing the cryptographic Merkle audit trail."""

    def __init__(self, rot: HardwareRootOfTrust | None = None) -> None:
        self.rot = rot or global_hardware_rot

    async def append_block(
        self,
        db: AsyncSession,
        tenant_id: int,
        action: str,
        payload: dict[str, Any],
        actor_id: int | None = None,
        commit: bool = True,
    ) -> MerkleAuditBlock:
        """Append a tamper-evident audit record to the persistent hash chain.

        With ``commit=False`` the block is flushed inside the caller's
        transaction so the audited change and its record succeed together.
        With ``commit=True`` the session must have no other pending work: a
        sequence collision with another process is retried with a fresh read.
        """
        attempts = 5 if commit else 1
        for attempt in range(attempts):
            block = await self._build_block(db, tenant_id, action, payload, actor_id)
            db.add(block)
            if not commit:
                await db.flush()
                return block
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                if attempt == attempts - 1:
                    raise
                continue
            await db.refresh(block)
            return block
        raise RuntimeError("unreachable")

    async def _build_block(
        self,
        db: AsyncSession,
        tenant_id: int,
        action: str,
        payload: dict[str, Any],
        actor_id: int | None,
    ) -> MerkleAuditBlock:
        latest_res = await db.execute(
            select(MerkleAuditBlock)
            .where(MerkleAuditBlock.tenant_id == tenant_id)
            .order_by(MerkleAuditBlock.sequence_number.desc())
            .limit(1)
        )
        latest_block = latest_res.scalar_one_or_none()

        next_seq = (latest_block.sequence_number + 1) if latest_block else 1
        prev_hash = latest_block.block_hash if latest_block else GENESIS_PREV_HASH

        now_dt = datetime.now(timezone.utc)
        now_iso = now_dt.isoformat()

        b_hash = compute_block_hash(
            sequence_number=next_seq,
            prev_hash=prev_hash,
            created_at_iso=now_iso,
            tenant_id=tenant_id,
            actor_id=actor_id,
            action=action,
            payload_json=payload,
        )

        return MerkleAuditBlock(
            tenant_id=tenant_id,
            sequence_number=next_seq,
            prev_hash=prev_hash,
            block_hash=b_hash,
            actor_id=actor_id,
            action=action,
            payload_json=payload,
            timestamp_iso=now_iso,
            created_at=now_dt,
        )

    @staticmethod
    def verify_chain_integrity(blocks: list[MerkleAuditBlock]) -> tuple[bool, int | None, str]:
        """
        Verify contiguous hash chain linkage across a list of audit blocks.
        Returns: (is_valid, corrupted_sequence_number_if_any, message).
        """
        if not blocks:
            return True, None, "Empty audit chain"

        sorted_blocks = sorted(blocks, key=lambda b: b.sequence_number)
        # Anchor at genesis and require 1..N so removing blocks from the start
        # or the middle of the chain is detected, not just edited blocks.
        prev_h = GENESIS_PREV_HASH
        expected_seq = 1

        for b in sorted_blocks:
            if b.sequence_number != expected_seq:
                return (
                    False,
                    expected_seq,
                    f"Missing audit block: expected sequence {expected_seq}, found {b.sequence_number}",
                )
            expected_seq += 1
            # 1. Check prev_hash link
            if b.prev_hash != prev_h:
                return (
                    False,
                    b.sequence_number,
                    f"Chain break at sequence {b.sequence_number}: expected prev_hash {prev_h}, got {b.prev_hash}",
                )

            # 2. Check block hash computation
            ts_str = getattr(b, "timestamp_iso", None) or b.created_at.isoformat()
            expected_hash = compute_block_hash(
                sequence_number=b.sequence_number,
                prev_hash=b.prev_hash,
                created_at_iso=ts_str,
                tenant_id=b.tenant_id,
                actor_id=b.actor_id,
                action=b.action,
                payload_json=b.payload_json,
            )
            if b.block_hash != expected_hash:
                return (
                    False,
                    b.sequence_number,
                    f"Tampered block hash at sequence {b.sequence_number}: expected {expected_hash}, recorded {b.block_hash}",
                )

            prev_h = b.block_hash

        return True, None, f"Audit chain verified successfully across {len(blocks)} blocks"

    @staticmethod
    def _epoch_seal_preimage(
        tenant_id: int,
        epoch_index: int,
        start_sequence: int,
        end_sequence: int,
        merkle_root: str,
    ) -> bytes:
        return (
            f"sentinel-merkle-epoch-v2|{int(tenant_id)}|{int(epoch_index)}|"
            f"{int(start_sequence)}|{int(end_sequence)}|{merkle_root}"
        ).encode("utf-8")

    async def seal_epoch(
        self,
        db: AsyncSession,
        tenant_id: int,
        start_seq: int,
        end_seq: int,
    ) -> MerkleEpochSeal:
        """Construct a Merkle Tree over sequence range [start_seq, end_seq] and sign bound epoch metadata with RoT."""
        res = await db.execute(
            select(MerkleAuditBlock)
            .where(
                MerkleAuditBlock.tenant_id == tenant_id,
                MerkleAuditBlock.sequence_number >= start_seq,
                MerkleAuditBlock.sequence_number <= end_seq,
            )
            .order_by(MerkleAuditBlock.sequence_number.asc())
        )
        blocks = res.scalars().all()
        if not blocks:
            raise ValueError(f"No audit blocks found in sequence range [{start_seq}, {end_seq}]")

        tree = MerkleTree([b.block_hash for b in blocks])
        merkle_root = tree.root

        # Find latest epoch index before signing so epoch_index is cryptographically bound
        # and enforce contiguous non-overlapping seal ranges.
        latest_seal_res = await db.execute(
            select(MerkleEpochSeal)
            .where(MerkleEpochSeal.tenant_id == tenant_id)
            .order_by(MerkleEpochSeal.epoch_index.desc())
            .limit(1)
        )
        latest_seal = latest_seal_res.scalar_one_or_none()
        if latest_seal is not None and start_seq <= latest_seal.end_sequence:
            raise ValueError(
                f"Overlapping epoch seal range [{start_seq}, {end_seq}] overlaps prior seal up to {latest_seal.end_sequence}"
            )
        next_epoch = (latest_seal.epoch_index + 1) if latest_seal else 1

        # Anchor KeyVault public epoch ledger and sign bound epoch tuple atomically
        from sentinel.provenance.key_vault import sync_vault_epochs_to_db  # noqa: PLC0415

        await sync_vault_epochs_to_db(db, self.rot.vault)
        preimage = self._epoch_seal_preimage(
            tenant_id=tenant_id,
            epoch_index=next_epoch,
            start_sequence=start_seq,
            end_sequence=end_seq,
            merkle_root=merkle_root,
        )
        _rot_epoch_id, sig_raw, pub_fp = self.rot.vault.sign_with_epoch(preimage)
        sig_b64 = base64.b64encode(sig_raw).decode("ascii")

        seal = MerkleEpochSeal(
            tenant_id=tenant_id,
            epoch_index=next_epoch,
            start_sequence=start_seq,
            end_sequence=end_seq,
            merkle_root=merkle_root,
            signature_base64=sig_b64,
            public_key_fingerprint=pub_fp,
        )
        db.add(seal)
        await db.commit()
        await db.refresh(seal)
        return seal

    def verify_epoch_seal(self, seal: MerkleEpochSeal) -> bool:
        """Verify a MerkleEpochSeal signature (v2 bound tuple with v1 legacy root-only fallback)."""
        try:
            sig_raw = base64.b64decode(seal.signature_base64)
            bound_preimage = self._epoch_seal_preimage(
                tenant_id=seal.tenant_id,
                epoch_index=seal.epoch_index,
                start_sequence=seal.start_sequence,
                end_sequence=seal.end_sequence,
                merkle_root=seal.merkle_root,
            )
            if self.rot.verify_bytes(
                bound_preimage,
                sig_raw,
                fingerprint=seal.public_key_fingerprint,
            ):
                return True
            # Backward-compatible fallback for legacy root-only seals
            return self.rot.verify_bytes(
                seal.merkle_root.encode("utf-8"),
                sig_raw,
                fingerprint=seal.public_key_fingerprint,
            )
        except Exception:
            return False


# Global Merkle Audit Singleton
global_merkle_engine = MerkleAuditEngine()
