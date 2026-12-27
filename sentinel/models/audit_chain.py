"""Cryptographic Merkle Audit Trail and Epoch Seal database models."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import DDL, DateTime, ForeignKey, Integer, JSON, String, Text, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.models.base import Base


class MerkleAuditBlock(Base):
    """Immutable hash-chained audit log record."""

    __tablename__ = "merkle_audit_blocks"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "sequence_number", name="uq_merkle_audit_tenant_sequence"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    block_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    action: Mapped[str] = mapped_column(String(100), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    timestamp_iso: Mapped[str] = mapped_column(String(40), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )


# The chain is append-only. These triggers make UPDATE and DELETE fail at the
# database layer so application bugs or compromised API code cannot rewrite
# history. Migration 011 (SQLite) and 017 (PostgreSQL) install them.
APPEND_ONLY_TRIGGERS = (
    """
    CREATE TRIGGER IF NOT EXISTS merkle_audit_blocks_no_update
    BEFORE UPDATE ON merkle_audit_blocks
    BEGIN
        SELECT RAISE(ABORT, 'merkle_audit_blocks is append-only');
    END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS merkle_audit_blocks_no_delete
    BEFORE DELETE ON merkle_audit_blocks
    BEGIN
        SELECT RAISE(ABORT, 'merkle_audit_blocks is append-only');
    END
    """,
)

APPEND_ONLY_TRIGGERS_PG = (
    """
    CREATE OR REPLACE FUNCTION merkle_audit_blocks_immutable()
    RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'merkle_audit_blocks is append-only';
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS merkle_audit_blocks_no_update ON merkle_audit_blocks",
    """
    CREATE TRIGGER merkle_audit_blocks_no_update
    BEFORE UPDATE ON merkle_audit_blocks
    FOR EACH ROW EXECUTE FUNCTION merkle_audit_blocks_immutable()
    """,
    "DROP TRIGGER IF EXISTS merkle_audit_blocks_no_delete ON merkle_audit_blocks",
    """
    CREATE TRIGGER merkle_audit_blocks_no_delete
    BEFORE DELETE ON merkle_audit_blocks
    FOR EACH ROW EXECUTE FUNCTION merkle_audit_blocks_immutable()
    """,
)

for _trigger_sql in APPEND_ONLY_TRIGGERS:
    event.listen(
        MerkleAuditBlock.__table__,
        "after_create",
        DDL(_trigger_sql).execute_if(dialect="sqlite"),
    )

for _pg_trigger_sql in APPEND_ONLY_TRIGGERS_PG:
    event.listen(
        MerkleAuditBlock.__table__,
        "after_create",
        DDL(_pg_trigger_sql).execute_if(dialect="postgresql"),
    )


class MerkleEpochSeal(Base):
    """Cryptographically signed Merkle root sealing a range of audit blocks."""

    __tablename__ = "merkle_epoch_seals"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "epoch_index", name="uq_merkle_epoch_seals_tenant_epoch"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tenants.id"), nullable=False, index=True
    )
    epoch_index: Mapped[int] = mapped_column(Integer, nullable=False)
    start_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    end_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    merkle_root: Mapped[str] = mapped_column(String(64), nullable=False)
    signature_base64: Mapped[str] = mapped_column(Text, nullable=False)
    public_key_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    sealed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), nullable=False
    )
