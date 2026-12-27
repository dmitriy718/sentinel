"""Early Warning API (``/api/patterns``), plan §6 F12 and the §7 role matrix.

Every query is tenant-scoped; another tenant's camera, site, event, clip,
DPIA or calibration is a 404. Roles:

* viewer+: ``GET /status``, ``GET /events``, ``GET /events/{id}``,
  ``GET /events/{id}/clip`` (viewers never see shadow events: 404),
  ``GET /sites/{id}/sop``.
* owner/admin: ``GET/PUT /cameras/{id}/settings``, ``PUT /sites/{id}/sop``,
  ``GET/PUT /sites/{id}/sampling``, ``POST /events/{id}/feedback``,
  ``GET /calibration``, ``POST /calibration/propose``, ``GET /sites/{id}/dpia``.
* owner (strict ``require_tenant_owner``; admins and platform admins are
  rejected): ``POST /cameras/{id}/notice-ack``, ``POST /sites/{id}/dpia``,
  ``POST /calibration/{id}/approve|reject|rollback``.

Every write is audited (audit log + tenant hash chain) and every settings
change notifies the tenant's owners. Downgrades (off, lower sensitivity,
shadow on) apply immediately; upgrades are validated against policy (403
with a reason code when policy forbids).
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.api.deps import get_current_user, get_db_session
from sentinel.config import load_config
from sentinel.models.alert import AlertClip
from sentinel.models.camera import Camera
from sentinel.models.face import Site
from sentinel.models.pattern import (
    PatternCalibration,
    PatternCameraSettings,
    PatternDpiaDocument,
    PatternEvent,
    PatternEventClip,
    PatternFeatureSample,
    PatternFeedback,
    PatternSiteSettings,
)
from sentinel.models.user import User
from sentinel.patterns import calibration as cal
from sentinel.patterns import catalog
from sentinel.patterns.notify import notify_owners_of_settings_change
from sentinel.patterns.policy import (
    EMPLOYEE_NOTICE_CITES,
    EU_NOTICE_TEXT,
    JURISDICTION_EU_UK,
    NOTICE_TEXT,
    NOTICE_VERSION,
    R_DPIA_REQUIRED,
    CameraPolicy,
    calibration_is_current,
    classify_site,
    is_upgrade,
    load_camera_policies,
    reason_text,
)
from sentinel.patterns.sampling import purge_site_samples
from sentinel.patterns.storage import dpia_root
from sentinel.security.merkle_audit import global_merkle_engine
from sentinel.utils.audit import log_audit

router = APIRouter(prefix="/api/patterns", tags=["early-warning"])

STATUS_KEY = "sentinel:patterns:status"
SETTINGS_VERSION_KEY = "sentinel:patterns:settings_version"
STATUS_MAX_AGE_S = 120.0
DPIA_MAX_BYTES = 10 * 1024 * 1024
PROVENANCE_PENDING = "pending_signoff"
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PATHLIKE = re.compile(r"(/[^\s/]+)+/?")


# ── roles and scoping ────────────────────────────────────────────────────


def require_tenant_owner(user: User) -> User:
    """Strict owner check: admins and platform admins are rejected."""
    if user.role != "owner" or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Only tenant owners can do this")
    return user


def require_owner_or_admin(user: User) -> User:
    if user.role not in {"owner", "admin"} or not user.is_active:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Owner or admin access required")
    return user


def _privileged(user: User) -> bool:
    return user.role in {"owner", "admin"}


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


async def _camera(session: AsyncSession, user: User, camera_id: int) -> Camera:
    camera = (
        await session.execute(
            select(Camera).where(
                Camera.id == camera_id, Camera.tenant_id == user.tenant_id, Camera.deleted_at.is_(None)
            )
        )
    ).scalar_one_or_none()
    if camera is None:
        raise HTTPException(status_code=404, detail="Camera not found")
    return camera


async def _site(session: AsyncSession, user: User, site_id: int) -> Site:
    site = (
        await session.execute(select(Site).where(Site.id == site_id, Site.tenant_id == user.tenant_id))
    ).scalar_one_or_none()
    if site is None:
        raise HTTPException(status_code=404, detail="Site not found")
    return site


async def _event(session: AsyncSession, user: User, event_id: int) -> PatternEvent:
    event = (
        await session.execute(
            select(PatternEvent).where(PatternEvent.id == event_id, PatternEvent.tenant_id == user.tenant_id)
        )
    ).scalar_one_or_none()
    if event is None or (event.shadow and not _privileged(user)):
        raise HTTPException(status_code=404, detail="Event not found")
    return event


async def _policy(session: AsyncSession, camera: Camera) -> CameraPolicy:
    config = load_config()
    policies = await load_camera_policies(
        session, patterns_enabled=config.patterns.enabled, camera_ids={camera.id}, tenant_id=camera.tenant_id,
        notice_states=config.patterns.employee_notice_states,
    )
    return policies[camera.id]


async def _audit(session: AsyncSession, user: User, action: str, resource_type: str, resource_id: Any,
                 details: dict[str, Any]) -> None:
    await log_audit(session, user.tenant_id, user.id, action, resource_type,
                    None if resource_id is None else str(resource_id), details)
    await global_merkle_engine.append_block(
        session, tenant_id=user.tenant_id, action=action,
        payload={"resource_type": resource_type, "resource_id": resource_id, **details},
        actor_id=user.id, commit=False,
    )


async def _bump_settings_version() -> None:
    """Tell the inference runtime to reconcile settings now (best effort)."""
    try:
        import redis.asyncio as redis_async  # noqa: PLC0415

        client = redis_async.Redis.from_url(load_config().redis.url, socket_timeout=2, socket_connect_timeout=2)
        try:
            await client.incr(SETTINGS_VERSION_KEY)
        finally:
            await client.aclose()
    except Exception:
        pass  # the runtime also polls the database


# ── status ───────────────────────────────────────────────────────────────


async def read_inference_status() -> dict[str, Any] | None:
    try:
        import redis.asyncio as redis_async  # noqa: PLC0415

        client = redis_async.Redis.from_url(load_config().redis.url, socket_timeout=2, socket_connect_timeout=2)
        try:
            raw = await client.get(STATUS_KEY)
        finally:
            await client.aclose()
    except Exception:
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _redact(text: Any) -> str | None:
    if not text:
        return None
    return _PATHLIKE.sub("<path>", str(text))[:200]


def _inference_block(raw: dict[str, Any] | None) -> dict[str, Any]:
    ts = (raw.get("updated_at") if "updated_at" in raw else raw.get("ts")) if raw else None
    fresh = raw is not None and (not isinstance(ts, (int, float)) or time.time() - float(ts) <= STATUS_MAX_AGE_S)
    if not fresh:
        return {
            "running": False, "reason": "not running: no status from inference", "provider": None,
            "model": None, "model_sha256": None, "breaker": None, "last_error": None, "updated_at": None,
        }
    running = bool(raw["running"]) if "running" in raw else (str(raw.get("state") or "") == "running")
    return {
        "running": running,
        "reason": None if running else (_redact(raw.get("reason")) or "not running"),
        "provider": raw.get("provider"),
        "model": raw.get("model"),
        "model_sha256": raw.get("model_sha256"),
        "breaker": raw.get("breaker"),
        "last_error": _redact(raw.get("last_error")),
        "updated_at": ts,
    }


def _stgcn_block(raw: dict[str, Any] | None, config: Any) -> dict[str, Any]:
    ts = (raw.get("updated_at") if "updated_at" in raw else raw.get("ts")) if raw else None
    fresh = raw is not None and (not isinstance(ts, (int, float)) or time.time() - float(ts) <= STATUS_MAX_AGE_S)
    if fresh and isinstance(raw.get("stgcn"), dict):
        sg = dict(raw["stgcn"])
        sg["inactive_reason"] = _redact(sg.get("inactive_reason"))
        return sg
    return {
        "active": False,
        "shadow_mode": bool(getattr(config.patterns, "stgcn_shadow_mode", False)),
        "backend": None,
        "model_name": None,
        "sha256": None,
        "provenance": None,
        "dataset_version": None,
        "dataset_kind": None,
        "signature_verified": False,
        "signer_fingerprint": None,
        "eval_metrics": {},
        "solo_temperature": None,
        "pair_temperature": None,
        "inactive_reason": "disabled" if not config.patterns.enabled else "not_provisioned",
        "shadow_forecasts_total": 0,
        "shadow_confirmed_total": 0,
    }


def _calibration_dict(row: PatternCalibration) -> dict[str, Any]:
    return {
        "id": row.id, "site_id": row.site_id, "pattern": row.pattern, "label": catalog.display_label(row.pattern),
        "kind": row.kind, "status": row.status, "n_events": row.n_events, "n_pos": row.n_pos, "n_neg": row.n_neg,
        "bias": row.bias, "scale": row.scale, "weights": row.weights_json,
        "has_laplace_hessian": row.hessian_diag_json is not None,
        "conformal_q": row.conformal_q_json, "eprocess_cfg": row.eprocess_cfg_json,
        "model": row.model,
        "scorer_version": row.scorer_version, "current": calibration_is_current(row),
        "proposed_by": row.proposed_by, "approved_by": row.approved_by, "self_approved": bool(row.self_approved),
        "created_at": _iso(row.created_at), "activated_at": _iso(row.activated_at),
    }


@router.get("/status")
async def pattern_status(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    config = load_config()
    raw = await read_inference_status()
    inference = _inference_block(raw)
    camera_runtime = (raw or {}).get("cameras") if inference["running"] or raw else {}
    policies = await load_camera_policies(
        session, patterns_enabled=config.patterns.enabled, tenant_id=user.tenant_id,
        notice_states=config.patterns.employee_notice_states,
    )
    names = dict(
        (await session.execute(select(Camera.id, Camera.name).where(Camera.tenant_id == user.tenant_id))).all()
    )
    is_priv = _privileged(user)
    cameras = []
    for camera_id, policy in sorted(policies.items()):
        runtime = (camera_runtime or {}).get(str(camera_id)) or {}
        inactive = runtime.get("inactive") or {}
        patterns = {}
        for key in catalog.PATTERNS:
            state = policy.pattern_state(key)
            reason = inactive.get(key) if isinstance(inactive, dict) else (key if key in inactive else None)
            state["inactive_low_fps"] = bool(reason) and state["effective"]
            state["inactive_reason"] = (reason if isinstance(reason, str) else "low_fps") if reason else None
            if not is_priv:
                state.pop("calibrated", None)
                state.pop("calibration_stale", None)
                state.pop("threshold", None)
            patterns[key] = state
        cam_entry: dict[str, Any] = {
            "camera_id": camera_id,
            "name": names.get(camera_id),
            "site_id": policy.site_id,
            "jurisdiction": policy.jurisdiction,
            "enabled": policy.settings.enabled,
            "sensitivity": policy.settings.sensitivity,
            "notice_required": policy.notice_required,
            "notice_acknowledged": policy.notice_acknowledged,
            "in_burst": False if (not is_priv and policy.settings.shadow) else bool(runtime.get("in_burst")),
            "patterns": patterns,
        }
        if is_priv:
            cam_entry["shadow"] = policy.settings.shadow
            cam_entry["dpia_on_file"] = policy.dpia_on_file
        cameras.append(cam_entry)
    active = (
        (
            await session.execute(
                select(PatternCalibration).where(
                    PatternCalibration.tenant_id == user.tenant_id, PatternCalibration.status == "active"
                )
            )
        ).scalars().all()
        if is_priv
        else []
    )
    provenance = (raw or {}).get("provenance") if inference["running"] else None
    return {
        "kill_switch": not config.patterns.enabled,
        "inference": inference,
        "stgcn": _stgcn_block(raw, config),
        "provenance": provenance if provenance in {"signed_off", PROVENANCE_PENDING} else PROVENANCE_PENDING,
        "model_id": catalog.MODEL_ID,
        "scorer_version": catalog.SCORER_VERSION,
        "cameras": cameras,
        "calibrations": [
            {"id": r.id, "site_id": r.site_id, "pattern": r.pattern, "kind": r.kind,
             "self_approved": bool(r.self_approved), "current": calibration_is_current(r),
             "activated_at": _iso(r.activated_at), "n_events": r.n_events}
            for r in active
        ] if is_priv else [],
    }


# ── camera settings ──────────────────────────────────────────────────────


class WeaponClassesBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    knife: bool | None = None
    scissors: bool | None = None
    baseball_bat: bool | None = None


class SettingsBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    shadow: bool | None = None
    sensitivity: Literal["low", "standard", "high"] | None = None
    patterns: dict[str, bool] | None = None
    weapon_classes: WeaponClassesBody | None = None
    venue_crowd: bool | None = None


class NoticeAckBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    notice_version: str = Field(min_length=1, max_length=32)


def _settings_response(camera: Camera, policy: CameraPolicy, row: PatternCameraSettings | None,
                       site: Site | None) -> dict[str, Any]:
    _jurisdiction, _restricted, region = classify_site(site, camera)
    return {
        "camera_id": camera.id,
        "camera_name": camera.name,
        "site_id": policy.site_id,
        "jurisdiction": policy.jurisdiction,
        "restricted": policy.restricted,
        "notice_required": policy.notice_required,
        "notice_acknowledged": policy.notice_acknowledged,
        "notice": (
            {"version": NOTICE_VERSION, "text": NOTICE_TEXT, "cite": EMPLOYEE_NOTICE_CITES.get(region or "")}
            if policy.notice_required else None
        ),
        "eu_notice_text": EU_NOTICE_TEXT if policy.jurisdiction == JURISDICTION_EU_UK else None,
        "dpia_on_file": policy.dpia_on_file,
        "owner": policy.owner,
        "effective": policy.settings.to_dict(),
        "patterns": {key: policy.pattern_state(key) for key in catalog.PATTERNS},
        "sensitivities": list(catalog.SENSITIVITIES),
        "shadow_pilot_suggested": row is None,
        "updated_at": _iso(row.updated_at) if row else None,
        "updated_by": row.updated_by if row else None,
    }


async def _settings_payload(session: AsyncSession, camera: Camera) -> dict[str, Any]:
    policy = await _policy(session, camera)
    row = await session.get(PatternCameraSettings, camera.id)
    site = await session.get(Site, camera.site_id) if camera.site_id else None
    return _settings_response(camera, policy, row, site)


@router.get("/cameras/{camera_id}/settings")
async def get_camera_settings(camera_id: int, user: User = Depends(get_current_user),
                              session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    camera = await _camera(session, user, camera_id)
    return await _settings_payload(session, camera)


def _summary(before: dict[str, Any], after: dict[str, Any]) -> str:
    parts = []
    for field_name in ("enabled", "shadow", "sensitivity", "venue_crowd"):
        if before[field_name] != after[field_name]:
            parts.append(f"{field_name.replace('_', ' ')}: {before[field_name]} -> {after[field_name]}")
    for key, value in after["patterns"].items():
        if before["patterns"].get(key) != value:
            parts.append(f"{catalog.display_label(key)}: {'on' if value else 'off'}")
    for key, value in after["weapon_classes"].items():
        if before["weapon_classes"].get(key) != value:
            parts.append(f"{key.replace('_', ' ')}-like objects: {'on' if value else 'off'}")
    return "; ".join(parts) or "no effective change"


@router.put("/cameras/{camera_id}/settings")
async def put_camera_settings(camera_id: int, body: SettingsBody, user: User = Depends(get_current_user),
                              session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    camera = await _camera(session, user, camera_id)
    policy = await _policy(session, camera)
    unknown = sorted(set(body.patterns or {}) - set(catalog.PATTERNS))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown patterns: {', '.join(unknown)}")
    before = {
        **policy.owner,
        "patterns": dict(policy.owner["patterns"]),
        "weapon_classes": dict(policy.owner["weapon_classes"]),
    }
    after = {
        "enabled": before["enabled"] if body.enabled is None else body.enabled,
        "shadow": before["shadow"] if body.shadow is None else body.shadow,
        "sensitivity": body.sensitivity or before["sensitivity"],
        "venue_crowd": before["venue_crowd"] if body.venue_crowd is None else body.venue_crowd,
        "patterns": {**before["patterns"], **(body.patterns or {})},
        "weapon_classes": {
            **before["weapon_classes"],
            **{k: v for k, v in (body.weapon_classes.model_dump() if body.weapon_classes else {}).items()
               if v is not None},
        },
    }
    for key, value in after["patterns"].items():
        if value and not before["patterns"].get(key, False):
            allowed, reason = policy.can_enable(key)
            if not allowed:
                raise HTTPException(
                    status_code=403,
                    detail={"code": reason, "reason": reason_text(reason), "pattern": key},
                )
    upgrade = is_upgrade(before, after)
    row = await session.get(PatternCameraSettings, camera.id)
    if row is None:
        row = PatternCameraSettings(camera_id=camera.id, tenant_id=camera.tenant_id)
        session.add(row)
    row.enabled = after["enabled"]
    row.shadow = after["shadow"]
    row.sensitivity = after["sensitivity"]
    row.venue_crowd = after["venue_crowd"]
    row.patterns_json = after["patterns"]
    row.weapon_classes_json = after["weapon_classes"]
    row.updated_by = user.id
    row.updated_at = datetime.now(timezone.utc)
    summary = _summary(before, after)
    await _audit(session, user, "patterns.settings_changed", "camera", camera.id,
                 {"before": before, "after": after, "kind": "upgrade" if upgrade else "downgrade"})
    await notify_owners_of_settings_change(
        session, tenant_id=user.tenant_id, camera_id=camera.id, actor=user,
        summary=f"{'Raised' if upgrade else 'Lowered'}: {summary}",
    )
    await session.commit()
    await _bump_settings_version()
    return await _settings_payload(session, camera)


@router.post("/cameras/{camera_id}/notice-ack")
async def acknowledge_notice(camera_id: int, body: NoticeAckBody, user: User = Depends(get_current_user),
                             session: AsyncSession = Depends(get_db_session)):
    require_tenant_owner(user)
    camera = await _camera(session, user, camera_id)
    if body.notice_version != NOTICE_VERSION:
        raise HTTPException(status_code=409, detail=f"The current notice version is {NOTICE_VERSION}")
    row = await session.get(PatternCameraSettings, camera.id)
    if row is None:
        row = PatternCameraSettings(camera_id=camera.id, tenant_id=camera.tenant_id)
        session.add(row)
    now = datetime.now(timezone.utc)
    row.notice_ack_at, row.notice_ack_user_id, row.notice_version = now, user.id, NOTICE_VERSION
    row.updated_by, row.updated_at = user.id, now
    await _audit(session, user, "patterns.notice_acknowledged", "camera", camera.id,
                 {"notice_version": NOTICE_VERSION, "user_id": user.id})
    await notify_owners_of_settings_change(
        session, tenant_id=user.tenant_id, camera_id=camera.id, actor=user,
        summary=f"Employee-monitoring notice acknowledged (version {NOTICE_VERSION})",
    )
    await session.commit()
    await _bump_settings_version()
    return await _settings_payload(session, camera)


# ── events ───────────────────────────────────────────────────────────────


def _signals(event: PatternEvent) -> list[dict[str, str]]:
    out = []
    for item in event.signals_json or []:
        if isinstance(item, dict) and item.get("name") in catalog.FEATURE_ALLOWLIST:
            out.append({"name": item["name"], "label": catalog.SIGNAL_LABELS.get(item["name"], item["name"]),
                        "level": str(item.get("level", "low"))})
    return out


async def _clip_exists(session: AsyncSession, event: PatternEvent) -> bool:
    if (await session.execute(select(PatternEventClip.id).where(PatternEventClip.event_id == event.id))).first():
        return True
    if event.alert_id is None:
        return False
    return (
        await session.execute(
            select(AlertClip.id).where(AlertClip.alert_id == event.alert_id, AlertClip.recording_status == "ready")
        )
    ).first() is not None


def _event_summary(event: PatternEvent, camera_name: str | None, has_clip: bool,
                   mine: str | None, feedback_count: int) -> dict[str, Any]:
    return {
        "id": event.id,
        "camera_id": event.camera_id,
        "camera_name": camera_name,
        "alert_id": event.alert_id,
        "pattern": event.pattern,
        "label": catalog.display_label(event.pattern),
        "stage": event.stage,
        "severity": event.severity,
        "score": event.score,
        "threshold": event.threshold,
        "calibrated": event.calibrated,
        "shadow": event.shadow,
        "delayed": event.delayed,
        "timeline_only": event.alert_id is None and not event.shadow,
        "signals": _signals(event),
        "group_size": event.group_size,
        "effective_fps": event.effective_fps,
        "sop_version": event.sop_version,
        "escalation_count": event.escalation_count,
        "created_at": _iso(event.created_at),
        "has_clip": has_clip,
        "clip_url": f"/api/patterns/events/{event.id}/clip" if has_clip else None,
        "feedback": {"mine": mine, "count": feedback_count},
    }


@router.get("/events")
async def list_events(
    camera_id: int | None = Query(None),
    pattern: str | None = Query(None),
    stage: str | None = Query(None),
    since: datetime | None = Query(None),
    shadow: bool | None = Query(None),
    before_id: int | None = Query(None, ge=1),
    limit: int = Query(50, ge=1, le=200),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    query = select(PatternEvent, Camera.name).join(Camera, Camera.id == PatternEvent.camera_id).where(
        PatternEvent.tenant_id == user.tenant_id, Camera.tenant_id == user.tenant_id
    )
    if not _privileged(user):
        query = query.where(PatternEvent.shadow.is_(False))
    elif shadow is not None:
        query = query.where(PatternEvent.shadow.is_(shadow))
    if camera_id is not None:
        query = query.where(PatternEvent.camera_id == camera_id)
    if pattern is not None:
        query = query.where(PatternEvent.pattern == pattern)
    if stage is not None:
        query = query.where(PatternEvent.stage == stage)
    if since is not None:
        since_naive = since.astimezone(timezone.utc).replace(tzinfo=None) if since.tzinfo else since
        query = query.where(PatternEvent.created_at >= since_naive)
    if before_id is not None:
        query = query.where(PatternEvent.id < before_id)
    rows = (await session.execute(query.order_by(PatternEvent.id.desc()).limit(limit))).all()
    ids = [event.id for event, _ in rows]
    clip_events: set[int] = set()
    alert_ids = {event.alert_id for event, _ in rows if event.alert_id}
    alert_clip: set[int] = set()
    mine: dict[int, str] = {}
    counts: dict[int, int] = {}
    if ids:
        clip_events = set(
            (await session.execute(select(PatternEventClip.event_id).where(PatternEventClip.event_id.in_(ids))))
            .scalars().all()
        )
        if alert_ids:
            alert_clip = set(
                (
                    await session.execute(
                        select(AlertClip.alert_id).where(
                            AlertClip.alert_id.in_(alert_ids), AlertClip.recording_status == "ready"
                        )
                    )
                ).scalars().all()
            )
        for event_id, user_id, label in (
            await session.execute(
                select(PatternFeedback.event_id, PatternFeedback.user_id, PatternFeedback.label).where(
                    PatternFeedback.event_id.in_(ids), PatternFeedback.tenant_id == user.tenant_id
                )
            )
        ).all():
            counts[event_id] = counts.get(event_id, 0) + 1
            if user_id == user.id:
                mine[event_id] = label
    events = [
        _event_summary(
            event, name, event.id in clip_events or (event.alert_id in alert_clip), mine.get(event.id),
            counts.get(event.id, 0),
        )
        for event, name in rows
    ]
    return {"events": events, "next_before_id": ids[-1] if len(ids) == limit else None}


async def _site_for_camera(session: AsyncSession, camera: Camera | None) -> Site | None:
    if camera is None or camera.site_id is None:
        return None
    site = await session.get(Site, camera.site_id)
    return site if site is not None and site.tenant_id == camera.tenant_id else None


async def _sop_texts(session: AsyncSession, site: Site | None) -> tuple[dict[str, str], int]:
    texts = dict(catalog.DEFAULT_SOPS)
    version = 0
    if site is not None:
        settings = await session.get(PatternSiteSettings, site.id)
        if settings is not None:
            version = int(settings.sop_version or 0)
            for stage, text in (settings.sop_json or {}).items():
                if stage in texts and isinstance(text, str):
                    texts[stage] = text
    return texts, version


@router.get("/events/{event_id}")
async def get_event(event_id: int, user: User = Depends(get_current_user),
                    session: AsyncSession = Depends(get_db_session)):
    event = await _event(session, user, event_id)
    camera = (
        await session.execute(
            select(Camera).where(
                Camera.id == event.camera_id,
                Camera.tenant_id == user.tenant_id,
                Camera.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    site = await _site_for_camera(session, camera)
    texts, version = await _sop_texts(session, site)
    feedback_rows = (
        await session.execute(
            select(PatternFeedback).where(
                PatternFeedback.event_id == event.id, PatternFeedback.tenant_id == user.tenant_id
            ).order_by(PatternFeedback.id)
        )
    ).scalars().all()
    mine = next((f.label for f in feedback_rows if f.user_id == user.id), None)
    detail = _event_summary(
        event, camera.name if camera else None, await _clip_exists(session, event), mine, len(feedback_rows)
    )
    detail["model"] = event.model
    detail["scorer_version"] = event.scorer_version
    detail["sop"] = {
        "stage": event.stage,
        "text": texts.get(event.stage, ""),
        "footer": catalog.SOP_FOOTER,
        "version": event.sop_version,
        "current_version": version,
    }
    confirmed = None
    if site is not None:
        active = (
            await session.execute(
                select(PatternCalibration).where(
                    PatternCalibration.tenant_id == user.tenant_id, PatternCalibration.site_id == site.id,
                    PatternCalibration.pattern == event.pattern, PatternCalibration.status == "active",
                )
            )
        ).scalars().first()
        if active is not None and calibration_is_current(active) and active.n_events:
            rate = round(100 * active.n_pos / active.n_events)
            confirmed = {
                "text": f"≈{rate}% of similar alerts were confirmed",
                "n": active.n_events,
                "date": _iso(active.activated_at),
            }
    detail["confirmed_rate"] = confirmed
    if _privileged(user):
        detail["features"] = {k: v for k, v in (event.features_json or {}).items() if k in catalog.FEATURE_ALLOWLIST}
        detail["feedback_entries"] = [
            {"label": f.label, "reason_code": f.reason_code, "reviewer_role": f.reviewer_role,
             "created_at": _iso(f.created_at), "mine": f.user_id == user.id}
            for f in feedback_rows
        ]
        resolved = cal.resolve_label([(f.label, f.reviewer_role) for f in feedback_rows])
        detail["resolved_label"] = resolved[0] if resolved else None
    return detail


def _inside_clips(path: str, tenant_id: int) -> Path | None:
    root = (Path(load_config().storage.clips_dir) / str(tenant_id)).resolve()
    raw = Path(path)
    try:
        if raw.is_symlink():
            return None
        resolved = raw.resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
        cur = raw
        while cur != cur.parent:
            if cur.is_symlink():
                return None
            if cur.resolve() == root:
                break
            cur = cur.parent
        return resolved
    except OSError:
        return None


@router.get("/events/{event_id}/clip")
async def get_event_clip(event_id: int, user: User = Depends(get_current_user),
                         session: AsyncSession = Depends(get_db_session)):
    event = await _event(session, user, event_id)
    paths: list[str] = list(
        (
            await session.execute(
                select(PatternEventClip.path).where(PatternEventClip.event_id == event.id)
                .order_by(PatternEventClip.id.desc())
            )
        ).scalars().all()
    )
    if event.alert_id is not None:
        paths += list(
            (
                await session.execute(
                    select(AlertClip.file_path).where(
                        AlertClip.alert_id == event.alert_id, AlertClip.recording_status == "ready"
                    ).order_by(AlertClip.id.desc())
                )
            ).scalars().all()
        )
    for path in paths:
        resolved = _inside_clips(path, user.tenant_id)
        if resolved is not None:
            return FileResponse(
                resolved, media_type="video/mp4",
                headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"},
            )
    raise HTTPException(status_code=404, detail="No clip for this event")


class FeedbackBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: Literal["true_escalated", "true_resolved", "false_benign", "unsure"]
    reason_code: Literal[
        "play", "hug", "sport", "staff", "dance", "other", "person_ok", "assistance_given", "exclusion_zone_missed"
    ] | None = None


@router.post("/events/{event_id}/feedback")
async def post_feedback(event_id: int, body: FeedbackBody, user: User = Depends(get_current_user),
                        session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    event = await _event(session, user, event_id)
    welfare = event.pattern == "person_down"
    if body.reason_code is not None and (body.reason_code in catalog.WELFARE_REASON_CODES) != welfare:
        raise HTTPException(status_code=422, detail="This reason code does not apply to this kind of event")
    row = (
        await session.execute(
            select(PatternFeedback).where(PatternFeedback.event_id == event.id, PatternFeedback.user_id == user.id)
        )
    ).scalar_one_or_none()
    if row is None:
        row = PatternFeedback(tenant_id=user.tenant_id, event_id=event.id, user_id=user.id, label=body.label,
                              reason_code=body.reason_code, reviewer_role=user.role)
        session.add(row)
    else:
        row.label, row.reason_code, row.reviewer_role = body.label, body.reason_code, user.role
        row.created_at = datetime.now(timezone.utc)
    await session.flush()
    await _audit(session, user, "patterns.feedback", "pattern_event", event.id,
                 {"label": body.label, "reason_code": body.reason_code, "reviewer_role": user.role})
    reviews = (
        await session.execute(
            select(PatternFeedback.label, PatternFeedback.reviewer_role).where(PatternFeedback.event_id == event.id)
        )
    ).all()
    await session.commit()
    resolved = cal.resolve_label([(label, role) for label, role in reviews])
    return {"event_id": event.id, "label": body.label, "reason_code": body.reason_code,
            "reviewer_role": user.role, "resolved_label": resolved[0] if resolved else None}


# ── site SOP ─────────────────────────────────────────────────────────────


class SopBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    stages: dict[str, str | None]


def _clean_sop(text: str) -> str:
    text = _CONTROL.sub("", text.replace("\r\n", "\n")).strip()
    if len(text.encode("utf-8")) > catalog.SOP_MAX_CHARS:
        raise HTTPException(status_code=422, detail=f"Each SOP is limited to {catalog.SOP_MAX_CHARS} bytes")
    if catalog.SOP_FOOTER in text:
        text = text.replace(catalog.SOP_FOOTER, "").strip()  # the footer is added on read, never stored
    return text


def _text_html(text: str) -> str:
    return escape(text).replace("\n", "<br>")


async def _sop_payload(session: AsyncSession, site: Site) -> dict[str, Any]:
    settings = await session.get(PatternSiteSettings, site.id)
    stored = (settings.sop_json or {}) if settings else {}
    stages = {}
    for stage, default in catalog.DEFAULT_SOPS.items():
        text = stored.get(stage) if isinstance(stored.get(stage), str) else None
        value = text if text is not None else default
        stages[stage] = {"text": value, "text_html": _text_html(value), "default": text is None}
    return {
        "site_id": site.id,
        "version": int(settings.sop_version or 0) if settings else 0,
        "stages": stages,
        "footer": catalog.SOP_FOOTER,
        "footer_editable": False,
        "max_bytes": catalog.SOP_MAX_CHARS,
        "updated_at": _iso(settings.updated_at) if settings else None,
    }


@router.get("/sites/{site_id}/sop")
async def get_sop(site_id: int, user: User = Depends(get_current_user),
                  session: AsyncSession = Depends(get_db_session)):
    site = await _site(session, user, site_id)
    return await _sop_payload(session, site)


async def _site_settings(session: AsyncSession, site: Site) -> PatternSiteSettings:
    settings = await session.get(PatternSiteSettings, site.id)
    if settings is None:
        settings = PatternSiteSettings(site_id=site.id, tenant_id=site.tenant_id, sop_json={}, sop_version=0)
        session.add(settings)
        await session.flush()
    return settings


@router.put("/sites/{site_id}/sop")
async def put_sop(site_id: int, body: SopBody, user: User = Depends(get_current_user),
                  session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    site = await _site(session, user, site_id)
    unknown = sorted(set(body.stages) - set(catalog.DEFAULT_SOPS))
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown stages: {', '.join(unknown)}")
    settings = await _site_settings(session, site)
    texts = dict(settings.sop_json or {})
    for stage, text in body.stages.items():
        if text is None:
            texts.pop(stage, None)
        else:
            cleaned = _clean_sop(text)
            if cleaned:
                texts[stage] = cleaned
            else:
                texts.pop(stage, None)
    settings.sop_json = texts
    settings.sop_version = int(settings.sop_version or 0) + 1
    settings.updated_by, settings.updated_at = user.id, datetime.now(timezone.utc)
    await _audit(session, user, "patterns.sop_changed", "site", site.id,
                 {"version": settings.sop_version, "stages": texts})
    await notify_owners_of_settings_change(
        session, tenant_id=user.tenant_id, camera_id=None, actor=user,
        summary=f"Site SOP updated (version {settings.sop_version})",
    )
    await session.commit()
    return await _sop_payload(session, site)


# ── sampling and DPIA ────────────────────────────────────────────────────


def _site_is_eu_uk(site: Site) -> bool:
    from sentinel.compliance.jurisdictions import normalize_country  # noqa: PLC0415
    from sentinel.patterns.policy import EU_UK_COUNTRIES  # noqa: PLC0415

    return normalize_country(site.country) in EU_UK_COUNTRIES


async def _latest_dpia(session: AsyncSession, site: Site) -> PatternDpiaDocument | None:
    return (
        await session.execute(
            select(PatternDpiaDocument).where(
                PatternDpiaDocument.site_id == site.id, PatternDpiaDocument.tenant_id == site.tenant_id
            ).order_by(PatternDpiaDocument.id.desc())
        )
    ).scalars().first()


def _dpia_dict(doc: PatternDpiaDocument | None) -> dict[str, Any] | None:
    if doc is None:
        return None
    return {"id": doc.id, "site_id": doc.site_id, "sha256": doc.sha256, "size": doc.size,
            "uploaded_by": doc.uploaded_by, "uploaded_at": _iso(doc.uploaded_at)}


async def _sampling_payload(session: AsyncSession, site: Site) -> dict[str, Any]:
    settings = await session.get(PatternSiteSettings, site.id)
    camera_ids = select(Camera.id).where(Camera.site_id == site.id, Camera.tenant_id == site.tenant_id)
    stored = (
        await session.execute(
            select(func.count(PatternFeatureSample.id)).where(
                PatternFeatureSample.tenant_id == site.tenant_id, PatternFeatureSample.camera_id.in_(camera_ids)
            )
        )
    ).scalar_one()
    doc = await _latest_dpia(session, site)
    eu = _site_is_eu_uk(site)
    return {
        "site_id": site.id,
        "sampling_opt_in": bool(settings and settings.sampling_opt_in),
        "dpia_required": eu,
        "dpia_on_file": doc is not None,
        "dpia": _dpia_dict(doc),
        "samples_stored": int(stored or 0),
        "max_age_days": 30,
        "policy_text": (
            "Derived movement measurements (no images, no identities) from randomly sampled moments are "
            "kept for up to 30 days to calibrate alerts for this site, and deleted when a calibration "
            "is approved." + (" Covered by the uploaded DPIA." if eu else "")
        ) if settings and settings.sampling_opt_in else None,
    }


class SamplingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    opt_in: bool


@router.get("/sites/{site_id}/sampling")
async def get_sampling(site_id: int, user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    site = await _site(session, user, site_id)
    return await _sampling_payload(session, site)


@router.put("/sites/{site_id}/sampling")
async def put_sampling(site_id: int, body: SamplingBody, user: User = Depends(get_current_user),
                       session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    site = await _site(session, user, site_id)
    if body.opt_in and _site_is_eu_uk(site) and await _latest_dpia(session, site) is None:
        raise HTTPException(status_code=403, detail={"code": R_DPIA_REQUIRED, "reason": reason_text(R_DPIA_REQUIRED)})
    settings = await _site_settings(session, site)
    before = bool(settings.sampling_opt_in)
    settings.sampling_opt_in = body.opt_in
    settings.updated_by, settings.updated_at = user.id, datetime.now(timezone.utc)
    purged = 0
    if before and not body.opt_in:
        purged = await purge_site_samples(session, tenant_id=site.tenant_id, site_id=site.id)
    await _audit(session, user, "patterns.sampling_changed", "site", site.id,
                 {"before": before, "after": body.opt_in})
    if purged:
        await _audit(session, user, "patterns.samples_purged", "site", site.id,
                     {"count": purged, "reason": "sampling turned off"})
    await notify_owners_of_settings_change(
        session, tenant_id=user.tenant_id, camera_id=None, actor=user,
        summary=f"Calibration sampling turned {'on' if body.opt_in else 'off'}",
    )
    await session.commit()
    return await _sampling_payload(session, site)


@router.post("/sites/{site_id}/dpia", status_code=201)
async def upload_dpia(site_id: int, file: UploadFile = File(...), user: User = Depends(get_current_user),
                      session: AsyncSession = Depends(get_db_session)):
    require_tenant_owner(user)
    site = await _site(session, user, site_id)
    data = await file.read(DPIA_MAX_BYTES + 1)
    if len(data) > DPIA_MAX_BYTES:
        raise HTTPException(status_code=413, detail="The DPIA must be 10 MB or smaller")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="The DPIA must be a PDF document")
    digest = hashlib.sha256(data).hexdigest()
    directory = dpia_root() / str(user.tenant_id)
    path = directory / f"{secrets.token_hex(16)}.pdf"

    def _write_dpia_sync() -> None:
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)

    await asyncio.to_thread(_write_dpia_sync)
    doc = PatternDpiaDocument(tenant_id=user.tenant_id, site_id=site.id, path=str(path), sha256=digest,
                              size=len(data), uploaded_by=user.id, uploaded_at=datetime.now(timezone.utc))
    session.add(doc)
    await session.flush()
    await _audit(session, user, "patterns.dpia_uploaded", "site", site.id,
                 {"dpia_id": doc.id, "sha256": digest, "size": len(data)})
    try:
        await session.commit()
    except Exception:
        await asyncio.to_thread(path.unlink, True)
        raise
    return _dpia_dict(doc)


@router.get("/sites/{site_id}/dpia")
async def download_dpia(site_id: int, user: User = Depends(get_current_user),
                        session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    site = await _site(session, user, site_id)
    doc = await _latest_dpia(session, site)
    if doc is None:
        raise HTTPException(status_code=404, detail="No DPIA on file for this site")

    def _read_dpia_sync() -> bytes | None:
        root = (dpia_root() / str(user.tenant_id)).resolve()
        raw_p = Path(doc.path)
        if raw_p.is_symlink():
            return None
        resolved = raw_p.resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
        return resolved.read_bytes()

    pdf_bytes = await asyncio.to_thread(_read_dpia_sync)
    if pdf_bytes is None:
        raise HTTPException(status_code=404, detail="No DPIA on file for this site")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'attachment; filename="dpia-site-{site.id}.pdf"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )


# ── calibration ──────────────────────────────────────────────────────────


@router.get("/calibration")
async def get_calibration(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    stats = await cal.camera_statistics(session, user.tenant_id)
    rows = (
        await session.execute(
            select(PatternCalibration).where(PatternCalibration.tenant_id == user.tenant_id)
            .order_by(PatternCalibration.id.desc()).limit(200)
        )
    ).scalars().all()
    last_refit = max((r.activated_at for r in rows if r.activated_at), default=None)
    return {
        "model_id": catalog.MODEL_ID,
        "scorer_version": catalog.SCORER_VERSION,
        "cameras": [stats[k] for k in sorted(stats)],
        "calibrations": [_calibration_dict(r) for r in rows],
        "last_refit_at": _iso(last_refit),
        "requirements": {
            "min_events": cal.MIN_EVENTS, "min_positives": cal.MIN_POSITIVES,
            "full_min_positives": cal.FULL_MIN_POSITIVES, "full_min_negatives": cal.FULL_MIN_NEGATIVES,
            "fairness_min_camera_hours": cal.FAIRNESS_MIN_HOURS,
        },
        "notes": [
            "Feedback on alerts calibrates precision, not recall.",
            "Sampled moments (opt-in) are presumed negatives.",
            "Welfare checks are excluded from alert counts and fairness statistics.",
        ],
    }


class ProposeBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site_id: int
    pattern: str
    use_samples: bool = False


async def _calibration_row(session: AsyncSession, user: User, calibration_id: int) -> PatternCalibration:
    row = (
        await session.execute(
            select(PatternCalibration).where(
                PatternCalibration.id == calibration_id, PatternCalibration.tenant_id == user.tenant_id
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Calibration not found")
    return row


@router.post("/calibration/propose", status_code=201)
async def propose(body: ProposeBody, user: User = Depends(get_current_user),
                  session: AsyncSession = Depends(get_db_session)):
    require_owner_or_admin(user)
    site = await _site(session, user, body.site_id)
    if body.pattern not in catalog.PATTERNS:
        raise HTTPException(status_code=422, detail="Unknown pattern")
    if "tenant_id" in inspect.signature(cal.invalidate_stale_calibrations).parameters:
        await cal.invalidate_stale_calibrations(session, tenant_id=user.tenant_id)
    else:
        await session.execute(
            update(PatternCalibration)
            .where(
                PatternCalibration.tenant_id == user.tenant_id,
                PatternCalibration.status == "proposed",
                (PatternCalibration.model != catalog.MODEL_ID)
                | (PatternCalibration.scorer_version != catalog.SCORER_VERSION),
            )
            .values(status="stale")
        )
    try:
        row = await cal.propose_calibration(session, tenant_id=user.tenant_id, site_id=site.id,
                                            pattern=body.pattern, user=user, use_samples=body.use_samples)
    except cal.CalibrationError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await _audit(session, user, "patterns.calibration_proposed", "pattern_calibration", row.id,
                 {"site_id": site.id, "pattern": row.pattern, "kind": row.kind, "n_events": row.n_events,
                  "n_pos": row.n_pos, "n_neg": row.n_neg})
    await session.commit()
    return _calibration_dict(row)


@router.post("/calibration/{calibration_id}/approve")
async def approve(calibration_id: int, user: User = Depends(get_current_user),
                  session: AsyncSession = Depends(get_db_session)):
    require_tenant_owner(user)
    row = await _calibration_row(session, user, calibration_id)
    try:
        purged = await cal.approve_calibration(session, row, user)
    except cal.CalibrationError as exc:
        code = 403 if "different owner" in str(exc) else 409
        if row.status == "stale":
            await _audit(session, user, "patterns.calibration_stale", "pattern_calibration", row.id, {})
            await session.commit()
        raise HTTPException(status_code=code, detail=str(exc)) from exc
    await _audit(session, user, "patterns.calibration_approved", "pattern_calibration", row.id,
                 {"site_id": row.site_id, "pattern": row.pattern, "self_approved": row.self_approved,
                  "proposed_by": row.proposed_by})
    if purged:
        await _audit(session, user, "patterns.samples_purged", "site", row.site_id,
                     {"count": purged, "pattern": row.pattern, "reason": "refit activated"})
    await session.commit()
    await _bump_settings_version()
    return _calibration_dict(row)


@router.post("/calibration/{calibration_id}/reject")
async def reject(calibration_id: int, user: User = Depends(get_current_user),
                 session: AsyncSession = Depends(get_db_session)):
    require_tenant_owner(user)
    row = await _calibration_row(session, user, calibration_id)
    try:
        cal.reject_calibration(row, user)
    except cal.CalibrationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await _audit(session, user, "patterns.calibration_rejected", "pattern_calibration", row.id,
                 {"site_id": row.site_id, "pattern": row.pattern})
    await session.commit()
    return _calibration_dict(row)


@router.post("/calibration/{calibration_id}/rollback")
async def rollback(calibration_id: int, user: User = Depends(get_current_user),
                   session: AsyncSession = Depends(get_db_session)):
    require_tenant_owner(user)
    row = await _calibration_row(session, user, calibration_id)
    try:
        cal.rollback_calibration(row, user)
    except cal.CalibrationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    await _audit(session, user, "patterns.calibration_rolled_back", "pattern_calibration", row.id,
                 {"site_id": row.site_id, "pattern": row.pattern})
    await session.commit()
    await _bump_settings_version()
    return _calibration_dict(row)


from sentinel.api.risk import router as _risk_router  # noqa: E402

router.include_router(_risk_router)
