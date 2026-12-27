"""Cryptographic Merkle Hash-Chained Audit Trail and Epoch Sealing Engine."""

from __future__ import annotations

import base64
from dataclasses import dataclass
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


def recompute_block_hash(block: MerkleAuditBlock) -> str:
    """Recompute the cryptographic block hash from stored block header fields and payload."""
    ts_str = getattr(block, "timestamp_iso", None) or block.created_at.isoformat()
    return compute_block_hash(
        sequence_number=block.sequence_number,
        prev_hash=block.prev_hash,
        created_at_iso=ts_str,
        tenant_id=block.tenant_id,
        actor_id=block.actor_id,
        action=block.action,
        payload_json=block.payload_json,
    )


@dataclass(frozen=True)
class InclusionProofResult:
    """Structured result for Merkle audit inclusion proof generation and verification."""

    sequence_number: int
    epoch_index: int | None
    range_start: int
    range_end: int
    block_hash: str
    recomputed_block_hash: str
    merkle_root: str
    computed_merkle_root: str
    seal_merkle_root: str | None
    proof_path: list[dict[str, str]]
    sealed: bool
    block_hash_valid: bool
    range_valid: bool
    inclusion_valid: bool
    root_matches_seal: bool | None
    seal_verified: bool | None
    valid: bool
    seal: dict[str, Any] | None = None
    errors: tuple[str, ...] = ()

    def to_api_dict(self) -> dict[str, Any]:
        """Serialize to backward-compatible API response dictionary with granular checks."""
        return {
            "sequence_number": self.sequence_number,
            "epoch_index": self.epoch_index,
            "range_start": self.range_start,
            "range_end": self.range_end,
            "block_hash": self.block_hash,
            "recomputed_block_hash": self.recomputed_block_hash,
            "merkle_root": self.merkle_root,
            "computed_merkle_root": self.computed_merkle_root,
            "seal_merkle_root": self.seal_merkle_root,
            "proof_path": list(self.proof_path),
            "proof": list(self.proof_path),
            "seal": dict(self.seal) if self.seal is not None else None,
            "sealed": self.sealed,
            "block_hash_valid": self.block_hash_valid,
            "range_valid": self.range_valid,
            "inclusion_valid": self.inclusion_valid,
            "root_matches_seal": self.root_matches_seal,
            "seal_verified": self.seal_verified,
            "valid": self.valid,
            "errors": list(self.errors),
        }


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
    def epoch_seal_preimage(
        tenant_id: int,
        epoch_index: int,
        start_sequence: int,
        end_sequence: int,
        merkle_root: str,
    ) -> bytes:
        """Canonical v2 signing preimage binding tenant, epoch, range, and Merkle root."""
        return (
            f"sentinel-merkle-epoch-v2|{int(tenant_id)}|{int(epoch_index)}|"
            f"{int(start_sequence)}|{int(end_sequence)}|{merkle_root}"
        ).encode("utf-8")

    @staticmethod
    def _epoch_seal_preimage(
        tenant_id: int,
        epoch_index: int,
        start_sequence: int,
        end_sequence: int,
        merkle_root: str,
    ) -> bytes:
        return MerkleAuditEngine.epoch_seal_preimage(
            tenant_id=tenant_id,
            epoch_index=epoch_index,
            start_sequence=start_sequence,
            end_sequence=end_sequence,
            merkle_root=merkle_root,
        )

    async def seal_epoch(
        self,
        db: AsyncSession,
        tenant_id: int,
        start_seq: int,
        end_seq: int,
    ) -> MerkleEpochSeal:
        """Construct a Merkle Tree over sequence range [start_seq, end_seq] and sign bound epoch metadata with RoT."""
        if start_seq < 1 or end_seq < start_seq:
            raise ValueError(f"Invalid epoch seal range [{start_seq}, {end_seq}]")

        res = await db.execute(
            select(MerkleAuditBlock)
            .where(
                MerkleAuditBlock.tenant_id == tenant_id,
                MerkleAuditBlock.sequence_number >= start_seq,
                MerkleAuditBlock.sequence_number <= end_seq,
            )
            .order_by(MerkleAuditBlock.sequence_number.asc())
        )
        blocks = list(res.scalars().all())
        if not blocks:
            raise ValueError(f"No audit blocks found in sequence range [{start_seq}, {end_seq}]")

        expected_seqs = list(range(start_seq, end_seq + 1))
        actual_seqs = [b.sequence_number for b in blocks]
        if actual_seqs != expected_seqs:
            raise ValueError(
                f"Incomplete audit range for sealing [{start_seq}, {end_seq}]: "
                f"expected {len(expected_seqs)} contiguous blocks, found {len(actual_seqs)}"
            )

        recomputed_hashes: list[str] = []
        for i, block in enumerate(blocks):
            if i == 0 and start_seq == 1 and block.prev_hash != GENESIS_PREV_HASH:
                raise ValueError(
                    f"Genesis block {block.sequence_number} has invalid prev_hash"
                )
            if i > 0 and block.prev_hash != blocks[i - 1].block_hash:
                raise ValueError(
                    f"Chain linkage break before sequence {block.sequence_number}"
                )
            recomputed = recompute_block_hash(block)
            if recomputed != block.block_hash:
                raise ValueError(
                    f"Block hash mismatch at sequence {block.sequence_number}; refusing to seal tampered block"
                )
            recomputed_hashes.append(recomputed)

        tree = MerkleTree(recomputed_hashes)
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

    def verify_epoch_seal(
        self,
        seal: MerkleEpochSeal,
        *,
        allow_legacy_v1: bool = False,
    ) -> bool:
        """Verify a MerkleEpochSeal signature (requires v2 bound tuple unless allow_legacy_v1=True)."""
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
            if not allow_legacy_v1:
                return False
            # Explicit opt-in fallback for legacy root-only v1 seals
            return self.rot.verify_bytes(
                seal.merkle_root.encode("utf-8"),
                sig_raw,
                fingerprint=seal.public_key_fingerprint,
            )
        except Exception:
            return False

    def verify_inclusion_proof(
        self,
        *,
        target_block: MerkleAuditBlock,
        blocks: list[MerkleAuditBlock],
        range_start: int,
        expected_end: int,
        seal: MerkleEpochSeal | None = None,
        prev_block_before_range: MerkleAuditBlock | None = None,
        require_prev_anchor: bool = False,
    ) -> InclusionProofResult:
        """Build and independently verify a Merkle inclusion proof for ``target_block``.

        Recomputes every block hash in ``[range_start, expected_end]``, validates
        complete ordered contiguous sequence numbers and unbroken ``prev_hash``
        linkage, constructs the Merkle tree strictly from recomputed hashes, and
        when an epoch seal covers the block, binds the computed root and proof
        against the cryptographically verified ``seal.merkle_root``.
        """
        errors: list[str] = []
        sealed = seal is not None
        seal_merkle_root = seal.merkle_root if seal is not None else None
        seal_dict: dict[str, Any] | None = (
            {
                "epoch_index": seal.epoch_index,
                "start_sequence": seal.start_sequence,
                "end_sequence": seal.end_sequence,
                "merkle_root": seal.merkle_root,
                "signature_base64": seal.signature_base64,
                "public_key_fingerprint": seal.public_key_fingerprint,
                "sealed_at": seal.sealed_at.isoformat() if seal.sealed_at is not None else None,
            }
            if seal is not None
            else None
        )

        # (a) Recompute block hashes for target_block AND every block in range
        recomputed_target_hash = recompute_block_hash(target_block)
        recomputed_hashes = [recompute_block_hash(b) for b in blocks]
        stored_hashes = [b.block_hash for b in blocks]

        block_hash_valid = (
            recomputed_target_hash == target_block.block_hash
            and bool(blocks)
            and all(rh == sh for rh, sh in zip(recomputed_hashes, stored_hashes, strict=True))
        )
        if recomputed_target_hash != target_block.block_hash:
            errors.append(
                f"Target block {target_block.sequence_number} hash mismatch: "
                f"recomputed {recomputed_target_hash}, stored {target_block.block_hash}"
            )
        for block, recomputed_hash in zip(blocks, recomputed_hashes, strict=True):
            if recomputed_hash != block.block_hash:
                errors.append(
                    f"Block {block.sequence_number} hash mismatch: "
                    f"recomputed {recomputed_hash}, stored {block.block_hash}"
                )

        # (b) Validate complete, ordered, contiguous range and prev_hash linkage
        range_valid = True
        if seal is not None:
            if range_start != seal.start_sequence or expected_end != seal.end_sequence:
                range_valid = False
                errors.append(
                    f"Range [{range_start}, {expected_end}] does not match seal range "
                    f"[{seal.start_sequence}, {seal.end_sequence}]"
                )
            if not (seal.start_sequence <= target_block.sequence_number <= seal.end_sequence):
                range_valid = False
                errors.append(
                    f"Target sequence {target_block.sequence_number} outside seal range "
                    f"[{seal.start_sequence}, {seal.end_sequence}]"
                )
            if seal.tenant_id != target_block.tenant_id:
                range_valid = False
                errors.append(
                    f"Seal tenant {seal.tenant_id} does not match target tenant {target_block.tenant_id}"
                )
            effective_start = seal.start_sequence
            effective_end = seal.end_sequence
        else:
            effective_start = range_start
            effective_end = expected_end

        if effective_start < 1 or effective_end < effective_start:
            range_valid = False
            errors.append(f"Invalid sequence range [{effective_start}, {effective_end}]")
            expected_seqs: list[int] = []
        else:
            expected_seqs = list(range(effective_start, effective_end + 1))

        actual_seqs = [b.sequence_number for b in blocks]
        if actual_seqs != expected_seqs:
            range_valid = False
            errors.append(
                f"Range sequence mismatch: expected contiguous {effective_start}..{effective_end} "
                f"({len(expected_seqs)} blocks), found {len(actual_seqs)} blocks"
            )

        if any(b.tenant_id != target_block.tenant_id for b in blocks):
            range_valid = False
            errors.append("Blocks contain mismatched tenant_id")

        target_indices = [
            i for i, b in enumerate(blocks) if b.sequence_number == target_block.sequence_number
        ]
        if len(target_indices) != 1:
            range_valid = False
            errors.append(
                f"Expected target sequence {target_block.sequence_number} once in range, "
                f"found {len(target_indices)}"
            )
        else:
            leaf_idx = target_indices[0]
            if (
                blocks[leaf_idx].block_hash != target_block.block_hash
                or recomputed_hashes[leaf_idx] != recomputed_target_hash
            ):
                block_hash_valid = False
                range_valid = False
                errors.append(
                    f"Target block {target_block.sequence_number} diverges from range entry"
                )

        if blocks:
            if effective_start == 1:
                if blocks[0].prev_hash != GENESIS_PREV_HASH:
                    range_valid = False
                    errors.append(
                        f"Genesis block {blocks[0].sequence_number} prev_hash does not match GENESIS_PREV_HASH"
                    )
            elif prev_block_before_range is not None:
                prev_recomputed = recompute_block_hash(prev_block_before_range)
                if (
                    prev_block_before_range.sequence_number != effective_start - 1
                    or prev_block_before_range.tenant_id != target_block.tenant_id
                    or prev_recomputed != prev_block_before_range.block_hash
                    or blocks[0].prev_hash != prev_block_before_range.block_hash
                ):
                    range_valid = False
                    errors.append(
                        f"Chain anchor break before sequence {effective_start}"
                    )
            elif require_prev_anchor:
                range_valid = False
                errors.append(
                    f"Missing predecessor block {effective_start - 1} for range starting at {effective_start}"
                )

            for i in range(1, len(blocks)):
                if blocks[i].prev_hash != blocks[i - 1].block_hash:
                    range_valid = False
                    errors.append(
                        f"Chain linkage break between sequence {blocks[i - 1].sequence_number} "
                        f"and {blocks[i].sequence_number}"
                    )
        else:
            range_valid = False

        # (c) Construct Merkle tree strictly from RECOMPUTED hashes
        if recomputed_hashes and target_indices:
            recomputed_tree = MerkleTree(recomputed_hashes)
            computed_merkle_root = recomputed_tree.root
            stored_merkle_root = MerkleTree(stored_hashes).root
            proof = recomputed_tree.get_proof(target_indices[0])
        else:
            computed_merkle_root = ""
            stored_merkle_root = ""
            proof = []

        # (d) Bind computed root & proof to signed Epoch Seal when sealed
        if seal is not None:
            root_matches_seal: bool | None = (
                bool(computed_merkle_root)
                and computed_merkle_root == seal.merkle_root
                and stored_merkle_root == seal.merkle_root
            )
            if not root_matches_seal:
                errors.append(
                    f"Merkle root mismatch against epoch seal #{seal.epoch_index}: "
                    f"computed {computed_merkle_root}, stored {stored_merkle_root}, "
                    f"sealed {seal.merkle_root}"
                )
            seal_verified: bool | None = self.verify_epoch_seal(seal)
            if not seal_verified:
                errors.append(
                    f"Epoch seal #{seal.epoch_index} Ed25519 signature verification failed"
                )
            inclusion_valid = (
                bool(target_indices)
                and bool(computed_merkle_root)
                and MerkleTree.verify_proof(recomputed_target_hash, proof, seal.merkle_root)
            )
            if not inclusion_valid:
                errors.append(
                    f"Merkle inclusion proof failed for sequence {target_block.sequence_number} "
                    f"against sealed root {seal.merkle_root}"
                )
            merkle_root_out = seal.merkle_root
            valid = (
                block_hash_valid
                and range_valid
                and inclusion_valid
                and bool(root_matches_seal)
                and bool(seal_verified)
            )
            reported_range_end = seal.end_sequence
        else:
            root_matches_seal = None
            seal_verified = None
            inclusion_valid = (
                bool(target_indices)
                and bool(computed_merkle_root)
                and MerkleTree.verify_proof(recomputed_target_hash, proof, computed_merkle_root)
            )
            if not inclusion_valid:
                errors.append(
                    f"Merkle inclusion proof failed for sequence {target_block.sequence_number}"
                )
            merkle_root_out = computed_merkle_root
            valid = block_hash_valid and range_valid and inclusion_valid
            reported_range_end = blocks[-1].sequence_number if blocks else expected_end

        return InclusionProofResult(
            sequence_number=target_block.sequence_number,
            epoch_index=seal.epoch_index if seal is not None else None,
            range_start=effective_start,
            range_end=reported_range_end,
            block_hash=target_block.block_hash,
            recomputed_block_hash=recomputed_target_hash,
            merkle_root=merkle_root_out,
            computed_merkle_root=computed_merkle_root,
            seal_merkle_root=seal_merkle_root,
            proof_path=proof,
            sealed=sealed,
            block_hash_valid=block_hash_valid,
            range_valid=range_valid,
            inclusion_valid=inclusion_valid,
            root_matches_seal=root_matches_seal,
            seal_verified=seal_verified,
            valid=valid,
            seal=seal_dict,
            errors=tuple(errors),
        )


# Global Merkle Audit Singleton
global_merkle_engine = MerkleAuditEngine()
