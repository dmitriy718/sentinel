"""Worker-side persistence of Early Warning pattern events (plan §6 F1, §7 G1/G2, §8).

One stream entry -> at most one ``pattern_events`` row:

1. ``open_envelope(PURPOSE, max_age=900, replay_store=None,
   allowed_types=ALLOWED_TYPES)``; stale or badly signed -> rejected (the loop
   XACKs, counts and logs it; never left pending).
2. Payload validated (``extra="forbid"``: a tenant field, box or track id is
   rejected); envelope ``msg_id`` and ``camera_id`` must equal the payload's.
3. Tenant from the camera row (deleted camera -> dropped). Policy re-checked:
   events for patterns that are off are dropped.
4. **One transaction:** ``INSERT ... ON CONFLICT (source_msg_id) DO NOTHING``;
   on conflict nothing else happens (the loop XACKs). Otherwise the Alert
   upsert / escalation and the notification outbox rows are written in the
   same transaction, then committed; the loop XACKs only after commit.
5. The in-memory dedupe entry (camera, pattern family, cell + 8 neighbours,
   TTL = cooldown) is updated only after commit. Nothing about it is
   persisted, so a worker restart can create one duplicate Alert (documented).

Alert rules (plan §1.4, R4, §7 minors): no Alert for shadow, ``info``, or an
``early_warning`` whose pattern is not calibrated for the site (timeline only).
A calibrated early warning notifies at ``low``. Events older than 30 s are
``delayed``; a delayed early warning never notifies, other stages notify
labelled "delayed". Pattern alerts carry ``bbox=NULL``.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import logging
from pathlib import Path
import time

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.config import SentinelConfig
from sentinel.models.alert import Alert, AlertClip
from sentinel.models.camera import Camera
from sentinel.models.pattern import PatternEvent, PatternEventClip, PatternSiteSettings
from sentinel.patterns import catalog, messages
from sentinel.patterns.notify import queue_pattern_notifications
from sentinel.patterns.policy import load_camera_policies
from sentinel.utils import envelope as envelopes

logger = logging.getLogger("sentinel.patterns.persist")

GRID = 4
#: Escalation families: later stages in a family update the same Alert.
FAMILIES: dict[str, str] = {
    "rapid_approach": "confrontation",
    "contact_impulse": "confrontation",
    "multi_person_rapid_movement": "confrontation",
    "weapon_near_hand": "weapon",
    "person_down": "welfare",
    "crowd_convergence": "crowd",
    "extended_dwell": "dwell",
}
#: A clip whose event is not stored yet is retried (left pending) this long.
CLIP_EVENT_WAIT_S = 120.0


def family_for(pattern: str) -> str:
    return FAMILIES.get(pattern, pattern)


def neighbours(a: int, b: int) -> bool:
    """Same 4x4 grid cell or one of its 8 neighbours."""
    return abs(a // GRID - b // GRID) <= 1 and abs(a % GRID - b % GRID) <= 1


@dataclass
class DedupeEntry:
    cell: int
    alert_id: int
    rank: int
    capture_ts: float


class PatternDedupe:
    """In-memory recent-group memory; nothing here is persisted."""

    def __init__(self, cooldown_s: float) -> None:
        self.cooldown_s = float(cooldown_s)
        self._entries: dict[tuple[int, str], list[DedupeEntry]] = {}

    def match(self, camera_id: int, family: str, cell: int, capture_ts: float) -> DedupeEntry | None:
        live = [
            e for e in self._entries.get((camera_id, family), [])
            if abs(capture_ts - e.capture_ts) <= self.cooldown_s
        ]
        self._entries[(camera_id, family)] = live
        candidates = [e for e in live if neighbours(e.cell, cell)]
        return max(candidates, key=lambda e: e.capture_ts) if candidates else None

    def remember(self, camera_id: int, family: str, cell: int, alert_id: int, rank: int, capture_ts: float) -> None:
        entries = self._entries.setdefault((camera_id, family), [])
        for entry in entries:
            if entry.alert_id == alert_id:
                entry.cell, entry.rank = cell, max(entry.rank, rank)
                entry.capture_ts = max(entry.capture_ts, capture_ts)
                return
        entries.append(DedupeEntry(cell, alert_id, rank, capture_ts))

    def clear(self) -> None:
        self._entries.clear()


@dataclass
class PersistResult:
    status: str  # persisted | duplicate | dropped | rejected | retry
    detail: str = ""
    event_id: int | None = None
    alert_id: int | None = None
    alert_created: bool = False
    escalated: bool = False
    notified: int = 0


@dataclass
class _AlertPlan:
    alert_id: int
    rank: int
    created: bool = False
    escalated: bool = False
    notified: int = 0


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_clip_path(value: str, config: SentinelConfig, tenant_id: int, camera_id: int) -> str:
    root = (Path(config.storage.clips_dir) / str(tenant_id) / str(camera_id)).resolve()
    resolved = Path(value).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError("clip path is outside the camera storage directory")
    return str(resolved)


def _insert_ignore(session: AsyncSession):
    if session.bind.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert  # noqa: PLC0415
    else:
        from sqlalchemy.dialects.sqlite import insert  # noqa: PLC0415
    return insert


class PatternEventPersister:
    def __init__(self, config: SentinelConfig, *, clock=time.time, notifications_enabled=None) -> None:
        self.config = config
        self.clock = clock
        self.dedupe = PatternDedupe(config.patterns.cooldown_s)
        self.stats: Counter[str] = Counter()
        self._notifications_enabled = notifications_enabled

    # ── envelope ──────────────────────────────────────────────────────

    def open(self, fields: dict) -> envelopes.Envelope:
        return envelopes.open_envelope(
            messages.PURPOSE,
            fields,
            replay_store=None,
            now=self.clock(),
            max_age=messages.MAX_AGE_SECONDS,
            allowed_types=messages.ALLOWED_TYPES,
        )

    def _notifications_on(self) -> bool:
        if self._notifications_enabled is not None:
            return bool(self._notifications_enabled)
        try:
            from sentinel.license import validate_license  # noqa: PLC0415

            return bool(validate_license().notifications_enabled)
        except Exception:  # pragma: no cover - license check failure keeps notifying off
            return False

    async def handle(self, session: AsyncSession, env: envelopes.Envelope) -> PersistResult:
        if env.type == messages.TYPE_CLIP:
            result = await self.persist_clip(session, env)
        else:
            result = await self.persist_event(session, env)
        self.stats[result.status] += 1
        return result

    # ── events ────────────────────────────────────────────────────────

    async def persist_event(self, session: AsyncSession, env: envelopes.Envelope) -> PersistResult:
        try:
            payload = messages.PatternEventPayload.model_validate(env.payload)
        except ValidationError as exc:
            return PersistResult("rejected", f"invalid payload: {exc.error_count()} error(s)")
        if payload.msg_id != env.msg_id or payload.camera_id != env.camera_id:
            return PersistResult("rejected", "envelope and payload ids differ")
        now = self.clock()
        age = now - float(payload.capture_ts)
        if abs(age) > messages.MAX_AGE_SECONDS:
            return PersistResult("rejected", "capture_ts outside the 15-minute window")
        delayed = age > messages.DELAYED_AFTER_SECONDS

        camera = (
            await session.execute(
                select(Camera).where(Camera.id == payload.camera_id, Camera.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if camera is None:
            return PersistResult("dropped", "camera deleted or unknown")
        tenant_id = camera.tenant_id
        policies = await load_camera_policies(
            session, patterns_enabled=self.config.patterns.enabled, camera_ids={camera.id},
            notice_states=self.config.patterns.employee_notice_states,
        )
        policy = policies.get(camera.id)
        if policy is None or not policy.settings.pattern_on(payload.pattern):
            return PersistResult("dropped", "pattern is off for this camera (policy re-check)")
        shadow = bool(payload.shadow or policy.settings.shadow)
        calibrated = policy.settings.calibrated(payload.pattern)
        if shadow:
            since = datetime.fromtimestamp(now - 3600, tz=timezone.utc).replace(tzinfo=None)
            count = (
                await session.execute(
                    select(func.count(PatternEvent.id)).where(
                        PatternEvent.camera_id == camera.id,
                        PatternEvent.shadow.is_(True),
                        PatternEvent.created_at >= since,
                    )
                )
            ).scalar_one()
            if count >= self.config.patterns.shadow_events_per_camera_hour:
                return PersistResult("dropped", "shadow event cap per camera-hour reached")

        stage = payload.stage
        severity = catalog.severity_for(stage)
        spec = catalog.PATTERNS[payload.pattern]
        create_alert = not shadow and stage != catalog.STAGE_INFO and not (
            stage == catalog.STAGE_EARLY_WARNING and not calibrated
        )
        notify = create_alert and spec.notifies and not (stage == catalog.STAGE_EARLY_WARNING and delayed)
        sop_version = 0
        if policy.site_id is not None:
            site_settings = await session.get(PatternSiteSettings, policy.site_id)
            if site_settings is not None and site_settings.tenant_id == tenant_id:
                sop_version = int(site_settings.sop_version or 0)

        stored_features: dict[str, object] = {
            k: v for k, v in payload.features.items() if k in catalog.FEATURE_ALLOWLIST
        }
        if payload.window_features:
            stored_features["window_features"] = [
                {k: float(v) for k, v in wf.items() if k in catalog.FEATURE_ALLOWLIST}
                for wf in payload.window_features
            ]

        created_at = datetime.now(timezone.utc).replace(tzinfo=None)
        insert = _insert_ignore(session)
        statement = (
            insert(PatternEvent)
            .values(
                tenant_id=tenant_id,
                camera_id=camera.id,
                alert_id=None,
                source_msg_id=payload.msg_id,
                pattern=payload.pattern,
                stage=stage,
                severity=severity,
                score=payload.score,
                threshold=payload.threshold,
                calibrated=calibrated,
                shadow=shadow,
                delayed=delayed,
                signals_json=[s.model_dump() for s in payload.signals],
                features_json=stored_features,
                group_size=payload.group_size,
                effective_fps=payload.effective_fps,
                model=payload.model,
                scorer_version=payload.scorer_version,
                sop_version=sop_version,
                escalation_count=0,
                e_value=payload.e_value,
                conformal_p=payload.conformal_p,
                epistemic_sd=payload.epistemic_sd,
                capture_ts=float(payload.capture_ts),
                created_at=created_at,
            )
            .on_conflict_do_nothing(index_elements=["source_msg_id"])
            .returning(PatternEvent.id)
        )
        event_id = (await session.execute(statement)).scalar_one_or_none()
        if event_id is None:
            await session.rollback()
            return PersistResult("duplicate", "event already stored (source_msg_id)")

        plan: _AlertPlan | None = None
        family = family_for(payload.pattern)
        if create_alert:
            plan = await self._upsert_alert(
                session, payload=payload, tenant_id=tenant_id, stage=stage, severity=severity,
                delayed=delayed, calibrated=calibrated, notify=notify, family=family,
            )
            event = await session.get(PatternEvent, event_id)
            event.alert_id = plan.alert_id
            if plan.escalated:
                alert = await session.get(Alert, plan.alert_id)
                event.escalation_count = int((alert.metadata_ or {}).get("escalations") or 0)
        await session.commit()
        if plan is not None:
            self.dedupe.remember(camera.id, family, payload.dedupe_cell, plan.alert_id, plan.rank,
                                 float(payload.capture_ts))
        return PersistResult(
            "persisted",
            "stored" + (" with alert" if plan else (" (shadow)" if shadow else " (timeline only)")),
            event_id=event_id,
            alert_id=plan.alert_id if plan else None,
            alert_created=bool(plan and plan.created),
            escalated=bool(plan and plan.escalated),
            notified=plan.notified if plan else 0,
        )

    async def _upsert_alert(
        self,
        session: AsyncSession,
        *,
        payload: messages.PatternEventPayload,
        tenant_id: int,
        stage: str,
        severity: str,
        delayed: bool,
        calibrated: bool,
        notify: bool,
        family: str,
    ) -> _AlertPlan:
        rank = catalog.STAGE_RANK[stage]
        match = self.dedupe.match(payload.camera_id, family, payload.dedupe_cell, float(payload.capture_ts))
        alert = None
        if match is not None:
            alert = (
                await session.execute(
                    select(Alert).where(Alert.id == match.alert_id, Alert.tenant_id == tenant_id)
                )
            ).scalar_one_or_none()
        if alert is not None and match is not None:
            meta = dict(alert.metadata_ or {})
            meta["event_count"] = int(meta.get("event_count") or 1) + 1
            patterns_seen = list(meta.get("patterns") or [])
            if payload.pattern not in patterns_seen:
                patterns_seen.append(payload.pattern)
            meta["patterns"] = patterns_seen
            if rank > match.rank:
                # Escalation bypasses the cooldown and re-notifies.
                meta.update(
                    stage=stage, pattern=payload.pattern, label=catalog.display_label(payload.pattern),
                    escalations=int(meta.get("escalations") or 0) + 1, delayed=delayed, calibrated=calibrated,
                )
                alert.alert_type = catalog.alert_type_for(payload.pattern)
                alert.severity = severity
                alert.confidence = max(float(alert.confidence or 0.0), float(payload.score))
                alert.metadata_ = meta
                await session.flush()
                notified = 0
                if notify:
                    notified = await queue_pattern_notifications(
                        session, alert, stage=stage, renotify=True,
                        notifications_enabled=self._notifications_on(),
                    )
                return _AlertPlan(alert.id, rank, escalated=True, notified=notified)
            alert.metadata_ = meta  # cooldown: same group, counter only
            await session.flush()
            return _AlertPlan(alert.id, match.rank)

        alert = Alert(
            tenant_id=tenant_id,
            camera_id=payload.camera_id,
            zone_id=None,
            alert_type=catalog.alert_type_for(payload.pattern),
            severity=severity,
            confidence=float(payload.score),
            bbox=None,
            metadata_={
                "kind": "pattern_event",
                "pattern": payload.pattern,
                "label": catalog.display_label(payload.pattern),
                "stage": stage,
                "delayed": delayed,
                "calibrated": calibrated,
                "event_count": 1,
                "escalations": 0,
                "patterns": [payload.pattern],
                "source_msg_id": payload.msg_id,
            },
            created_at=datetime.now(timezone.utc),
        )
        session.add(alert)
        await session.flush()
        notified = 0
        if notify:
            notified = await queue_pattern_notifications(
                session, alert, stage=stage, notifications_enabled=self._notifications_on()
            )
        return _AlertPlan(alert.id, rank, created=True, notified=notified)

    # ── clips ─────────────────────────────────────────────────────────

    async def persist_clip(self, session: AsyncSession, env: envelopes.Envelope) -> PersistResult:
        try:
            payload = messages.PatternClipPayload.model_validate(env.payload)
        except ValidationError as exc:
            return PersistResult("rejected", f"invalid clip payload: {exc.error_count()} error(s)")
        if payload.msg_id != env.msg_id or payload.camera_id != env.camera_id:
            return PersistResult("rejected", "envelope and payload ids differ")
        camera = (
            await session.execute(
                select(Camera).where(Camera.id == payload.camera_id, Camera.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if camera is None:
            return PersistResult("dropped", "camera deleted or unknown")
        try:
            path = _safe_clip_path(payload.path, self.config, camera.tenant_id, camera.id)
        except ValueError as exc:
            return PersistResult("rejected", str(exc))
        event = (
            await session.execute(
                select(PatternEvent).where(
                    PatternEvent.source_msg_id == payload.event_msg_id,
                    PatternEvent.camera_id == camera.id,
                    PatternEvent.tenant_id == camera.tenant_id,
                )
            )
        ).scalar_one_or_none()
        if event is None:
            if self.clock() - env.ts < CLIP_EVENT_WAIT_S:
                return PersistResult("retry", "event not stored yet")
            return PersistResult("dropped", "clip for an unknown or dropped event")
        event_id = int(event.id)
        tenant_id = int(camera.tenant_id)
        file = Path(path)
        actual_sha256: str | None = None
        if file.is_file():
            actual_sha256 = _sha256_file(file)
            if payload.sha256 and not hmac.compare_digest(
                actual_sha256.lower(), str(payload.sha256).lower()
            ):
                return PersistResult("rejected", "clip SHA-256 mismatch against on-disk file")
        stored_sha256 = actual_sha256 if actual_sha256 is not None else payload.sha256

        if event.alert_id is not None:
            alert_id = int(event.alert_id)
            exists = (
                await session.execute(
                    select(AlertClip.id).where(AlertClip.alert_id == alert_id, AlertClip.file_path == path)
                )
            ).first()
            if exists:
                return PersistResult("duplicate", "clip already linked", event_id=event_id, alert_id=alert_id)
            clip = AlertClip(
                alert_id=alert_id,
                file_path=path,
                duration_s=float(payload.duration_s or 0.0),
                size_bytes=file.stat().st_size if file.is_file() else 0,
                recording_status="ready" if file.is_file() else "failed",
                failure_reason=None if file.is_file() else "Clip file missing at finalization",
                finalized_at=datetime.now(timezone.utc),
                sha256=stored_sha256,
            )
            session.add(clip)
            await session.commit()
            if file.is_file():
                from sentinel.alert_worker import _seal_clip  # noqa: PLC0415

                await _seal_clip(session, tenant_id, clip, (path, None))
            return PersistResult("persisted", "clip linked to alert", event_id=event_id, alert_id=alert_id)
        exists = (
            await session.execute(
                select(PatternEventClip.id).where(PatternEventClip.event_id == event_id, PatternEventClip.path == path)
            )
        ).first()
        if exists:
            return PersistResult("duplicate", "clip already linked", event_id=event_id)
        session.add(PatternEventClip(tenant_id=tenant_id, event_id=event_id, path=path, sha256=stored_sha256))
        await session.commit()
        if file.is_file():
            from sentinel.alert_worker import _lock_media_files  # noqa: PLC0415

            await asyncio.to_thread(_lock_media_files, (path,))
        return PersistResult("persisted", "clip linked to event", event_id=event_id)
