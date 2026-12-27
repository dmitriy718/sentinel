"""Incident API — group alerts into investigation timelines with CSV export."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import load_config
from sentinel.footage.changes import change_request_response, create_change_request
from sentinel.api.deps import (
    get_current_user,
    get_db_session,
    require_owner_or_admin,
    require_write_access,
)
from sentinel.api.alerts import _media_url
from sentinel.middleware.rate_limit import enforce_rate_limit
from sentinel.gpu_runtime.coordinator import GPUWorkerCoordinator
from sentinel.gpu_runtime.vram_ledger import (
    LEDGER_REDIS_KEY,
    VRAMAllocationError,
    VRAMLedger,
    get_default_vram_ledger,
)
from sentinel.inference.gpu import STATUS_KEY
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.camera import Camera
from sentinel.models.incident import Incident, IncidentAlert
from sentinel.models.user import User
from sentinel.services.edge_vlm import EdgeVLMTriageService
from sentinel.services.incident_frames import load_incident_retained_frames
from sentinel.utils.export import csv_safe
from sentinel.utils.tenant_scope import get_tenant_entity, tenant_select

logger = logging.getLogger("sentinel.api.incidents")
router = APIRouter(prefix="/api/incidents", tags=["incidents"])
_EXPORT_LIMIT = 5_000


class IncidentCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10_000)
    alert_ids: list[int] = Field(default_factory=list, max_length=500)


class IncidentUpdate(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=10_000)
    status: str | None = None  # open, investigating, closed


class IncidentAddAlerts(BaseModel):
    alert_ids: list[int] = Field(min_length=1, max_length=500)


class AlertInIncident(BaseModel):
    id: int
    alert_type: str
    severity: str
    confidence: float
    camera_id: int | None
    created_at: str
    thumbnail_path: str | None = None

    model_config = ConfigDict(from_attributes=True)


class IncidentResponse(BaseModel):
    id: int
    title: str
    description: str | None
    status: str
    severity: str
    alert_ids: list[int]
    camera_ids: list[int]
    alert_count: int
    created_at: str
    updated_at: str
    closed_at: str | None
    vlm_summary: dict | None = None

    model_config = ConfigDict(from_attributes=True)


class IncidentListResponse(BaseModel):
    items: list[IncidentResponse]
    total: int
    limit: int
    offset: int


class IncidentDetailResponse(IncidentResponse):
    alerts: list[AlertInIncident]


@router.post("", response_model=IncidentResponse, status_code=status.HTTP_201_CREATED)
async def create_incident(
    body: IncidentCreate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    requested_ids = sorted(set(body.alert_ids))
    if len(requested_ids) != len(body.alert_ids):
        raise HTTPException(status_code=422, detail="Duplicate alert IDs are not allowed")

    # Validate alert IDs belong to tenant
    camera_ids = set()
    severity = "low"
    severity_order = {"critical": 4, "high": 3, "medium": 2, "low": 1, "info": 0}

    if requested_ids:
        result = await session.execute(
            tenant_select(Alert, user.tenant_id, Alert.id.in_(requested_ids))
        )
        alerts = result.scalars().all()
        if len(alerts) != len(requested_ids):
            raise HTTPException(status_code=400, detail="Some alert IDs not found")

        for alert in alerts:
            if alert.camera_id:
                camera_ids.add(alert.camera_id)
            if severity_order.get(alert.severity, 0) > severity_order.get(severity, 0):
                severity = alert.severity

    incident = Incident(
        tenant_id=user.tenant_id,
        title=body.title,
        description=body.description,
        alert_ids=requested_ids,
        camera_ids=sorted(camera_ids),
        severity=severity,
    )
    session.add(incident)
    await session.flush()
    session.add_all(
        IncidentAlert(incident_id=incident.id, alert_id=alert_id)
        for alert_id in requested_ids
    )
    await session.commit()
    await session.refresh(incident)
    return _to_response(incident, alert_ids=requested_ids)


@router.get("", response_model=IncidentListResponse)
async def list_incidents(
    status_filter: str | None = Query(None, alias="status"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    base_filter = tenant_select(Incident, user.tenant_id)
    if status_filter:
        base_filter = base_filter.where(Incident.status == status_filter)

    # Get total count for pagination
    count_query = select(func.count()).select_from(base_filter.subquery())
    total = (await session.execute(count_query)).scalar() or 0

    query = base_filter.order_by(Incident.created_at.desc()).limit(limit).offset(offset)
    result = await session.execute(query)
    incidents = result.scalars().all()
    membership = await _incident_memberships(
        [incident.id for incident in incidents], session
    )
    items = [
        _to_response(incident, alert_ids=membership.get(incident.id, []))
        for incident in incidents
    ]

    return IncidentListResponse(items=items, total=total, limit=limit, offset=offset)


@router.get("/export")
async def export_incidents(
    format: str = Query("csv", pattern="^csv$"),
    start: Optional[datetime] = Query(None),
    end: Optional[datetime] = Query(None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Export incidents as CSV with optional date range filtering."""
    if start is not None and end is not None:
        if end < start:
            raise HTTPException(status_code=400, detail="end must be after start")
        if end - start > timedelta(days=366):
            raise HTTPException(
                status_code=400,
                detail="Export date range cannot exceed 366 days",
            )
    query = tenant_select(Incident, user.tenant_id)
    if start is not None:
        query = query.where(Incident.created_at >= start)
    if end is not None:
        query = query.where(Incident.created_at <= end)
    query = query.order_by(Incident.created_at.desc()).limit(_EXPORT_LIMIT + 1)

    result = await session.execute(query)
    incidents = result.scalars().all()
    if len(incidents) > _EXPORT_LIMIT:
        raise HTTPException(
            status_code=413,
            detail=(
                f"Export exceeds {_EXPORT_LIMIT} rows; choose a smaller date range"
            ),
        )

    membership = await _incident_memberships(
        [incident.id for incident in incidents], session
    )
    all_alert_ids = {
        alert_id
        for alert_ids in membership.values()
        for alert_id in alert_ids
    }

    # Build camera name lookup from alerts (strictly tenant-scoped)
    camera_names: dict[int, str] = {}
    if all_alert_ids:
        alert_result = await session.execute(
            tenant_select(Alert, user.tenant_id, Alert.id.in_(all_alert_ids))
        )
        cam_ids = {
            a.camera_id for a in alert_result.scalars().all() if a.camera_id is not None
        }
        if cam_ids:
            cam_result = await session.execute(
                tenant_select(Camera, user.tenant_id, Camera.id.in_(cam_ids))
            )
            camera_names = {c.id: c.name for c in cam_result.scalars().all()}

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "timestamp", "title", "status", "severity",
        "alert_count", "camera_names", "closed_at",
    ])

    for inc in incidents:
        # Resolve camera names for this incident
        inc_camera_names = [
            camera_names[cid] for cid in (inc.camera_ids or []) if cid in camera_names
        ]
        writer.writerow([
            csv_safe(inc.created_at.isoformat() if inc.created_at else ""),
            csv_safe(inc.title),
            csv_safe(inc.status),
            csv_safe(inc.severity),
            len(membership.get(inc.id, [])),
            csv_safe("; ".join(inc_camera_names)),
            csv_safe(inc.closed_at.isoformat() if inc.closed_at else ""),
        ])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=incidents_export.csv"},
    )


