"""Additive SQLAlchemy persistence models for provenance, RoT epochs, and quorum signatures.

Tables are auto-created idempotently via :func:`ensure_provenance_tables` using
``checkfirst=True`` so existing Alembic/SQLite migration runners remain untouched.
"""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime, timezone
import sys
import threading
from typing import Any
import weakref

from sqlalchemy import (
    BigInteger,
    JSON,
    Boolean,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession
from sqlalchemy.orm import Mapped, Session, mapped_column

from sentinel.models.base import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class ProvenanceReceipt(Base):
    """Cryptographically signed evidentiary receipt for a finalized alert video clip."""

    __tablename__ = "provenance_receipts"
    __table_args__ = (
        Index("ix_provenance_receipts_tenant_alert", "tenant_id", "alert_id"),
        Index("ix_provenance_receipts_tenant_event", "tenant_id", "source_event_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    camera_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    alert_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    source_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    clip_path: Mapped[str] = mapped_column(String(512), nullable=False)
    clip_sha256: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    gop_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gop_merkle_root: Mapped[str] = mapped_column(String(64), nullable=False)
    sei_chain_head: Mapped[str] = mapped_column(String(64), nullable=False)
    sei_chain_valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    remux_mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default="lossless_annexb_copy"
    )
    gop_forensic_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    model_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    trt_hmac: Mapped[str | None] = mapped_column(String(64), nullable=True)
    calibration_version: Mapped[str] = mapped_column(String(64), nullable=False)
    epoch_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    public_key_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    signature_b64: Mapped[str] = mapped_column(Text, nullable=False)
    pq_signature_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    c2pa_manifest_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tsa_status: Mapped[str] = mapped_column(String(24), nullable=False, default="disabled")
    tsa_token_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    boot_uuid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    monotonic_pts_ns: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    wall_utc_ns: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    canonical_payload: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class RatchetEpochPublicKey(Base):
    """Immutable public-key ledger entry for a forward-secure RoT signing epoch."""

    __tablename__ = "ratchet_epoch_pubkeys"
    __table_args__ = (
        UniqueConstraint("vault_id", "epoch_id", name="uq_ratchet_epoch_vault_epoch"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    vault_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    epoch_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    backend_type: Mapped[str] = mapped_column(String(32), nullable=False)
    public_key_b64: Mapped[str] = mapped_column(Text, nullable=False)
    public_key_pem: Mapped[str] = mapped_column(Text, nullable=False)
    public_key_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    prev_epoch_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    sealed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class OwnerApprovalKey(Base):
    """Owner-registered Ed25519 or WebAuthn public key for dual-control quorum signing."""

    __tablename__ = "owner_approval_keys"
    __table_args__ = (
        Index("ix_owner_approval_keys_tenant_user", "tenant_id", "user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    key_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    algorithm: Mapped[str] = mapped_column(String(32), nullable=False, default="Ed25519")
    public_key_b64: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class DetachedApprovalSignature(Base):
    """Detached cryptographic proof and KeyVault MAC bound to a FootageChangeApproval row."""

    __tablename__ = "detached_approval_signatures"
    __table_args__ = (
        Index("ix_detached_approval_sig_req_user", "request_id", "approver_user_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    approval_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True, index=True)
    request_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    tenant_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    approver_user_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    decision: Mapped[str] = mapped_column(String(16), nullable=False, default="approve")
    canonical_digest_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    key_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    signature_scheme: Mapped[str] = mapped_column(String(32), nullable=False)
    client_signature_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    vault_epoch_id: Mapped[int] = mapped_column(Integer, nullable=False)
    vault_mac_hex: Mapped[str] = mapped_column(String(64), nullable=False)
    nonce: Mapped[str] = mapped_column(String(64), nullable=False)
    signed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )


class TenantKeyEpoch(Base):
    """Per-tenant HKDF salt epoch enabling O(1) cryptographic shredding on footage wipe."""

    __tablename__ = "tenant_key_epochs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key_version", name="uq_tenant_key_epoch_version"),
        Index("ix_tenant_key_epochs_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[int] = mapped_column(Integer, nullable=False, index=True)
    key_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    salt_hex: Mapped[str | None] = mapped_column(String(128), nullable=True)
    kek_fingerprint_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow
    )
    shredded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


PROVENANCE_MODELS = (
    ProvenanceReceipt,
    RatchetEpochPublicKey,
    OwnerApprovalKey,
    DetachedApprovalSignature,
    TenantKeyEpoch,
)

PROVENANCE_TABLES = [
    ProvenanceReceipt.__table__,
    RatchetEpochPublicKey.__table__,
    OwnerApprovalKey.__table__,
    DetachedApprovalSignature.__table__,
    TenantKeyEpoch.__table__,
]

_INIT_ENGINES_LOCK = threading.Lock()
_INITIALIZED_SYNC_ENGINES: weakref.WeakSet[Engine] = weakref.WeakSet()


def reset_provenance_table_cache() -> None:
    """Clear the per-engine ``ensure_provenance_tables`` cache."""
    with _INIT_ENGINES_LOCK:
        _INITIALIZED_SYNC_ENGINES.clear()


def _extract_sync_engine(handle: Any) -> Engine | None:
    if isinstance(handle, Engine):
        return handle
    if isinstance(handle, Connection):
        return handle.engine
    if isinstance(handle, AsyncEngine):
        return handle.sync_engine
    if isinstance(handle, AsyncConnection):
        return handle.sync_engine
    if isinstance(handle, AsyncSession):
        bind = getattr(handle, "bind", None)
        if isinstance(bind, AsyncEngine):
            return bind.sync_engine
        if isinstance(bind, AsyncConnection):
            return bind.sync_engine
        return None
    if isinstance(handle, Session):
        try:
            bind = handle.get_bind()
        except Exception:
            return None
        if isinstance(bind, Engine):
            return bind
        if isinstance(bind, Connection):
            return bind.engine
    return None


def _is_engine_initialized(eng: Engine | None) -> bool:
    if eng is None:
        return False
    with _INIT_ENGINES_LOCK:
        return eng in _INITIALIZED_SYNC_ENGINES


class _ImmediateResult:
    """Returned for synchronous engines/sessions while remaining awaitable in async code."""

    __slots__ = ()

    def __await__(self) -> Generator[None, None, bool]:
        if False:  # pragma: no cover
            yield None
        return True

    def __bool__(self) -> bool:
        return True


def _create_all_sync(sync_bind: Engine | Connection) -> None:
    eng = sync_bind.engine if isinstance(sync_bind, Connection) else sync_bind
    if _is_engine_initialized(eng):
        return
    Base.metadata.create_all(sync_bind, tables=PROVENANCE_TABLES, checkfirst=True)
    with _INIT_ENGINES_LOCK:
        _INITIALIZED_SYNC_ENGINES.add(eng)


async def _ensure_async_session(session: AsyncSession) -> bool:
    conn = await session.connection()
    await conn.run_sync(_create_all_sync)
    return True


async def _ensure_async_engine(engine: AsyncEngine) -> bool:
    async with engine.begin() as conn:
        await conn.run_sync(_create_all_sync)
    return True


async def _ensure_async_conn(conn: AsyncConnection) -> bool:
    await conn.run_sync(_create_all_sync)
    return True


def ensure_provenance_tables(
    session_or_engine: (
        AsyncSession
        | AsyncEngine
        | AsyncConnection
        | Session
        | Engine
        | Connection
    ),
) -> Any:
    """Idempotently create additive provenance tables (`checkfirst=True`).

    Accepts either async (`AsyncSession`, `AsyncEngine`, `AsyncConnection` — awaitable)
    or sync (`Session`, `Engine`, `Connection` — executes immediately and is also awaitable).
    """
    sync_eng = _extract_sync_engine(session_or_engine)
    if _is_engine_initialized(sync_eng):
        return _ImmediateResult()

    if isinstance(session_or_engine, AsyncSession):
        return _ensure_async_session(session_or_engine)
    if isinstance(session_or_engine, AsyncEngine):
        return _ensure_async_engine(session_or_engine)
    if isinstance(session_or_engine, AsyncConnection):
        return _ensure_async_conn(session_or_engine)
    if isinstance(session_or_engine, Session):
        bind = session_or_engine.connection()
        _create_all_sync(bind)
        return _ImmediateResult()
    if isinstance(session_or_engine, (Engine, Connection)):
        _create_all_sync(session_or_engine)
        return _ImmediateResult()
    raise TypeError(f"Unsupported database handle: {type(session_or_engine)!r}")


_models_pkg = sys.modules.get("sentinel.models")
if _models_pkg is not None:
    for _export_name, _export_val in (
        ("PROVENANCE_MODELS", PROVENANCE_MODELS),
        ("DetachedApprovalSignature", DetachedApprovalSignature),
        ("OwnerApprovalKey", OwnerApprovalKey),
        ("ProvenanceReceipt", ProvenanceReceipt),
        ("RatchetEpochPublicKey", RatchetEpochPublicKey),
        ("TenantKeyEpoch", TenantKeyEpoch),
    ):
        setattr(_models_pkg, _export_name, _export_val)
