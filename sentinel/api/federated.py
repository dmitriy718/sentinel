"""Federated DP calibration API endpoints (F4.15) with transactional DB accounting."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import math
import secrets
from typing import Any
import weakref

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner,
    require_owner_or_admin,
)
from sentinel.federated.dp_fedavg import (
    DPFedAvgCoordinator,
    NonceMismatchError,
    SiteAuthenticationError,
    SiteGradientUpdate,
    canonical_ed25519_public_key_pem,
    canonicalize_delta,
    ed25519_public_key_fingerprint,
    verify_site_update_signature,
)
from sentinel.models.fleet import (
    DPFederatedRound,
    DPFederatedRoundParticipant,
    DPPrivacyAccountant,
    FederatedSiteKey,
)
from sentinel.models.user import User
from sentinel.patterns import catalog

router = APIRouter(prefix="/api/federated", tags=["federated"])

DEFAULT_CLIP_NORM = 1.0
DEFAULT_NOISE_MULTIPLIER = 1.2
DEFAULT_DELTA_TARGET = 1e-5
DEFAULT_MAX_EPSILON_BUDGET = 10.0
DEFAULT_MIN_QUORUM = 3
MAX_TRACKED_USED_NONCES = 256
_BUDGET_EPS_TOLERANCE = 1e-9
_MAX_DELTA_KEYS = 64


def _ceil_epsilon(value: float) -> float:
    """Round epsilon UP to 6 decimals so DP accounting never under-counts spend."""
    return math.ceil(float(value) * 1e6) / 1e6


def _floor_remaining_epsilon(max_budget: float, cumulative: float) -> float:
    """Round remaining budget DOWN to 6 decimals so budget headroom is never overstated."""
    return math.floor(max(0.0, float(max_budget) - float(cumulative)) * 1e6) / 1e6

# Per-engine coroutine lock used strictly to serialize SQLite local connections
# (e.g. in-memory StaticPool or same-process WAL writers). Holds ZERO privacy
# budget state; authoritative state lives exclusively in ``dp_privacy_accountants``.
_sqlite_engine_locks: weakref.WeakKeyDictionary[Any, asyncio.Lock] = weakref.WeakKeyDictionary()


def _get_sqlite_lock(bind: Any) -> asyncio.Lock:
    lock = _sqlite_engine_locks.get(bind)
    if lock is None:
        lock = asyncio.Lock()
        _sqlite_engine_locks[bind] = lock
    return lock


def _dialect_name(session: AsyncSession) -> str:
    bind = session.bind
    if bind is None:
        return "sqlite"
    return str(bind.dialect.name)


def _parse_used_nonces(raw_json: str | None) -> list[str]:
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
    except (TypeError, json.JSONDecodeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed if isinstance(item, str) and item]


def _sql_timestamp(dialect_name: str) -> datetime | str:
    now = datetime.now(timezone.utc)
    if dialect_name == "postgresql":
        return now
    return now.isoformat()


async def _ensure_accountant_row(session: AsyncSession, tenant_id: int) -> None:
    """Idempotently ensure a ``DPPrivacyAccountant`` row exists for ``tenant_id``."""
    existing = (
        await session.execute(
            select(DPPrivacyAccountant.id).where(DPPrivacyAccountant.tenant_id == tenant_id)
        )
    ).scalar_one_or_none()
    if existing is not None:
        return

    hist_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(DPFederatedRound.epsilon_spent), 0.0),
                func.count(DPFederatedRound.id),
                func.coalesce(func.min(DPFederatedRound.delta_target), DEFAULT_DELTA_TARGET),
            ).where(DPFederatedRound.tenant_id == tenant_id)
        )
    ).one()
    hist_eps = float(hist_row[0] or 0.0)
    hist_count = int(hist_row[1] or 0)
    hist_delta = float(hist_row[2] or DEFAULT_DELTA_TARGET)

    dialect = _dialect_name(session)
    params = {
        "tenant_id": int(tenant_id),
        "max_epsilon_budget": DEFAULT_MAX_EPSILON_BUDGET,
        "cumulative_epsilon": hist_eps,
        "delta_target": hist_delta,
        "round_counter": hist_count,
        "active_round_nonce": secrets.token_hex(16),
        "used_nonces_json": "[]",
        "updated_at": _sql_timestamp(dialect),
    }
    if dialect == "postgresql":
        await session.execute(
            text(
                "INSERT INTO dp_privacy_accountants "
                "(tenant_id, max_epsilon_budget, cumulative_epsilon, delta_target, "
                "round_counter, active_round_nonce, used_nonces_json, updated_at) "
                "VALUES (:tenant_id, :max_epsilon_budget, :cumulative_epsilon, :delta_target, "
                ":round_counter, :active_round_nonce, :used_nonces_json, :updated_at) "
                "ON CONFLICT (tenant_id) DO NOTHING"
            ),
            params,
        )
    else:
        await session.execute(
            text(
                "INSERT OR IGNORE INTO dp_privacy_accountants "
                "(tenant_id, max_epsilon_budget, cumulative_epsilon, delta_target, "
                "round_counter, active_round_nonce, used_nonces_json, updated_at) "
                "VALUES (:tenant_id, :max_epsilon_budget, :cumulative_epsilon, :delta_target, "
                ":round_counter, :active_round_nonce, :used_nonces_json, :updated_at)"
            ),
            params,
        )


async def _load_accountant(
    session: AsyncSession,
    tenant_id: int,
    *,
    for_update: bool = False,
) -> DPPrivacyAccountant:
    await _ensure_accountant_row(session, tenant_id)
    stmt = select(DPPrivacyAccountant).where(DPPrivacyAccountant.tenant_id == tenant_id)
    if for_update and _dialect_name(session) == "postgresql":
        stmt = stmt.with_for_update()
    acct = (await session.execute(stmt)).scalar_one()
    return acct


class SiteKeyEnrollIn(BaseModel):
    site_id: str = Field(..., min_length=1, max_length=128)
    public_key_pem: str = Field(..., min_length=32, max_length=4096)


class RoundChallengeRequest(BaseModel):
    rotate: bool = True


class SiteUpdateIn(BaseModel):
    site_id: str = Field(..., min_length=1, max_length=128)
    delta: dict[str, float]
    signature_b64: str | None = Field(default=None, max_length=512)
    round_nonce: str | None = Field(default=None, max_length=64)

    @field_validator("delta")
    @classmethod
    def validate_delta_keys(cls, value: dict[str, float]) -> dict[str, float]:
        if len(value) > _MAX_DELTA_KEYS:
            raise ValueError(f"delta must contain at most {_MAX_DELTA_KEYS} keys")
        return value


class FederatedRoundCreate(BaseModel):
    pattern: str = Field(..., min_length=1, max_length=64)
    model_id: str = Field(catalog.MODEL_ID, max_length=64)
    scorer_version: str = Field(catalog.SCORER_VERSION, max_length=64)
    round_nonce: str | None = Field(default=None, max_length=64)
    updates: list[SiteUpdateIn] = Field(..., min_length=1, max_length=128)


@router.post("/sites", status_code=status.HTTP_201_CREATED)
async def enroll_federated_site(
    body: SiteKeyEnrollIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner(user)
    site_id = body.site_id.strip()
    if not site_id:
        raise HTTPException(status_code=422, detail="site_id must not be blank")

    try:
        canonical_pem = canonical_ed25519_public_key_pem(body.public_key_pem)
        fingerprint = ed25519_public_key_fingerprint(canonical_pem)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    existing = (
        await session.execute(
            select(FederatedSiteKey).where(
                FederatedSiteKey.tenant_id == user.tenant_id,
                FederatedSiteKey.site_id == site_id,
            )
        )
    ).scalar_one_or_none()

    if existing is not None:
        existing.public_key_pem = canonical_pem
        existing.fingerprint = fingerprint
        existing.is_active = True
        existing.revoked_at = None
        existing.enrolled_by_user_id = user.id
        row = existing
    else:
        row = FederatedSiteKey(
            tenant_id=user.tenant_id,
            site_id=site_id,
            public_key_pem=canonical_pem,
            fingerprint=fingerprint,
            is_active=True,
            enrolled_by_user_id=user.id,
        )
        session.add(row)

    await session.commit()
    await session.refresh(row)
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "site_id": row.site_id,
        "fingerprint": row.fingerprint,
        "is_active": row.is_active,
        "enrolled_by_user_id": row.enrolled_by_user_id,
        "created_at": row.created_at.isoformat(),
    }


@router.get("/sites")
async def list_federated_sites(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner_or_admin(user)
    rows = (
        await session.execute(
            select(FederatedSiteKey)
            .where(
                FederatedSiteKey.tenant_id == user.tenant_id,
                FederatedSiteKey.is_active.is_(True),
            )
            .order_by(FederatedSiteKey.site_id.asc())
        )
    ).scalars().all()
    return {
        "sites": [
            {
                "id": r.id,
                "site_id": r.site_id,
                "fingerprint": r.fingerprint,
                "is_active": r.is_active,
                "enrolled_by_user_id": r.enrolled_by_user_id,
                "created_at": r.created_at.isoformat(),
            }
            for r in rows
        ]
    }


@router.delete("/sites/{site_id}")
async def revoke_federated_site(
    site_id: str,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner(user)
    row = (
        await session.execute(
            select(FederatedSiteKey).where(
                FederatedSiteKey.tenant_id == user.tenant_id,
                FederatedSiteKey.site_id == site_id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Federated site {site_id!r} not found")

    now = datetime.now(timezone.utc)
    row.is_active = False
    row.revoked_at = now
    await session.commit()
    return {
        "site_id": row.site_id,
        "is_active": False,
        "revoked_at": now.isoformat(),
    }


@router.post("/rounds/challenge")
async def issue_round_challenge(
    body: RoundChallengeRequest | None = None,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner(user)
    tenant_id = int(user.tenant_id)
    rotate = True if body is None else bool(body.rotate)

    if session.in_transaction():
        await session.commit()

    dialect = _dialect_name(session)

    async def _run() -> dict[str, Any]:
        async with session.begin():
            acct = await _load_accountant(session, tenant_id, for_update=True)
            if rotate:
                acct.active_round_nonce = secrets.token_hex(16)
                acct.updated_at = datetime.now(timezone.utc)
            return {
                "tenant_id": tenant_id,
                "active_round_nonce": acct.active_round_nonce,
                "cumulative_epsilon": _ceil_epsilon(float(acct.cumulative_epsilon)),
                "remaining_epsilon": _floor_remaining_epsilon(
                    float(acct.max_epsilon_budget), float(acct.cumulative_epsilon)
                ),
                "max_epsilon_budget": round(float(acct.max_epsilon_budget), 6),
                "delta_target": float(acct.delta_target),
                "round_counter": int(acct.round_counter),
            }

    if dialect == "sqlite" and session.bind is not None:
        async with _get_sqlite_lock(session.bind):
            return await _run()
    return await _run()


@router.get("/status")
async def get_federated_status(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner_or_admin(user)
    tenant_id = int(user.tenant_id)
    acct = await _load_accountant(session, tenant_id, for_update=False)
    await session.commit()

    enrolled_count = (
        await session.execute(
            select(func.count(FederatedSiteKey.id)).where(
                FederatedSiteKey.tenant_id == tenant_id,
                FederatedSiteKey.is_active.is_(True),
            )
        )
    ).scalar_one()

    return {
        "tenant_id": tenant_id,
        "cumulative_epsilon": _ceil_epsilon(float(acct.cumulative_epsilon)),
        "remaining_epsilon": _floor_remaining_epsilon(
            float(acct.max_epsilon_budget), float(acct.cumulative_epsilon)
        ),
        "max_epsilon_budget": round(float(acct.max_epsilon_budget), 6),
        "delta_target": float(acct.delta_target),
        "round_counter": int(acct.round_counter),
        "active_round_nonce": acct.active_round_nonce,
        "enrolled_sites_count": int(enrolled_count),
        "min_quorum": DEFAULT_MIN_QUORUM,
        "clip_norm": DEFAULT_CLIP_NORM,
        "noise_multiplier": DEFAULT_NOISE_MULTIPLIER,
        "accounting_mechanism": "gaussian_basic_composition",
    }


def _prepare_updates_or_raise(
    body: FederatedRoundCreate,
) -> tuple[list[SiteGradientUpdate], str]:
    """Validate structural quorum invariants before entering DB write transaction."""
    seen_sites: set[str] = set()
    prepared: list[SiteGradientUpdate] = []
    nonces: set[str] = set()

    for item in body.updates:
        site_id = item.site_id.strip()
        if not site_id:
            raise HTTPException(status_code=422, detail="Empty site_id in federated quorum")
        if site_id in seen_sites:
            raise HTTPException(
                status_code=422,
                detail=f"Duplicate site_id in federated quorum: {site_id!r}",
            )
        seen_sites.add(site_id)

        try:
            canonicalize_delta(item.delta)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        resolved_nonce = (
            item.round_nonce.strip()
            if item.round_nonce is not None
            else (body.round_nonce.strip() if body.round_nonce is not None else "")
        )
        if (
            item.round_nonce is not None
            and body.round_nonce is not None
            and item.round_nonce.strip() != body.round_nonce.strip()
        ):
            raise HTTPException(
                status_code=422,
                detail=f"Conflicting round_nonce for site {site_id!r}",
            )
        if resolved_nonce:
            nonces.add(resolved_nonce)

        prepared.append(
            SiteGradientUpdate(
                site_id=site_id,
                delta=item.delta,
                signature_b64=item.signature_b64.strip() if item.signature_b64 else None,
                round_nonce=resolved_nonce or None,
                model_id=body.model_id,
                scorer_version=body.scorer_version,
            )
        )

    if len(prepared) < DEFAULT_MIN_QUORUM:
        raise HTTPException(
            status_code=422,
            detail=f"Federated round requires quorum >= {DEFAULT_MIN_QUORUM} sites (got {len(prepared)})",
        )

    for u in prepared:
        if not u.signature_b64:
            raise HTTPException(
                status_code=401,
                detail=f"Missing Ed25519 signature for site {u.site_id!r}",
            )
        if not u.round_nonce:
            raise HTTPException(
                status_code=401,
                detail=f"Missing round_nonce for site {u.site_id!r}",
            )

    if len(nonces) != 1:
        raise HTTPException(
            status_code=422,
            detail="All site updates in a federated round must bind to the same round_nonce",
        )

    return prepared, next(iter(nonces))


@router.post("/rounds", status_code=status.HTTP_201_CREATED)
async def create_federated_round(
    body: FederatedRoundCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner(user)
    tenant_id = int(user.tenant_id)
    prepared_updates, submitted_nonce = _prepare_updates_or_raise(body)

    if session.in_transaction():
        await session.commit()

    dialect = _dialect_name(session)

    async def _admit_round_txn() -> dict[str, Any]:
        async with session.begin():
            acct = await _load_accountant(session, tenant_id, for_update=True)

            active_rows = (
                await session.execute(
                    select(FederatedSiteKey).where(
                        FederatedSiteKey.tenant_id == tenant_id,
                        FederatedSiteKey.is_active.is_(True),
                    )
                )
            ).scalars().all()
            active_keys = {r.site_id: r.public_key_pem for r in active_rows}

            # Verify site enrollment & Ed25519 signature against each update's bound nonce first
            # so unsigned/forged/revoked/unknown sites always fail closed with 401 and zero debit.
            for u in prepared_updates:
                pub_pem = active_keys.get(u.site_id)
                if not pub_pem:
                    raise HTTPException(
                        status_code=401,
                        detail=f"Site {u.site_id!r} is not enrolled or has been revoked",
                    )
                if not u.signature_b64 or not verify_site_update_signature(
                    pub_pem,
                    signature_b64=u.signature_b64,
                    tenant_id=tenant_id,
                    round_nonce=submitted_nonce,
                    pattern=body.pattern,
                    model_id=body.model_id,
                    scorer_version=body.scorer_version,
                    site_id=u.site_id,
                    delta=u.delta,
                ):
                    raise HTTPException(
                        status_code=401,
                        detail=f"Invalid Ed25519 signature for site {u.site_id!r}",
                    )

            coord = DPFedAvgCoordinator(
                clip_norm=DEFAULT_CLIP_NORM,
                noise_multiplier=DEFAULT_NOISE_MULTIPLIER,
                delta_target=float(acct.delta_target),
                max_epsilon_budget=float(acct.max_epsilon_budget),
                min_quorum=DEFAULT_MIN_QUORUM,
                initial_cumulative_epsilon=float(acct.cumulative_epsilon),
            )
            round_eps = _ceil_epsilon(coord.round_epsilon())

            if float(acct.cumulative_epsilon) + round_eps > float(acct.max_epsilon_budget) + _BUDGET_EPS_TOLERANCE:
                raise HTTPException(
                    status_code=429,
                    detail=(
                        f"Privacy budget exhausted ({acct.cumulative_epsilon:.3f} + "
                        f"{round_eps:.3f} > {acct.max_epsilon_budget:.3f})"
                    ),
                )

            used_nonces = _parse_used_nonces(acct.used_nonces_json)
            if submitted_nonce in used_nonces:
                raise HTTPException(
                    status_code=409,
                    detail="Round nonce has already been used (replay rejected)",
                )
            if submitted_nonce != acct.active_round_nonce:
                raise HTTPException(
                    status_code=409,
                    detail="Round nonce does not match active round challenge",
                )

            try:
                res = coord.aggregate_round(
                    pattern=body.pattern,
                    model_id=body.model_id,
                    scorer_version=body.scorer_version,
                    updates=prepared_updates,
                    tenant_id=tenant_id,
                    expected_round_nonce=acct.active_round_nonce,
                    enrolled_site_keys=active_keys,
                )
            except NonceMismatchError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except SiteAuthenticationError as exc:
                raise HTTPException(status_code=401, detail=str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            except RuntimeError as exc:
                raise HTTPException(status_code=429, detail=str(exc)) from exc

            prev_cumulative = float(acct.cumulative_epsilon)
            prev_round_counter = int(acct.round_counter)
            max_budget = round(float(acct.max_epsilon_budget), 6)

            next_nonce = secrets.token_hex(16)
            next_used_nonces = (used_nonces + [submitted_nonce])[-MAX_TRACKED_USED_NONCES:]
            now = datetime.now(timezone.utc)

            # Atomic conditional debit + nonce rotation prevents double-spend under concurrency.
            upd_result = await session.execute(
                update(DPPrivacyAccountant)
                .where(
                    DPPrivacyAccountant.tenant_id == tenant_id,
                    DPPrivacyAccountant.active_round_nonce == submitted_nonce,
                    (DPPrivacyAccountant.cumulative_epsilon + round_eps)
                    <= (DPPrivacyAccountant.max_epsilon_budget + _BUDGET_EPS_TOLERANCE),
                )
                .values(
                    cumulative_epsilon=DPPrivacyAccountant.cumulative_epsilon + round_eps,
                    round_counter=DPPrivacyAccountant.round_counter + 1,
                    active_round_nonce=next_nonce,
                    used_nonces_json=json.dumps(next_used_nonces),
                    updated_at=now,
                )
            )
            if upd_result.rowcount != 1:
                fresh = (
                    await session.execute(
                        select(DPPrivacyAccountant)
                        .where(DPPrivacyAccountant.tenant_id == tenant_id)
                        .execution_options(populate_existing=True)
                    )
                ).scalar_one()
                if float(fresh.cumulative_epsilon) + round_eps > float(fresh.max_epsilon_budget) + _BUDGET_EPS_TOLERANCE:
                    raise HTTPException(
                        status_code=429,
                        detail="Privacy budget exhausted under concurrent round submission",
                    )
                raise HTTPException(
                    status_code=409,
                    detail="Round nonce was already consumed by a concurrent request",
                )

            row = DPFederatedRound(
                tenant_id=tenant_id,
                model_id=res.model_id,
                scorer_version=res.scorer_version,
                pattern=res.pattern,
                quorum_count=res.quorum_count,
                epsilon_spent=round_eps,
                delta_target=res.delta_target,
                aggregated_payload_json=res.aggregated_delta,
            )
            session.add(row)
            await session.flush()

            for u in prepared_updates:
                session.add(
                    DPFederatedRoundParticipant(
                        round_id=row.id,
                        tenant_id=tenant_id,
                        site_id=u.site_id,
                        signature_b64=u.signature_b64 or "",
                        round_nonce=submitted_nonce,
                    )
                )

            new_cumulative = _ceil_epsilon(prev_cumulative + round_eps)
            new_round_counter = prev_round_counter + 1
            return {
                "id": row.id,
                "pattern": row.pattern,
                "model_id": row.model_id,
                "scorer_version": row.scorer_version,
                "quorum_count": row.quorum_count,
                "participants": sorted(u.site_id for u in prepared_updates),
                "epsilon_spent": row.epsilon_spent,
                "cumulative_epsilon": new_cumulative,
                "remaining_epsilon": _floor_remaining_epsilon(max_budget, new_cumulative),
                "max_epsilon_budget": max_budget,
                "delta_target": row.delta_target,
                "round_counter": new_round_counter,
                "next_round_nonce": next_nonce,
                "accounting": res.accounting,
                "aggregated_delta": row.aggregated_payload_json,
            }

    async def _run_with_retry() -> dict[str, Any]:
        for attempt in range(5):
            try:
                return await _admit_round_txn()
            except OperationalError as exc:
                msg = str(exc).lower()
                if ("locked" in msg or "busy" in msg) and attempt < 4:
                    await asyncio.sleep(0.02 * (attempt + 1))
                    continue
                raise HTTPException(
                    status_code=409,
                    detail="Concurrent federated privacy accountant contention",
                ) from exc
            except IntegrityError as exc:
                raise HTTPException(
                    status_code=409,
                    detail="Duplicate federated participant or round conflict",
                ) from exc
        raise HTTPException(status_code=409, detail="Concurrent federated round conflict")

    if dialect == "sqlite" and session.bind is not None:
        async with _get_sqlite_lock(session.bind):
            return await _run_with_retry()
    return await _run_with_retry()


@router.get("/rounds")
async def list_federated_rounds(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
) -> dict[str, Any]:
    require_owner_or_admin(user)
    tenant_id = int(user.tenant_id)
    acct = await _load_accountant(session, tenant_id, for_update=False)
    await session.commit()

    rows = (
        await session.execute(
            select(DPFederatedRound)
            .where(DPFederatedRound.tenant_id == tenant_id)
            .order_by(DPFederatedRound.id.desc())
            .limit(50)
        )
    ).scalars().all()
    return {
        "cumulative_epsilon": _ceil_epsilon(float(acct.cumulative_epsilon)),
        "remaining_epsilon": _floor_remaining_epsilon(
            float(acct.max_epsilon_budget), float(acct.cumulative_epsilon)
        ),
        "max_epsilon_budget": round(float(acct.max_epsilon_budget), 6),
        "active_round_nonce": acct.active_round_nonce,
        "rounds": [
            {
                "id": r.id,
                "pattern": r.pattern,
                "model_id": r.model_id,
                "scorer_version": r.scorer_version,
                "quorum_count": r.quorum_count,
                "epsilon_spent": r.epsilon_spent,
                "delta_target": r.delta_target,
                "aggregated_delta": r.aggregated_payload_json,
            }
            for r in rows
        ],
    }