@router.get("/{incident_id}", response_model=IncidentDetailResponse)
async def get_incident(
    incident_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    incident = await _get_incident(incident_id, user.tenant_id, session)

    # Fetch full alert details with batch clip loading
    alerts_detail = []
    membership = await _incident_memberships([incident.id], session)
    incident_alert_ids = membership.get(incident.id, [])
    if incident_alert_ids:
        result = await session.execute(
            tenant_select(Alert, user.tenant_id, Alert.id.in_(incident_alert_ids))
        )
        fetched_alerts = result.scalars().all()

        # Batch-load clips for all alerts to avoid N+1 queries
        alert_ids = [a.id for a in fetched_alerts]
        clip_map: dict[int, AlertClip] = {}
        if alert_ids:
            clip_result = await session.execute(
                select(AlertClip).where(AlertClip.alert_id.in_(alert_ids))
            )
            for clip in clip_result.scalars().all():
                clip_map[clip.alert_id] = clip

        for alert in fetched_alerts:
            clip = clip_map.get(alert.id)
            alerts_detail.append(AlertInIncident(
                id=alert.id,
                alert_type=alert.alert_type,
                severity=alert.severity,
                confidence=alert.confidence,
                camera_id=alert.camera_id,
                created_at=alert.created_at.isoformat() if alert.created_at else "",
                thumbnail_path=(
                    _media_url(alert.id, "thumbnail", clip.thumbnail_path)
                    if clip
                    else None
                ),
            ))

    # Sort by created_at for timeline order
    alerts_detail.sort(key=lambda a: a.created_at)

    resp = _to_response(incident, alert_ids=incident_alert_ids)
    resp["alerts"] = alerts_detail
    return resp


@router.patch("/{incident_id}", response_model=IncidentResponse)
async def update_incident(
    incident_id: int,
    body: IncidentUpdate,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    incident = await _get_incident(incident_id, user.tenant_id, session)

    if body.title is not None:
        incident.title = body.title
    if body.description is not None:
        incident.description = body.description
    if body.status is not None:
        if body.status not in ("open", "investigating", "closed"):
            raise HTTPException(status_code=400, detail="Invalid status")
        incident.status = body.status
        if body.status == "closed":
            incident.closed_at = datetime.now(timezone.utc)
        else:
            incident.closed_at = None

    await session.commit()
    await session.refresh(incident)
    memberships = await _incident_memberships([incident.id], session)
    return _to_response(incident, alert_ids=memberships.get(incident.id, []))


@router.post("/{incident_id}/alerts", response_model=IncidentResponse)
async def add_alerts_to_incident(
    incident_id: int,
    body: IncidentAddAlerts,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    require_write_access(user)
    incident = await _get_incident(incident_id, user.tenant_id, session)
    requested_ids = sorted(set(body.alert_ids))
    if len(requested_ids) != len(body.alert_ids):
        raise HTTPException(status_code=422, detail="Duplicate alert IDs are not allowed")

    # Validate new alerts
    result = await session.execute(
        tenant_select(Alert, user.tenant_id, Alert.id.in_(requested_ids))
    )
    alerts = result.scalars().all()
    if len(alerts) != len(requested_ids):
        raise HTTPException(status_code=400, detail="Some alert IDs not found")

    memberships = await _incident_memberships([incident.id], session)
    existing_ids = set(memberships.get(incident.id, []))
    camera_ids = set(incident.camera_ids or [])

    for alert in alerts:
        if alert.id not in existing_ids:
            session.add(
                IncidentAlert(incident_id=incident.id, alert_id=alert.id)
            )
            existing_ids.add(alert.id)
        if alert.camera_id:
            camera_ids.add(alert.camera_id)

    incident.alert_ids = sorted(existing_ids)
    incident.camera_ids = sorted(camera_ids)

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="One or more alerts are already attached to this incident",
        ) from exc
    await session.refresh(incident)
    return _to_response(incident, alert_ids=sorted(existing_ids))


@router.delete("/{incident_id}", status_code=status.HTTP_202_ACCEPTED)
async def delete_incident(
    incident_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Request incident deletion (owner dual control).

    Deleting an incident removes its clips' protection from retention, so it is
    a footage change executed by Sentinel's worker after owner approval.
    """
    await _get_incident(incident_id, user.tenant_id, session)
    request = await create_change_request(
        session, user, "incident.delete", {"incident_id": incident_id}
    )
    await session.commit()
    return await change_request_response(session, request)


def get_vlm_triage_service() -> EdgeVLMTriageService | None:
    """Optional dependency hook allowing tests or runtimes to inject a VLM service."""
    return None


def _parse_vlm_summary(raw: Any) -> dict[str, Any] | None:
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _connect_vlm_redis(config: Any) -> Any | None:
    """Connect a short-timeout sync Redis client for cross-process GPU coordination."""
    redis_url = getattr(getattr(config, "redis", None), "url", None)
    if not redis_url:
        return None
    try:
        import redis as redis_sync

        client = redis_sync.Redis.from_url(
            str(redis_url),
            socket_connect_timeout=0.5,
            socket_timeout=1.0,
        )
        client.ping()
        return client
    except Exception:
        return None


def _build_cross_process_vram_ledger(
    base_ledger: VRAMLedger,
    redis_client: Any | None,
) -> tuple[VRAMLedger, str, int]:
    """Hydrate a VRAMLedger reflecting host GPU total memory and cross-process Redis leases."""
    device_index = int(getattr(base_ledger, "device_index", 0))
    gpu_uuid = f"gpu-{device_index}"
    if redis_client is None:
        return base_ledger, gpu_uuid, device_index

    published_snap: dict[str, Any] | None = None
    try:
        raw_snap = redis_client.get(LEDGER_REDIS_KEY)
        if raw_snap:
            parsed = json.loads(
                raw_snap.decode("utf-8") if isinstance(raw_snap, bytes) else raw_snap
            )
            if isinstance(parsed, dict):
                published_snap = parsed
    except Exception:
        published_snap = None

    status_gpu: dict[str, Any] | None = None
    if published_snap is None:
        try:
            raw_status = redis_client.get(STATUS_KEY)
            if raw_status:
                parsed_status = json.loads(
                    raw_status.decode("utf-8") if isinstance(raw_status, bytes) else raw_status
                )
                if isinstance(parsed_status, dict) and isinstance(parsed_status.get("gpu"), dict):
                    status_gpu = parsed_status["gpu"]
        except Exception:
            status_gpu = None

    if published_snap is not None and published_snap.get("device_index") is not None:
        try:
            device_index = int(published_snap["device_index"])
        except (TypeError, ValueError):
            pass
    elif status_gpu is not None and status_gpu.get("device_index") is not None:
        try:
            device_index = int(status_gpu["device_index"])
        except (TypeError, ValueError):
            pass
    gpu_uuid = f"gpu-{device_index}"

    live_leases: dict[str, dict[str, Any]] = {}
    try:
        live_leases = base_ledger.read_redis_leases(redis_client, gpu_uuid=gpu_uuid)
    except Exception:
        live_leases = {}

    if published_snap is None and status_gpu is None and not live_leases:
        return base_ledger, gpu_uuid, device_index

    total_mb = int(base_ledger.total_memory_mb)
    if published_snap is not None and published_snap.get("total_memory_mb") is not None:
        try:
            total_mb = int(published_snap["total_memory_mb"])
        except (TypeError, ValueError):
            pass
    elif status_gpu is not None and status_gpu.get("total_memory_mb") is not None:
        try:
            total_mb = int(status_gpu["total_memory_mb"])
        except (TypeError, ValueError):
            pass

    owner_id = (
        str(published_snap["owner_id"])
        if published_snap is not None and isinstance(published_snap.get("owner_id"), str)
        else None
    )
    hydrated = VRAMLedger(
        total_memory_mb=total_mb,
        device_index=device_index,
        is_jetson=bool(getattr(base_ledger, "is_jetson", False)),
        apply_hardware_caps=False,
        owner_id=owner_id,
    )

    for lease in live_leases.values():
        slot_name = str(lease.get("slot") or "")
        tag = str(lease.get("tag") or "").strip()
        try:
            mb = int(lease.get("mb") or 0)
        except (TypeError, ValueError):
            mb = 0
        if not slot_name or not tag or mb <= 0:
            continue
        try:
            slot_obj = hydrated.slot(slot_name)
        except KeyError:
            continue
        clamped = min(mb, slot_obj.free_mb)
        if clamped > 0:
            try:
                hydrated.reserve(slot_name, tag, clamped)
            except VRAMAllocationError:
                pass

    if published_snap is not None and isinstance(published_snap.get("slots"), dict):
        for slot_name, slot_data in published_snap["slots"].items():
            if not isinstance(slot_data, dict):
                continue
            try:
                slot_obj = hydrated.slot(str(slot_name))
            except KeyError:
                continue
            allocs = slot_data.get("allocations")
            if isinstance(allocs, dict):
                for tag, raw_mb in allocs.items():
                    tag_str = str(tag or "").strip()
                    if not tag_str or tag_str in slot_obj.allocations:
                        continue
                    try:
                        mb = int(raw_mb)
                    except (TypeError, ValueError):
                        continue
                    clamped = min(mb, slot_obj.free_mb)
                    if clamped > 0:
                        try:
                            hydrated.reserve(str(slot_name), tag_str, clamped)
                        except VRAMAllocationError:
                            pass

    return hydrated, gpu_uuid, device_index


@router.post("/{incident_id}/vlm-triage")
async def triage_incident_vlm(
    incident_id: int,
    request: Request,
    force: bool = False,
    suspend_mode: bool = False,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
    vlm_service: EdgeVLMTriageService | None = Depends(get_vlm_triage_service),
):
    """Run or fetch post-incident Edge VLM forensic triage (co-residency gated)."""
    require_write_access(user)
    if suspend_mode:
        require_owner_or_admin(user)
    incident = await _get_incident(incident_id, user.tenant_id, session)

    cached_triage = _parse_vlm_summary(incident.vlm_summary_json)
    if (
        not force
        and cached_triage is not None
        and cached_triage.get("status") == "completed"
    ):
        return {"incident_id": incident.id, "triage": cached_triage, "cached": True}

    await enforce_rate_limit(
        request,
        identity=f"tenant:{user.tenant_id}:user:{user.id}",
        group_override="incidents:vlm_triage",
        limit_override=(10, 60),
    )

    config = load_config()
    retained_frames = await load_incident_retained_frames(
        session,
        incident,
        tenant_id=user.tenant_id,
        max_frames=config.vlm.max_frames,
        config=config,
    )

    svc = vlm_service
    vlm_redis: Any | None = None
    try:
        if svc is None:
            vlm_redis = _connect_vlm_redis(config)
            vram_ledger, gpu_uuid, device_index = _build_cross_process_vram_ledger(
                get_default_vram_ledger(),
                vlm_redis,
            )
            gpu_coordinator = (
                GPUWorkerCoordinator(
                    vlm_redis,
                    gpu_uuid=gpu_uuid,
                    device_index=device_index,
                )
                if vlm_redis is not None
                else None
            )
            try:
                svc = EdgeVLMTriageService(
                    vram_ledger=vram_ledger,
                    gpu_coordinator=gpu_coordinator,
                    vram_budget_mb=config.vlm.vram_budget_mb,
                    local_endpoint=config.vlm.local_endpoint if config.vlm.enabled else None,
                    model_id=config.vlm.model_id,
                    max_frames=config.vlm.max_frames,
                    timeout_s=config.vlm.timeout_s,
                )
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        result = await asyncio.to_thread(
            svc.triage_incident,
            incident.id,
            frames=retained_frames,
            suspend_mode=suspend_mode,
        )
    finally:
        if vlm_redis is not None:
            try:
                vlm_redis.close()
            except Exception:
                logger.debug("Could not close VLM Redis client", exc_info=True)
    if (
        result.get("status") == "completed"
        and int(result.get("frames_evaluated") or 0) > 0
    ):
        incident.vlm_summary_json = json.dumps(result)
        await session.commit()
    return {"incident_id": incident.id, "triage": result, "cached": False}


@router.get("/{incident_id}/replay-timeline")
async def get_incident_replay_timeline(
    incident_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_db_session),
):
    """Synchronized multi-camera timeline markers for the Historical Replay Wall (F4.19)."""
    incident = await _get_incident(incident_id, user.tenant_id, session)
    memberships = await _incident_memberships([incident.id], session)
    alert_ids = memberships.get(incident.id, []) or (incident.alert_ids or [])
    events = []
    if alert_ids:
        rows = (
            await session.execute(
                tenant_select(Alert, user.tenant_id, Alert.id.in_(alert_ids))
                .order_by(Alert.created_at.asc())
            )
        ).scalars().all()
        base_ts = rows[0].created_at.timestamp() if rows and rows[0].created_at else 0.0
        for row in rows:
            t_s = (row.created_at.timestamp() - base_ts) if row.created_at else 0.0
            events.append(
                {
                    "alert_id": row.id,
                    "camera_id": row.camera_id,
                    "alert_type": row.alert_type,
                    "severity": row.severity,
                    "offset_s": round(max(0.0, t_s), 3),
                    "created_at": row.created_at.isoformat() if row.created_at else "",
                }
            )
    duration_s = round(max([e["offset_s"] for e in events], default=0.0) + 10.0, 2)
    return {
        "incident_id": incident.id,
        "title": incident.title,
        "camera_ids": incident.camera_ids or [],
        "duration_s": duration_s,
        "events": events,
    }


async def _get_incident(
    incident_id: int, tenant_id: int, session: AsyncSession
) -> Incident:
    incident = await get_tenant_entity(session, Incident, incident_id, tenant_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return incident


async def _incident_memberships(
    incident_ids: list[int], session: AsyncSession
) -> dict[int, list[int]]:
    """Batch-load authoritative incident membership without N+1 queries."""
    if not incident_ids:
        return {}
    result = await session.execute(
        select(IncidentAlert.incident_id, IncidentAlert.alert_id)
        .where(IncidentAlert.incident_id.in_(incident_ids))
        .order_by(IncidentAlert.incident_id, IncidentAlert.alert_id)
    )
    memberships: dict[int, list[int]] = {}
    for incident_id, alert_id in result:
        memberships.setdefault(incident_id, []).append(alert_id)
    return memberships


def _to_response(
    incident: Incident, *, alert_ids: list[int] | None = None
) -> dict:
    resolved_alert_ids = (
        alert_ids if alert_ids is not None else (incident.alert_ids or [])
    )
    return {
        "id": incident.id,
        "title": incident.title,
        "description": incident.description,
        "status": incident.status,
        "severity": incident.severity,
        "alert_ids": resolved_alert_ids,
        "camera_ids": incident.camera_ids or [],
        "alert_count": len(resolved_alert_ids),
        "created_at": incident.created_at.isoformat() if incident.created_at else "",
        "updated_at": incident.updated_at.isoformat() if incident.updated_at else "",
        "closed_at": incident.closed_at.isoformat() if incident.closed_at else None,
        "vlm_summary": _parse_vlm_summary(getattr(incident, "vlm_summary_json", None)),
    }
