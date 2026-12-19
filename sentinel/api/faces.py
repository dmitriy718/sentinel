"""Face recognition API: onboarding, release roster, identities, sightings.

Privacy rules (panel-approved):

* Names, thumbnails and identity lists are visible to owners and admins only.
  Sightings (where and when someone was seen) are owner-only. Every such read
  is audited.
* Expanding biometric processing (a camera re-enabled or reclassified to a
  consented/employee audience, or automatic enrollment turned on) goes through
  dual control: a second owner, or for a single owner an admin approval or a
  24-hour cooling-off and re-confirmation. Turning things off is immediate.
* Automatically enrolled identities are *provisional*: not renamable and
  expiring after 7 days until linked to a signed release on the roster.
* The API never decrypts embeddings except to derive a consented
  do-not-re-enroll template at erasure time; it decrypts face images only to
  serve them to authorised users.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.capabilities import face_models_provisioned
from sentinel.compliance.gate import AUDIENCES, ONBOARDING_ACTIVE, GateDecision, evaluate_camera_gate
from sentinel.compliance.jurisdictions import (
    COUNSEL_STATUS_REVIEWED,
    RULES,
    RULES_VERSION,
    normalize_country,
    resolve_rules,
)
from sentinel.compliance.policy import BIOMETRIC_POLICY_TEXT, BIOMETRIC_POLICY_VERSION, current_policy_hash
from sentinel.config import load_config
from sentinel.faces import crypto
from sentinel.faces.gallery import (
    EMBEDDING_MODEL,
    bump_gallery_version,
    decrypt_embedding,
    encrypt_embedding,
    encrypt_suppression,
    gallery_version_key,
)
from sentinel.faces.gates import (
    AUTO_ENROLL_ATTESTATION_TEXT,
    AUTO_ENROLL_ATTESTATION_VERSION,
    auto_enroll_decision,
    gate_input_for,
)
from sentinel.faces.matching import (
    AUTO_ENROLL_MAX_YAW,
    AUTO_ENROLL_MIN_IOD,
    AUTO_ENROLL_MIN_SCORE,
    MAX_SAMPLES_PER_IDENTITY,
    RECOGNIZED,
    l2n,
)
from sentinel.faces.media import FaceMediaError, read_media
from sentinel.faces.migration import GalleryMigrationError, GalleryModelMigration
from sentinel.faces.model_manifest import (
    DEFAULT_ENCRYPTION_VERSION,
    PAD_MODEL,
    FaceModelError,
    get_embedding_model_spec,
)
from sentinel.faces.pad import (
    LabeledPADSample,
    evaluate_labeled_pad_dataset,
    get_pad_operational_telemetry,
    pad_telemetry_key,
    parse_pad_telemetry_snapshot,
)
from sentinel.faces.persist import erase_identity, linked_expiry, utcnow
from sentinel.storage.cleanup_outbox import (
    enqueue_cleanup_items,
    process_cleanup_outbox,
)
from sentinel.footage.changes import (
    ACTIONS,
    OPEN_STATUSES,
    WIDENING_AUDIENCES,
    change_request_response,
    create_change_request,
    serialize_change_request,
)
from sentinel.footage.inline import run_inline_if_ready
from sentinel.models.camera import Camera
from sentinel.models.face import (
    FaceRecognitionLog,
    FaceRelease,
    FaceSettings,
    FaceSuppressionTemplate,
    KnownFace,
    KnownFaceSample,
    Site,
)
from sentinel.models.footage_change import FootageChangeRequest
from sentinel.models.user import User
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.utils.audit import log_audit
from sentinel.utils.tenant_scope import (
    TenantContext,
    assert_tenant_match,
    get_tenant_entity,
    tenant_select,
)

router = APIRouter(prefix="/api/faces", tags=["faces"])

WATCHLIST_THRESHOLD = 0.50
AUTO_ENROLL_MIN_IOD_FLOOR = 24.0
AUTO_ENROLL_MIN_IOD_CEIL = 80.0
AUTO_ENROLL_MAX_YAW_FLOOR = 10.0
AUTO_ENROLL_MAX_YAW_CEIL = 25.0
AUTO_ENROLL_MIN_SCORE_FLOOR = 0.80
AUTO_ENROLL_MIN_SCORE_CEIL = 0.98
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
FACE_ACTIONS = tuple(a for a in ACTIONS if a.startswith("faces."))


# ── helpers ─────────────────────────────────────────────────────────────


def _owner(user: User) -> User:
    if user.role != "owner" or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only tenant owners can do this")
    return user


def _owner_or_admin(user: User) -> User:
    if user.role not in {"owner", "admin"} or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Owner or admin access required")
    return user


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


def _finite_opt_float(value: float | None) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) else None


def _finite_or_default(value: float | None, default: float) -> float:
    parsed = _finite_opt_float(value)
    return parsed if parsed is not None else default


def _naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


async def _settings(session: AsyncSession, tenant_id: int, *, create: bool = False) -> FaceSettings | None:
    settings = await session.get(FaceSettings, tenant_id)
    if settings is None and create:
        settings = FaceSettings(tenant_id=tenant_id)
        session.add(settings)
        await session.flush()
    return settings


async def _tenant_site(session: AsyncSession, tenant_id: int) -> Site | None:
    return (
        await session.execute(tenant_select(Site, tenant_id).order_by(Site.id))
    ).scalars().first()


def _gate_out(gate: GateDecision) -> dict:
    return {
        "open": gate.open,
        "reason_code": gate.reason_code,
        "reason": gate.reason_text,
        "hint": gate.unlock_hint,
        "rules_version": gate.rules_version,
        "matched_rule_keys": list(gate.matched_rule_keys),
        "evaluated_at": gate.evaluated_at,
        "decision_trace": [step.to_dict() for step in gate.decision_trace],
    }


def _gate_trace_summary(gate: GateDecision) -> dict:
    return {
        "open": gate.open,
        "reason_code": gate.reason_code,
        "rules_version": gate.rules_version,
        "matched_rule_keys": list(gate.matched_rule_keys),
        "evaluated_at": gate.evaluated_at,
        "steps": [
            {"check": s.check, "passed": s.passed, "reason_code": s.reason_code}
            for s in gate.decision_trace
        ],
    }


async def _evaluate_tenant_camera_gates(
    session: AsyncSession,
    tenant_id: int,
    *,
    settings: FaceSettings | None,
    faces_enabled: bool,
    cameras: list[Camera] | None = None,
) -> list[tuple[Camera, Site | None, GateDecision]]:
    if cameras is None:
        cameras = (
            await session.execute(
                tenant_select(Camera, tenant_id, Camera.deleted_at.is_(None)).order_by(Camera.id)
            )
        ).scalars().all()
    sites = {
        s.id: s
        for s in (
            await session.execute(tenant_select(Site, tenant_id))
        ).scalars().all()
    }
    evaluated: list[tuple[Camera, Site | None, GateDecision]] = []
    for camera in cameras:
        cam_site = sites.get(camera.site_id) if camera.site_id else None
        gate = evaluate_camera_gate(
            gate_input_for(camera, settings, cam_site, faces_enabled=faces_enabled)
        )
        evaluated.append((camera, cam_site, gate))
    return evaluated


async def _chain(session: AsyncSession, tenant_id: int, action: str, actor_id: int, **payload) -> None:
    await global_merkle_engine.append_block(
        session, tenant_id=tenant_id, action=action, payload=payload, actor_id=actor_id, commit=False
    )


async def _sync_gallery(session: AsyncSession, tenant_id: int) -> None:
    """Commit, then tell the faces service the gallery changed."""
    version = await bump_gallery_version(session, tenant_id)
    await session.commit()
    try:
        import redis.asyncio as redis_async  # noqa: PLC0415

        client = redis_async.Redis.from_url(load_config().redis.url, socket_timeout=2, socket_connect_timeout=2)
        try:
            await client.set(gallery_version_key(tenant_id), version)
        finally:
            await client.aclose()
    except Exception:
        pass  # the faces service also reads the DB version on its next poll


# ── status ──────────────────────────────────────────────────────────────


@router.get("/status")
async def face_status(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    """Readiness of face recognition for this tenant (no personal data)."""
    import redis.asyncio as redis_async  # noqa: PLC0415

    from sentinel.faces.service import HEARTBEAT_KEY, read_heartbeat  # noqa: PLC0415

    config = load_config()
    beat = None
    client = redis_async.Redis.from_url(config.redis.url, socket_timeout=2, socket_connect_timeout=2)
    try:
        beat = read_heartbeat(await client.get(HEARTBEAT_KEY))
    except Exception:
        beat = None
    finally:
        try:
            await client.aclose()
        except Exception:
            pass
    settings = await _settings(session, user.tenant_id)
    evaluated_cameras = await _evaluate_tenant_camera_gates(
        session, user.tenant_id, settings=settings, faces_enabled=config.faces.enabled
    )
    models_ready = face_models_provisioned(config)
    recognized_threshold = _finite_or_default(
        settings.recognized_threshold if settings is not None else None, RECOGNIZED
    )
    watchlist_threshold = _finite_or_default(
        settings.watchlist_threshold if settings is not None else None, WATCHLIST_THRESHOLD
    )
    migration_status = await GalleryModelMigration.get_status(session, user.tenant_id)
    return {
        "enabled": config.faces.enabled,
        "models_ready": models_ready,
        "service": (beat or {}).get("state", "not_reporting"),
        "ready": bool(config.faces.enabled and models_ready and beat and beat.get("state") == "ready"),
        "embedding_model": migration_status.active_model,
        "embedding_dim": migration_status.active_dim,
        "model_migration": migration_status.to_public_summary(),
        "rules_version": RULES_VERSION,
        "thresholds": {
            "recognized": recognized_threshold,
            "watchlist": watchlist_threshold,
            "auto_enroll_min_iod": _finite_or_default(
                settings.auto_enroll_min_iod if settings is not None else None, AUTO_ENROLL_MIN_IOD
            ),
            "auto_enroll_max_yaw": _finite_or_default(
                settings.auto_enroll_max_yaw if settings is not None else None, AUTO_ENROLL_MAX_YAW
            ),
            "auto_enroll_min_score": _finite_or_default(
                settings.auto_enroll_min_score if settings is not None else None, AUTO_ENROLL_MIN_SCORE
            ),
            "source": "unmeasured",
            "note": "Similarity is not a probability.",
        },
        "onboarding_state": settings.onboarding_state if settings else "not_started",
        "auto_enroll": bool(settings and settings.auto_enroll_consented),
        "cameras": [
            {
                "camera_id": cam.id,
                "audience": cam.audience,
                "face_recognition_enabled": bool(cam.face_recognition_enabled),
                "gate": _gate_out(gate),
            }
            for cam, _cam_site, gate in evaluated_cameras
        ],
    }


@router.get("/model-migration/status")
async def get_model_migration_status(
    target_model: str | None = Query(None, max_length=32),
    min_coverage: float = Query(1.0, gt=0.0, le=1.0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Owner/admin tenant-scoped face embedding model migration readiness status."""
    _owner_or_admin(user)
    try:
        status_obj = await GalleryModelMigration.get_status(
            session,
            user.tenant_id,
            target_model=target_model,
            min_coverage=min_coverage,
        )
    except (GalleryMigrationError, FaceModelError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return status_obj.to_dict()


# ── PAD operational telemetry & labeled ISO/IEC 30107-3 evaluation ──────


class LabeledPADSampleBody(BaseModel):
    label: Literal["bona_fide", "attack"]
    attack_species: str = Field(default="generic", min_length=1, max_length=64)
    predicted_status: Literal["live", "spoof", "ir_abstain", "error"]
    live_prob: float | None = Field(default=None, ge=0.0, le=1.0, allow_inf_nan=False)


class PADEvaluateBody(BaseModel):
    dataset_id: str = Field(min_length=1, max_length=128)
    model_version: str = Field(default=PAD_MODEL, min_length=1, max_length=64)
    model_sha256: str = Field(default="", max_length=64)
    ir_policy: Literal["abstain_block", "allow_ir_exempt"] = "abstain_block"
    samples: list[LabeledPADSampleBody] = Field(min_length=1, max_length=50000)

    @field_validator("dataset_id", "model_version")
    @classmethod
    def _strip_nonempty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("value must be non-empty")
        return cleaned

    @field_validator("model_sha256")
    @classmethod
    def _validate_sha256(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned and not _SHA256.match(cleaned):
            raise ValueError("model_sha256 must be empty or a 64-character SHA-256 hex digest")
        return cleaned


@router.get("/pad/telemetry")
async def get_pad_telemetry(user: User = Depends(get_current_user)):
    """Tenant-scoped unlabeled operational PAD telemetry (NEVER certification evidence)."""
    _owner_or_admin(user)
    import redis.asyncio as redis_async  # noqa: PLC0415

    config = load_config()
    snapshot: dict | None = None
    client = redis_async.Redis.from_url(config.redis.url, socket_timeout=2, socket_connect_timeout=2)
    try:
        raw = await client.get(pad_telemetry_key(user.tenant_id))
        snapshot = parse_pad_telemetry_snapshot(raw, expected_tenant_id=user.tenant_id)
    except Exception:
        snapshot = None
    finally:
        try:
            await client.aclose()
        except Exception:
            pass
    if snapshot is None:
        snapshot = get_pad_operational_telemetry().snapshot_for_tenant(user.tenant_id)
    return snapshot


@router.post("/pad/evaluate")
async def evaluate_pad_benchmark(
    body: PADEvaluateBody,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Evaluate a labeled PAD benchmark dataset per ISO/IEC 30107-3 with 95% Wilson CIs."""
    _owner_or_admin(user)
    samples = [
        LabeledPADSample(
            label=item.label,
            attack_species=item.attack_species,
            predicted_status=item.predicted_status,
            live_prob=item.live_prob,
        )
        for item in body.samples
    ]
    try:
        report = evaluate_labeled_pad_dataset(
            samples,
            dataset_id=body.dataset_id,
            model_version=body.model_version,
            model_sha256=body.model_sha256,
            ir_policy=body.ir_policy,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        "faces.pad_benchmark_evaluated",
        "face_pad",
        report.dataset_id,
        {
            "model_version": report.model_version,
            "model_sha256": report.model_sha256,
            "total_samples": report.total_samples,
            "bona_fide_count": report.bona_fide_count,
            "attack_count": report.attack_count,
            "apcer": round(report.apcer, 6),
            "bpcer": round(report.bpcer, 6),
            "acer": round(report.acer, 6),
        },
    )
    await session.commit()
    return {"tenant_id": user.tenant_id, **report.to_dict()}


@router.get("/jurisdictions")
async def list_jurisdictions(user: User = Depends(get_current_user)):
    """Supported jurisdiction policy rules and counsel review status (no personal data)."""
    _ = user
    return {
        "rules_version": RULES_VERSION,
        "jurisdictions": [
            {
                "key": rule.key,
                "display_name": rule.display_name,
                "short_cite": rule.short_cite,
                "tier": rule.tier,
                "consented_population_only": rule.consented_population_only,
                "unknown_logging_allowed": rule.unknown_logging_allowed,
                "max_log_retention_days": rule.max_log_retention_days,
                "max_watchlist_days": rule.max_watchlist_days,
                "notice_requirements": list(rule.notice_requirements),
                "required_attestations": list(rule.required_attestations),
                "incident_requires": list(rule.incident_requires),
                "monitor_only": rule.monitor_only,
                "effective_date": rule.effective_date.isoformat(),
                "needs_counsel_review": rule.needs_counsel_review,
                "counsel_review_status": rule.counsel_review_status,
                "review_notes": rule.review_notes,
                "citations": list(rule.citations),
            }
            for rule in RULES
        ],
    }


# ── onboarding ──────────────────────────────────────────────────────────


class SiteBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    country: str = Field(min_length=2, max_length=2)
    region: str | None = Field(default=None, max_length=8)
    city: str | None = Field(default=None, max_length=64)
    site_type: str = Field(default="other", max_length=24)


class AcknowledgeBody(BaseModel):
    policy_hash: str = Field(min_length=64, max_length=64)


@router.get("/onboarding")
async def get_onboarding(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    _owner_or_admin(user)
    config = load_config()
    settings = await _settings(session, user.tenant_id)
    site = await _tenant_site(session, user.tenant_id)
    cameras = (
        await session.execute(
            tenant_select(Camera, user.tenant_id, Camera.deleted_at.is_(None)).order_by(Camera.id)
        )
    ).scalars().all()
    camera_rows = []
    for camera in cameras:
        cam_site = site if site is not None and camera.site_id == site.id else None
        gate = evaluate_camera_gate(gate_input_for(camera, settings, cam_site, faces_enabled=config.faces.enabled))
        allowed, reason = auto_enroll_decision(camera, settings, cam_site, gate)
        camera_rows.append({
            "id": camera.id,
            "name": camera.name,
            "audience": camera.audience,
            "face_recognition_enabled": bool(camera.face_recognition_enabled),
            "gate": _gate_out(gate),
            "auto_enroll": {"active": allowed, "reason": reason},
        })
    eff_rules = (
        resolve_rules(site.country, site.region, site.city, site.site_type)
        if site is not None
        else None
    )
    pending = (
        await session.execute(
            tenant_select(
                FootageChangeRequest,
                user.tenant_id,
                FootageChangeRequest.action.in_(FACE_ACTIONS),
                FootageChangeRequest.status.in_(OPEN_STATUSES),
            )
        )
    ).scalars().all()
    return {
        "onboarding_state": settings.onboarding_state if settings else "not_started",
        "rules_version": RULES_VERSION,
        "needs_counsel_review": eff_rules.needs_counsel_review if eff_rules is not None else False,
        "counsel_review_status": (
            eff_rules.counsel_review_status if eff_rules is not None else COUNSEL_STATUS_REVIEWED
        ),
        "jurisdiction": (
            {
                "supported": eff_rules.supported,
                "tier": eff_rules.tier,
                "rules_version": eff_rules.rules_version,
                "matched_rule_keys": list(eff_rules.rule_keys),
                "needs_counsel_review": eff_rules.needs_counsel_review,
                "counsel_review_status": eff_rules.counsel_review_status,
                "pending_counsel_rule_keys": list(eff_rules.pending_counsel_rule_keys),
            }
            if eff_rules is not None
            else None
        ),
        "policy": {
            "version": BIOMETRIC_POLICY_VERSION,
            "text": BIOMETRIC_POLICY_TEXT,
            "hash": current_policy_hash(),
            "acknowledged": bool(settings and settings.acknowledged_policy_hash == current_policy_hash()),
            "acknowledged_at": _iso(settings.acknowledged_at) if settings else None,
        },
        "site": (
            {"id": site.id, "name": site.name, "country": site.country, "region": site.region,
             "city": site.city, "site_type": site.site_type}
            if site else None
        ),
        "cameras": camera_rows,
        "auto_enroll": {
            "enabled": bool(settings and settings.auto_enroll_consented),
            "attestation_version": AUTO_ENROLL_ATTESTATION_VERSION,
            "attestation_text": AUTO_ENROLL_ATTESTATION_TEXT,
            "daily_cap": settings.auto_enroll_daily_cap if settings else 50,
            "paused_until": _iso(settings.auto_enroll_paused_until) if settings else None,
        },
        "last_erasure_at": _iso(settings.last_erasure_at) if settings else None,
        "pending_requests": [await serialize_change_request(session, r) for r in pending],
    }


@router.put("/onboarding/site")
async def set_site(body: SiteBody, user: User = Depends(get_current_user),
                   session: AsyncSession = Depends(get_db_session)):
    _owner(user)
    country = normalize_country(body.country)
    site = await _tenant_site(session, user.tenant_id)
    if site is None:
        site = Site(tenant_id=user.tenant_id, name=body.name.strip(), country=country)
        session.add(site)
    site.name, site.country = body.name.strip(), country
    site.region = (body.region or "").strip().upper() or None
    site.city = (body.city or "").strip() or None
    site.site_type = body.site_type
    await session.flush()
    cameras = (
        await session.execute(tenant_select(Camera, user.tenant_id, Camera.deleted_at.is_(None)))
    ).scalars().all()
    for camera in cameras:
        camera.site_id = site.id
    settings = await _settings(session, user.tenant_id)
    config = load_config()
    eff_rules = resolve_rules(site.country, site.region, site.city, site.site_type)
    gate_traces = {
        str(cam.id): _gate_trace_summary(
            evaluate_camera_gate(gate_input_for(cam, settings, site, faces_enabled=config.faces.enabled))
        )
        for cam in cameras
    }
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        "faces.site_set",
        "site",
        str(site.id),
        {
            "country": site.country,
            "region": site.region,
            "rules_version": RULES_VERSION,
            "needs_counsel_review": eff_rules.needs_counsel_review,
            "counsel_review_status": eff_rules.counsel_review_status,
            "gate_traces": gate_traces,
        },
    )
    await _chain(session, user.tenant_id, "faces.site_set", user.id, site_id=site.id, country=site.country,
                 region=site.region)
    await session.commit()
    return {"id": site.id, "country": site.country, "region": site.region, "city": site.city}


@router.post("/onboarding/acknowledge")
async def acknowledge_policy(body: AcknowledgeBody, user: User = Depends(get_current_user),
                             session: AsyncSession = Depends(get_db_session)):
    _owner(user)
    if body.policy_hash != current_policy_hash():
        raise HTTPException(status_code=409, detail="The biometric policy changed; review the current text")
    settings = await _settings(session, user.tenant_id, create=True)
    settings.acknowledged_policy_hash = body.policy_hash
    settings.acknowledged_by = user.id
    settings.acknowledged_at = utcnow()
    settings.onboarding_state = ONBOARDING_ACTIVE
    config = load_config()
    evaluated = await _evaluate_tenant_camera_gates(
        session, user.tenant_id, settings=settings, faces_enabled=config.faces.enabled
    )
    gate_traces = {str(cam.id): _gate_trace_summary(gate) for cam, _cam_site, gate in evaluated}
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        "faces.policy_acknowledged",
        "face_settings",
        None,
        {
            "policy_version": BIOMETRIC_POLICY_VERSION,
            "rules_version": RULES_VERSION,
            "gate_traces": gate_traces,
        },
    )
    await _chain(session, user.tenant_id, "faces.policy_acknowledged", user.id, policy_hash=body.policy_hash)
    await session.commit()
    return {"onboarding_state": settings.onboarding_state}


# ── cameras ─────────────────────────────────────────────────────────────


class CameraFaceBody(BaseModel):
    audience: str | None = None
    face_recognition_enabled: bool | None = None

    @field_validator("audience")
    @classmethod
    def _known(cls, value):
        if value is not None and value not in AUDIENCES:
            raise ValueError("unknown audience")
        return value


@router.patch("/cameras/{camera_id}")
async def update_camera_faces(camera_id: int, body: CameraFaceBody, user: User = Depends(get_current_user),
                              session: AsyncSession = Depends(get_db_session)):
    """Restricting changes apply now; widening ones become dual-control requests."""
    _owner(user)
    camera = await get_tenant_entity(session, Camera, camera_id, user.tenant_id, not_deleted=True)
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    requests = []
    settings = await _settings(session, user.tenant_id)
    cam_site = (
        await get_tenant_entity(session, Site, camera.site_id, user.tenant_id)
        if camera.site_id
        else None
    )
    faces_enabled = load_config().faces.enabled
    if body.face_recognition_enabled is False:
        camera.face_recognition_enabled = False
        gate = evaluate_camera_gate(gate_input_for(camera, settings, cam_site, faces_enabled=faces_enabled))
        await log_audit(
            session,
            user.tenant_id,
            user.id,
            "faces.camera_disabled",
            "camera",
            str(camera.id),
            {"rules_version": RULES_VERSION, "gate_trace_summary": _gate_trace_summary(gate)},
        )
    elif body.face_recognition_enabled is True and not camera.face_recognition_enabled:
        requests.append(await create_change_request(session, user, "faces.camera.enable", {"camera_id": camera.id}))
    if body.audience is not None and body.audience != camera.audience:
        if body.audience in WIDENING_AUDIENCES:
            requests.append(await create_change_request(
                session, user, "faces.camera.audience", {"camera_id": camera.id, "audience": body.audience}
            ))
        else:
            camera.audience = body.audience
            gate = evaluate_camera_gate(gate_input_for(camera, settings, cam_site, faces_enabled=faces_enabled))
            await log_audit(
                session,
                user.tenant_id,
                user.id,
                "faces.camera_audience_changed",
                "camera",
                str(camera.id),
                {
                    "audience": body.audience,
                    "rules_version": RULES_VERSION,
                    "gate_trace_summary": _gate_trace_summary(gate),
                },
            )
    await session.commit()
    applied = [await run_inline_if_ready(session, r) for r in requests]
    await session.commit()
    await session.refresh(camera)
    return {
        "camera_id": camera.id,
        "audience": camera.audience,
        "face_recognition_enabled": bool(camera.face_recognition_enabled),
        "pending_requests": [
            await serialize_change_request(session, r) for r, done in zip(requests, applied, strict=True) if not done
        ],
    }


# ── automatic enrollment ────────────────────────────────────────────────


class AutoEnrollBody(BaseModel):
    attested: bool
    attestation_version: str
    daily_cap: int = Field(default=50, ge=1, le=500)


@router.post("/auto-enroll", status_code=202)
async def request_auto_enroll(body: AutoEnrollBody, user: User = Depends(get_current_user),
                              session: AsyncSession = Depends(get_db_session)):
    _owner(user)
    site = await _tenant_site(session, user.tenant_id)
    if site is None or site.country != "US":
        raise HTTPException(status_code=409, detail="Automatic enrollment is only available at US sites")
    request = await create_change_request(
        session, user, "faces.auto_enroll.enable",
        {"attestation_version": body.attestation_version, "attested": body.attested, "daily_cap": body.daily_cap},
    )
    await session.commit()
    await run_inline_if_ready(session, request)
    await session.commit()
    return await change_request_response(session, request)


@router.delete("/auto-enroll")
async def disable_auto_enroll(user: User = Depends(get_current_user),
                              session: AsyncSession = Depends(get_db_session)):
    _owner_or_admin(user)  # restricting: immediate, any owner or admin
    settings = await _settings(session, user.tenant_id, create=True)
    settings.auto_enroll_consented = False
    evaluated = await _evaluate_tenant_camera_gates(
        session, user.tenant_id, settings=settings, faces_enabled=load_config().faces.enabled
    )
    gate_traces = {str(cam.id): _gate_trace_summary(gate) for cam, _cam_site, gate in evaluated}
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        "faces.auto_enroll_disabled",
        "face_settings",
        None,
        {"rules_version": RULES_VERSION, "gate_traces": gate_traces},
    )
    await _chain(session, user.tenant_id, "faces.auto_enroll_disabled", user.id)
    await session.commit()
    return {"auto_enroll_consented": False}


def _decode_int_hash(raw: dict | None) -> dict[str, int]:
    if not raw:
        return {}
    out: dict[str, int] = {}
    for k, v in raw.items():
        key = k.decode() if isinstance(k, (bytes, bytearray)) else str(k)
        val_raw = v.decode() if isinstance(v, (bytes, bytearray)) else str(v)
        try:
            out[key] = int(val_raw)
        except ValueError:
            continue
    return out


def _collect_skip_reasons(live_funnel: dict[str, int], service_funnel: dict[str, int]) -> list[dict[str, object]]:
    combined: dict[str, int] = {}
    for k, v in live_funnel.items():
        if k.startswith("skip_") and v > 0:
            name = k[len("skip_"):]
            combined[name] = combined.get(name, 0) + v
    for k, v in service_funnel.items():
        if k.startswith("drop_") and v > 0:
            name = k[len("drop_"):]
            combined[name] = combined.get(name, 0) + v
    return [
        {"reason": reason, "count": count}
        for reason, count in sorted(combined.items(), key=lambda item: (-item[1], item[0]))
    ]


@router.get("/auto-enroll/diagnostics")
async def auto_enroll_diagnostics(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Tenant-scoped auto-enrollment diagnostics and main-Redis per-camera funnel telemetry."""
    _owner_or_admin(user)

    import redis.asyncio as redis_async  # noqa: PLC0415

    from sentinel.faces.live import live_funnel_key  # noqa: PLC0415
    from sentinel.faces.service import HEARTBEAT_KEY, read_heartbeat, service_funnel_key  # noqa: PLC0415

    config = load_config()
    settings = await _settings(session, user.tenant_id)
    sites = {
        s.id: s
        for s in (
            await session.execute(tenant_select(Site, user.tenant_id))
        ).scalars().all()
    }
    cameras = (
        await session.execute(
            tenant_select(Camera, user.tenant_id, Camera.deleted_at.is_(None))
            .order_by(Camera.id)
        )
    ).scalars().all()

    service_state = "not_reporting"
    live_funnels: dict[int, dict[str, int]] = {}
    service_funnels: dict[int, dict[str, int]] = {}
    client = redis_async.Redis.from_url(config.redis.url, socket_timeout=2, socket_connect_timeout=2)
    try:
        try:
            beat = read_heartbeat(await client.get(HEARTBEAT_KEY))
            if beat:
                service_state = str(beat.get("state", "not_reporting"))
        except Exception:
            pass
        # Strictly query ONLY this tenant's camera keys — never global METRICS_KEY or other tenants.
        for camera in cameras:
            try:
                live_funnels[camera.id] = _decode_int_hash(await client.hgetall(live_funnel_key(camera.id)))
            except Exception:
                live_funnels[camera.id] = {}
            try:
                service_funnels[camera.id] = _decode_int_hash(await client.hgetall(service_funnel_key(camera.id)))
            except Exception:
                service_funnels[camera.id] = {}
    finally:
        try:
            await client.aclose()
        except Exception:
            pass

    camera_rows = []
    tenant_skip_totals: dict[str, int] = {}
    totals = {
        "active_clusters": 0,
        "crops_sent": 0,
        "crops_consumed": 0,
        "recognized": 0,
        "uncertain": 0,
        "novel": 0,
        "enroll_proposed": 0,
        "tier_a_enrolled": 0,
        "tier_b_enrolled": 0,
        "cluster_enrolled": 0,
    }
    for camera in cameras:
        cam_site = sites.get(camera.site_id) if camera.site_id else None
        gate = evaluate_camera_gate(gate_input_for(camera, settings, cam_site, faces_enabled=config.faces.enabled))
        allowed, reason = auto_enroll_decision(camera, settings, cam_site, gate)
        lf = live_funnels.get(camera.id, {})
        sf = service_funnels.get(camera.id, {})
        active_clusters = int(sf.get("active_clusters", 0))
        top_skips = _collect_skip_reasons(lf, sf)
        for item in top_skips:
            rname = str(item["reason"])
            tenant_skip_totals[rname] = tenant_skip_totals.get(rname, 0) + int(item["count"])
        totals["active_clusters"] += active_clusters
        totals["crops_sent"] += int(lf.get("crops_sent", 0))
        for field in (
            "crops_consumed",
            "recognized",
            "uncertain",
            "novel",
            "enroll_proposed",
            "tier_a_enrolled",
            "tier_b_enrolled",
            "cluster_enrolled",
        ):
            totals[field] += int(sf.get(field, 0))
        camera_rows.append({
            "camera_id": camera.id,
            "name": camera.name,
            "audience": camera.audience,
            "face_recognition_enabled": bool(camera.face_recognition_enabled),
            "gate": _gate_out(gate),
            "auto_enroll": {"active": allowed, "reason": reason},
            "active_clusters": active_clusters,
            "live_funnel": lf,
            "service_funnel": sf,
            "top_skip_reasons": top_skips,
        })

    ov_iod = _finite_opt_float(settings.auto_enroll_min_iod if settings is not None else None)
    ov_yaw = _finite_opt_float(settings.auto_enroll_max_yaw if settings is not None else None)
    ov_score = _finite_opt_float(settings.auto_enroll_min_score if settings is not None else None)
    eff_rec = _finite_or_default(settings.recognized_threshold if settings is not None else None, RECOGNIZED)
    eff_iod = ov_iod if ov_iod is not None else AUTO_ENROLL_MIN_IOD
    eff_yaw = ov_yaw if ov_yaw is not None else AUTO_ENROLL_MAX_YAW
    eff_score = ov_score if ov_score is not None else AUTO_ENROLL_MIN_SCORE
    return {
        "service": service_state,
        "auto_enroll_enabled": bool(settings and settings.auto_enroll_consented),
        "thresholds": {
            "recognized": eff_rec,
            "auto_enroll_min_iod": eff_iod,
            "auto_enroll_max_yaw": eff_yaw,
            "auto_enroll_min_score": eff_score,
            "overrides": {
                "min_iod": ov_iod,
                "max_yaw": ov_yaw,
                "min_score": ov_score,
            },
            "defaults": {
                "recognized": RECOGNIZED,
                "min_iod": AUTO_ENROLL_MIN_IOD,
                "max_yaw": AUTO_ENROLL_MAX_YAW,
                "min_score": AUTO_ENROLL_MIN_SCORE,
            },
            "floors": {
                "min_iod": AUTO_ENROLL_MIN_IOD_FLOOR,
                "max_yaw": AUTO_ENROLL_MAX_YAW_CEIL,
                "min_score": AUTO_ENROLL_MIN_SCORE_FLOOR,
            },
        },
        "summary": {
            "camera_count": len(camera_rows),
            **totals,
            "top_skip_reasons": [
                {"reason": r, "count": c}
                for r, c in sorted(tenant_skip_totals.items(), key=lambda item: (-item[1], item[0]))
            ],
        },
        "cameras": camera_rows,
    }


class AutoEnrollSettingsBody(BaseModel):
    min_iod: float | None = Field(
        default=None, ge=AUTO_ENROLL_MIN_IOD_FLOOR, le=AUTO_ENROLL_MIN_IOD_CEIL, allow_inf_nan=False
    )
    max_yaw: float | None = Field(
        default=None, ge=AUTO_ENROLL_MAX_YAW_FLOOR, le=AUTO_ENROLL_MAX_YAW_CEIL, allow_inf_nan=False
    )
    min_score: float | None = Field(
        default=None, ge=AUTO_ENROLL_MIN_SCORE_FLOOR, le=AUTO_ENROLL_MIN_SCORE_CEIL, allow_inf_nan=False
    )


@router.patch("/settings/auto-enroll")
async def update_auto_enroll_settings(
    body: AutoEnrollSettingsBody,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Owner-only tuning of nullable auto-enrollment quality thresholds (aligned >= LIVE_* floors)."""
    _owner(user)
    settings = await _settings(session, user.tenant_id, create=True)
    changed: dict[str, float | None] = {}
    if "min_iod" in body.model_fields_set:
        settings.auto_enroll_min_iod = body.min_iod
        changed["min_iod"] = body.min_iod
    if "max_yaw" in body.model_fields_set:
        settings.auto_enroll_max_yaw = body.max_yaw
        changed["max_yaw"] = body.max_yaw
    if "min_score" in body.model_fields_set:
        settings.auto_enroll_min_score = body.min_score
        changed["min_score"] = body.min_score
    await log_audit(
        session,
        user.tenant_id,
        user.id,
        "faces.auto_enroll_thresholds_updated",
        "face_settings",
        str(user.tenant_id),
        changed,
    )
    await _chain(
        session,
        user.tenant_id,
        "faces.auto_enroll_thresholds_updated",
        user.id,
        **changed,
    )
    await session.commit()
    ov_iod = _finite_opt_float(settings.auto_enroll_min_iod)
    ov_yaw = _finite_opt_float(settings.auto_enroll_max_yaw)
    ov_score = _finite_opt_float(settings.auto_enroll_min_score)
    return {
        "min_iod": ov_iod,
        "max_yaw": ov_yaw,
        "min_score": ov_score,
        "effective": {
            "min_iod": ov_iod if ov_iod is not None else AUTO_ENROLL_MIN_IOD,
            "max_yaw": ov_yaw if ov_yaw is not None else AUTO_ENROLL_MAX_YAW,
            "min_score": ov_score if ov_score is not None else AUTO_ENROLL_MIN_SCORE,
        },
    }


# ── release roster ──────────────────────────────────────────────────────


class ReleaseBody(BaseModel):
    signer_name: str = Field(min_length=1, max_length=100)
    signed_at: datetime
    term_end: datetime
    release_doc_sha256: str
    covers_auto_enrollment: bool = True
    covers_suppression: bool = False
    is_minor: bool = False
    parental_release: bool = False

    @field_validator("release_doc_sha256")
    @classmethod
    def _sha(cls, value: str) -> str:
        value = value.lower().strip()
        if not _SHA256.match(value):
            raise ValueError("release_doc_sha256 must be the SHA-256 hex digest of the signed release")
        return value


def _release_out(r: FaceRelease) -> dict:
    return {
        "id": r.id, "signer_name": r.signer_name, "signed_at": _iso(r.signed_at), "term_end": _iso(r.term_end),
        "release_doc_sha256": r.release_doc_sha256, "covers_auto_enrollment": r.covers_auto_enrollment,
        "covers_suppression": r.covers_suppression, "is_minor": r.is_minor, "parental_release": r.parental_release,
        "revoked_at": _iso(r.revoked_at),
    }


@router.post("/releases", status_code=201)
async def add_release(body: ReleaseBody, user: User = Depends(get_current_user),
                      session: AsyncSession = Depends(get_db_session)):
    _owner_or_admin(user)
    signed, term_end = _naive(body.signed_at), _naive(body.term_end)
    if term_end <= signed:
        raise HTTPException(status_code=422, detail="The release must end after it was signed")
    if term_end > signed + timedelta(days=3 * 366):
        raise HTTPException(status_code=422, detail="Release terms longer than 3 years are not accepted")
    if body.is_minor and not body.parental_release:
        raise HTTPException(status_code=422, detail="A minor needs a verified parental release")
    release = FaceRelease(
        tenant_id=user.tenant_id, signer_name=body.signer_name.strip(), signed_at=signed, term_end=term_end,
        release_doc_sha256=body.release_doc_sha256, covers_auto_enrollment=body.covers_auto_enrollment,
        covers_suppression=body.covers_suppression, is_minor=body.is_minor,
        parental_release=body.parental_release, created_by=user.id,
    )
    session.add(release)
    await session.flush()
    await _chain(session, user.tenant_id, "faces.release_added", user.id, release_id=release.id,
                 release_doc_sha256=release.release_doc_sha256)
    await session.commit()
    return _release_out(release)


@router.get("/releases")
async def list_releases(
    limit: int = Query(200, ge=1, le=1000),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _owner_or_admin(user)
    rows = (
        await session.execute(
            tenant_select(FaceRelease, user.tenant_id)
            .order_by(FaceRelease.id)
            .limit(limit)
        )
    ).scalars().all()
    return [_release_out(r) for r in rows]


@router.post("/releases/{release_id}/revoke")
async def revoke_release(release_id: int, user: User = Depends(get_current_user),
                         session: AsyncSession = Depends(get_db_session)):
    """Consent withdrawal: immediate. Linked identities and their data are erased."""
    _owner_or_admin(user)
    ctx = TenantContext.from_user(user)
    release = await get_tenant_entity(session, FaceRelease, release_id, ctx.tenant_id)
    if release is None:
        raise HTTPException(status_code=404, detail="Release not found")
    release.revoked_at = utcnow()
    faces = (
        await session.execute(
            tenant_select(KnownFace, ctx.tenant_id, KnownFace.release_id == release.id)
        )
    ).scalars().all()
    config = load_config()
    faces_dir = config.storage.faces_dir
    outbox_item_ids: list[int] = []
    for face in faces:
        assert_tenant_match(face, ctx.tenant_id, resource="known_face")
        outbox_item_ids.extend(
            await erase_identity(
                session,
                faces_dir,
                face,
                reason="consent_withdrawn",
                tenant_id=ctx.tenant_id,
                process_immediately=False,
            )
        )
    templates = (
        await session.execute(
            tenant_select(
                FaceSuppressionTemplate,
                ctx.tenant_id,
                FaceSuppressionTemplate.release_id == release.id,
            )
        )
    ).scalars().all()
    for template in templates:
        await session.delete(template)
    settings = await _settings(session, user.tenant_id, create=True)
    if faces:
        settings.last_erasure_at = utcnow()
    await _chain(session, user.tenant_id, "faces.release_revoked", user.id, release_id=release.id,
                 identities_erased=len(faces))
    await _sync_gallery(session, user.tenant_id)
    if outbox_item_ids:
        await process_cleanup_outbox(
            session,
            config=config,
            item_ids=outbox_item_ids,
            limit=max(100, len(outbox_item_ids) + 10),
        )
        await session.commit()
    return {"revoked": True, "identities_erased": len(faces)}


# ── identities ──────────────────────────────────────────────────────────


def _identity_out(face: KnownFace, *, owner: bool) -> dict:
    return {
        "id": face.id,
        "name": face.name,
        "label": face.label,
        "provisional": bool(face.provisional),
        "status": "auto-enrolled · unverified" if face.provisional else "linked to a signed release",
        "release_id": face.release_id,
        "source": face.source,
        "first_enrolled_at": _iso(face.first_enrolled_at or face.created_at),
        "last_seen_at": _iso(face.last_seen_at) if owner else None,
        "sighting_count": int(face.sighting_count or 0) if owner else None,
        "expires_at": _iso(face.expires_at),
        "has_thumbnail": bool(face.thumbnail_path),
    }


async def _tenant_face(session: AsyncSession, user: User, face_id: int) -> KnownFace:
    face = await get_tenant_entity(session, KnownFace, face_id, user.tenant_id)
    if face is None:
        raise HTTPException(status_code=404, detail="Identity not found")
    return face


@router.get("/identities")
async def list_identities(
    status_filter: str | None = Query(None, alias="status", pattern="^(provisional|linked)$"),
    limit: int = Query(200, ge=1, le=1000),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _owner_or_admin(user)
    query = tenant_select(KnownFace, user.tenant_id, KnownFace.legacy_unverified.is_(False))
    if status_filter == "provisional":
        query = query.where(KnownFace.provisional.is_(True))
    elif status_filter == "linked":
        query = query.where(KnownFace.provisional.is_(False))
    faces = (
        await session.execute(query.order_by(KnownFace.id.desc()).limit(limit))
    ).scalars().all()
    await log_audit(session, user.tenant_id, user.id, "faces.identities_viewed", "known_face", None,
                    {"count": len(faces)})
    await session.commit()
    owner = user.role == "owner"
    return [_identity_out(f, owner=owner) for f in faces]


@router.get("/identities/{face_id}/thumbnail")
async def identity_thumbnail(face_id: int, user: User = Depends(get_current_user),
                             session: AsyncSession = Depends(get_db_session)):
    _owner_or_admin(user)
    face = await _tenant_face(session, user, face_id)
    if not face.thumbnail_path or not face.thumbnail_path.startswith("enroll:"):
        raise HTTPException(status_code=404, detail="No image for this identity")
    try:
        data = read_media(load_config().storage.faces_dir, user.tenant_id, "enroll", face.thumbnail_path)
    except FaceMediaError as exc:
        raise HTTPException(status_code=404, detail="Image unavailable") from exc
    await log_audit(session, user.tenant_id, user.id, "faces.thumbnail_viewed", "known_face", str(face.id), {})
    await session.commit()
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


class LinkBody(BaseModel):
    release_id: int
    name: str | None = Field(default=None, min_length=1, max_length=100)


@router.post("/identities/{face_id}/link")
async def link_identity(face_id: int, body: LinkBody, user: User = Depends(get_current_user),
                        session: AsyncSession = Depends(get_db_session)):
    _owner_or_admin(user)
    face = await _tenant_face(session, user, face_id)
    release = await get_tenant_entity(session, FaceRelease, body.release_id, user.tenant_id)
    now = utcnow()
    if release is None or release.revoked_at is not None or _naive(release.term_end) <= now:
        raise HTTPException(status_code=409, detail="Link to a current, unrevoked signed release")
    if not release.covers_auto_enrollment:
        raise HTTPException(status_code=409, detail="This release does not cover automatic enrollment")
    face.provisional = False
    face.release_id = release.id
    face.release_doc_sha256 = release.release_doc_sha256
    face.linked_at = now
    face.name = (body.name or release.signer_name).strip()
    face.is_minor = release.is_minor
    face.parental_consent = release.parental_release
    face.reviewed_by = user.id
    face.expires_at = linked_expiry(face, release, now)
    await _chain(session, user.tenant_id, "faces.identity_linked", user.id,
                 subject_ref=crypto.subject_ref(user.tenant_id, face.id), release_id=release.id)
    await _sync_gallery(session, user.tenant_id)
    return _identity_out(face, owner=user.role == "owner")


class RenameBody(BaseModel):
    name: str = Field(min_length=1, max_length=100)


@router.patch("/identities/{face_id}")
async def rename_identity(face_id: int, body: RenameBody, user: User = Depends(get_current_user),
                          session: AsyncSession = Depends(get_db_session)):
    _owner_or_admin(user)
    face = await _tenant_face(session, user, face_id)
    if face.provisional:
        raise HTTPException(status_code=409, detail="Link this identity to a signed release before naming it")
    face.name = body.name.strip()
    await _chain(session, user.tenant_id, "faces.identity_renamed", user.id,
                 subject_ref=crypto.subject_ref(user.tenant_id, face.id))
    await session.commit()
    return _identity_out(face, owner=user.role == "owner")


class MergeBody(BaseModel):
    keep_id: int
    merge_id: int


@router.post("/identities/merge")
async def merge_identities(body: MergeBody, user: User = Depends(get_current_user),
                           session: AsyncSession = Depends(get_db_session)):
    """Fold a duplicate identity into another (samples up to 5, sightings kept)."""
    _owner_or_admin(user)
    if body.keep_id == body.merge_id:
        raise HTTPException(status_code=422, detail="Choose two different identities")
    keep = await _tenant_face(session, user, body.keep_id)
    other = await _tenant_face(session, user, body.merge_id)
    keep_counts_by_model: dict[str, int] = {}
    for row_model, cnt in (
        await session.execute(
            select(KnownFaceSample.embedding_model, func.count(KnownFaceSample.id))
            .where(
                KnownFaceSample.known_face_id == keep.id,
                KnownFaceSample.tenant_id == user.tenant_id,
            )
            .group_by(KnownFaceSample.embedding_model)
        )
    ).all():
        key = row_model or EMBEDDING_MODEL
        keep_counts_by_model[key] = keep_counts_by_model.get(key, 0) + int(cnt)
    moved = 0
    for sample in (
        await session.execute(
            tenant_select(
                KnownFaceSample,
                user.tenant_id,
                KnownFaceSample.known_face_id == other.id,
            )
        )
    ).scalars().all():
        mname = sample.embedding_model or EMBEDDING_MODEL
        if keep_counts_by_model.get(mname, 0) >= MAX_SAMPLES_PER_IDENTITY or sample.encrypted_embedding is None:
            await session.delete(sample)
            continue
        edim = getattr(sample, "embedding_dim", None)
        ever = getattr(sample, "encryption_version", None) or DEFAULT_ENCRYPTION_VERSION
        vec = decrypt_embedding(
            user.tenant_id,
            other.id,
            sample.id,
            sample.encrypted_embedding,
            mname,
            expected_dim=edim,
            encryption_version=ever,
        )
        sample.known_face_id = keep.id
        sample.embedding_model = mname
        sample.embedding_dim = int(vec.shape[0])
        sample.encryption_version = ever
        sample.encrypted_embedding = encrypt_embedding(
            user.tenant_id,
            keep.id,
            sample.id,
            vec,
            model=mname,
            encryption_version=ever,
        )  # re-bind AAD
        keep_counts_by_model[mname] = keep_counts_by_model.get(mname, 0) + 1
        moved += 1
    logs = (
        await session.execute(
            tenant_select(
                FaceRecognitionLog,
                user.tenant_id,
                FaceRecognitionLog.known_face_id == other.id,
            )
        )
    ).scalars().all()
    for log in logs:
        log.known_face_id = keep.id
    keep.sighting_count = int(keep.sighting_count or 0) + int(other.sighting_count or 0)
    config = load_config()
    outbox_item_ids: list[int] = []
    if other.thumbnail_path and other.thumbnail_path.startswith("enroll:"):
        enqueued = await enqueue_cleanup_items(
            session,
            tenant_id=user.tenant_id,
            items=[
                {
                    "media_kind": "face_enroll",
                    "target_ref": other.thumbnail_path,
                    "payload_json": {"faces_dir": config.storage.faces_dir},
                }
            ],
        )
        outbox_item_ids.extend(row.id for row in enqueued)
    await _chain(session, user.tenant_id, "faces.identities_merged", user.id,
                 keep_ref=crypto.subject_ref(user.tenant_id, keep.id),
                 merged_ref=crypto.subject_ref(user.tenant_id, other.id))
    await session.delete(other)
    await _sync_gallery(session, user.tenant_id)
    if outbox_item_ids:
        await process_cleanup_outbox(
            session,
            config=config,
            item_ids=outbox_item_ids,
            limit=max(100, len(outbox_item_ids) + 10),
        )
        await session.commit()
    return {"kept": keep.id, "samples_moved": moved, "sightings_moved": len(logs)}


@router.delete("/identities/{face_id}")
async def erase_identity_endpoint(
    face_id: int,
    suppress_release_id: int | None = Query(None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Erase an identity and its images. Optionally keep a nameless do-not-re-enroll template."""
    _owner_or_admin(user)
    face = await _tenant_face(session, user, face_id)
    template_kept = False
    templates_created = 0
    if suppress_release_id is not None:
        release = await get_tenant_entity(session, FaceRelease, suppress_release_id, user.tenant_id)
        now = utcnow()
        if (
            release is None
            or release.revoked_at is not None
            or not release.covers_suppression
            or _naive(release.term_end) <= now
        ):
            raise HTTPException(status_code=409, detail="A do-not-re-enroll template needs a written release for it")
        samples_for_suppression = (
            await session.execute(
                tenant_select(
                    KnownFaceSample,
                    user.tenant_id,
                    KnownFaceSample.known_face_id == face.id,
                    KnownFaceSample.encrypted_embedding.is_not(None),
                )
            )
        ).scalars().all()
        grouped_vectors: dict[tuple[str, int, str], list] = {}
        for sample in samples_for_suppression:
            mname = sample.embedding_model or EMBEDDING_MODEL
            edim = getattr(sample, "embedding_dim", None)
            ever = getattr(sample, "encryption_version", None) or DEFAULT_ENCRYPTION_VERSION
            try:
                spec = get_embedding_model_spec(mname)
                vec = decrypt_embedding(
                    user.tenant_id,
                    face.id,
                    sample.id,
                    sample.encrypted_embedding,
                    mname,
                    expected_dim=edim,
                    encryption_version=ever,
                )
            except (crypto.FaceCryptoError, FaceModelError, ValueError):
                continue
            grouped_vectors.setdefault((spec.model_id, spec.dim, ever), []).append(vec)
        if grouped_vectors:
            import numpy as np  # noqa: PLC0415

            retain_until = min(_naive(release.term_end), now + timedelta(days=3 * 365))
            for (mname, dim, ever), vecs in sorted(grouped_vectors.items()):
                template = FaceSuppressionTemplate(
                    tenant_id=user.tenant_id,
                    release_id=release.id,
                    encrypted_embedding=b"",
                    embedding_model=mname,
                    embedding_dim=dim,
                    encryption_version=ever,
                    retain_until=retain_until,
                )
                session.add(template)
                await session.flush()
                template.encrypted_embedding = encrypt_suppression(
                    user.tenant_id,
                    template.id,
                    l2n(np.mean(vecs, axis=0)),
                    model=mname,
                    encryption_version=ever,
                )
                templates_created += 1
            template_kept = templates_created > 0
    config = load_config()
    outbox_item_ids = await erase_identity(
        session,
        config.storage.faces_dir,
        face,
        reason="erased_by_user",
        tenant_id=user.tenant_id,
        process_immediately=False,
    )
    settings = await _settings(session, user.tenant_id, create=True)
    settings.last_erasure_at = utcnow()
    await _sync_gallery(session, user.tenant_id)
    if outbox_item_ids:
        await process_cleanup_outbox(
            session,
            config=config,
            item_ids=outbox_item_ids,
            limit=max(100, len(outbox_item_ids) + 10),
        )
        await session.commit()
    return {"erased": True, "suppression_template": template_kept}


# ── sightings (owner only) ──────────────────────────────────────────────


@router.get("/sightings")
async def list_sightings(
    identity_id: int | None = Query(None),
    camera_id: int | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    _owner(user)
    query = (
        select(FaceRecognitionLog, KnownFace.provisional)
        .join(KnownFace, KnownFace.id == FaceRecognitionLog.known_face_id)
        .where(
            FaceRecognitionLog.tenant_id == user.tenant_id,
            KnownFace.tenant_id == user.tenant_id,
        )
    )
    if identity_id is not None:
        query = query.where(FaceRecognitionLog.known_face_id == identity_id)
    if camera_id is not None:
        query = query.where(FaceRecognitionLog.camera_id == camera_id)
    rows = (await session.execute(query.order_by(FaceRecognitionLog.created_at.desc()).limit(limit))).all()
    await log_audit(session, user.tenant_id, user.id, "faces.sightings_viewed", "face_log", None,
                    {"identity_id": identity_id, "camera_id": camera_id, "count": len(rows)})
    await session.commit()
    return [
        {
            "id": log.id, "identity_id": log.known_face_id, "camera_id": log.camera_id,
            "seen_at": _iso(log.created_at), "band": log.similarity_band, "provisional": bool(provisional),
            "has_thumbnail": bool(log.thumbnail_path),
        }
        for log, provisional in rows
    ]


@router.get("/sightings/{log_id}/thumbnail")
async def sighting_thumbnail(log_id: int, user: User = Depends(get_current_user),
                             session: AsyncSession = Depends(get_db_session)):
    _owner(user)
    log = await get_tenant_entity(session, FaceRecognitionLog, log_id, user.tenant_id)
    if log is None or not log.thumbnail_path:
        raise HTTPException(status_code=404, detail="No image for this sighting")
    kind = "log" if log.thumbnail_path.startswith("log:") else "enroll"
    try:
        data = read_media(load_config().storage.faces_dir, user.tenant_id, kind, log.thumbnail_path)
    except FaceMediaError as exc:
        raise HTTPException(status_code=404, detail="Image unavailable") from exc
    await log_audit(session, user.tenant_id, user.id, "faces.sighting_thumbnail_viewed", "face_log",
                    str(log.id), {})
    await session.commit()
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


# Names for overlays and the model trace: sentinel.services.live_identity.resolve_identity_names
