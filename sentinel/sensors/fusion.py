"""Multi-modal sensor fusion engine (radar, thermal, acoustic, optical) with
monotonic timestamp alignment, per-sensor health, and fail-safe degraded mode.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
import math
import threading
import time
from typing import Any, Literal

from sentinel.sensors.radar_mmwave import sanitize_radar_alert_payload

Modality = Literal["optical", "radar", "thermal", "acoustic"]
SensorHealthState = Literal["online", "stale", "uncalibrated", "offline"]

VALID_MODALITIES: frozenset[str] = frozenset({"optical", "radar", "thermal", "acoustic"})

DEFAULT_MODALITY_WEIGHTS: dict[str, float] = {
    "radar": 0.85,
    "thermal": 0.85,
    "acoustic": 0.75,
    "optical": 0.80,
}


def _sanitize_payload(payload: Mapping[str, Any], *, privacy_only: bool) -> dict[str, Any]:
    """Copy and sanitize payload, stripping optical fields when privacy_only is active."""
    cleaned = sanitize_radar_alert_payload(dict(payload), privacy_only=privacy_only)
    if not privacy_only:
        return cleaned
    out: dict[str, Any] = {}
    for key, val in cleaned.items():
        if isinstance(val, Mapping):
            out[key] = _sanitize_payload(val, privacy_only=True)
        else:
            out[key] = val
    return out


@dataclass(frozen=True)
class SensorObservation:
    """Single timestamped sensor observation scoped to a tenant and camera."""

    tenant_id: int
    camera_id: int
    sensor_id: str
    modality: Modality
    monotonic_ts: float
    confidence: float
    event_type: str = "anomaly"
    payload: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.modality not in VALID_MODALITIES:
            raise ValueError(f"Unsupported sensor modality: {self.modality!r}")
        if not math.isfinite(self.monotonic_ts):
            raise ValueError(f"Observation monotonic_ts must be finite, got {self.monotonic_ts!r}")
        if not math.isfinite(self.confidence):
            raise ValueError(f"Observation confidence must be finite, got {self.confidence!r}")
        clamped = max(0.0, min(1.0, float(self.confidence)))
        object.__setattr__(self, "tenant_id", int(self.tenant_id))
        object.__setattr__(self, "camera_id", int(self.camera_id))
        object.__setattr__(self, "sensor_id", str(self.sensor_id))
        object.__setattr__(self, "monotonic_ts", float(self.monotonic_ts))
        object.__setattr__(self, "confidence", clamped)
        object.__setattr__(self, "payload", dict(self.payload))


@dataclass(frozen=True)
class SensorHealthRecord:
    """Point-in-time health and calibration snapshot for one tenant-scoped sensor."""

    tenant_id: int
    camera_id: int
    sensor_id: str
    modality: Modality
    state: SensorHealthState
    last_seen_ts: float | None
    calibrated: bool
    calibration_rmse: float | None
    reason: str


@dataclass(frozen=True)
class FusedEvent:
    """Result of correlating multi-modal observations for a single tenant camera."""

    tenant_id: int
    camera_id: int
    fused_confidence: float
    active_modalities: tuple[str, ...]
    degraded_modalities: tuple[str, ...]
    rejected_stale_modalities: tuple[str, ...]
    radar_only_privacy: bool
    triggered: bool
    event_type: str
    details: dict[str, Any]


@dataclass
class _RegisteredSensor:
    tenant_id: int
    camera_id: int
    sensor_id: str
    modality: Modality
    calibrated: bool = True
    calibration_rmse: float | None = None
    last_seen_ts: float | None = None
    offline: bool = False
    offline_reason: str = ""


class MultiModalFusionEngine:
    """Tenant-isolated multi-modal sensor fusion with timestamp alignment & degraded mode."""

    def __init__(
        self,
        max_skew_s: float = 2.0,
        stale_after_s: float = 15.0,
        trigger_threshold: float = 0.65,
        clock: Callable[[], float] = time.monotonic,
        modality_weights: Mapping[str, float] | None = None,
    ) -> None:
        if max_skew_s < 0.0 or not math.isfinite(max_skew_s):
            raise ValueError(f"max_skew_s must be finite and >= 0, got {max_skew_s!r}")
        if stale_after_s <= 0.0 or not math.isfinite(stale_after_s):
            raise ValueError(f"stale_after_s must be finite and > 0, got {stale_after_s!r}")
        if not (0.0 <= trigger_threshold <= 1.0) or not math.isfinite(trigger_threshold):
            raise ValueError(f"trigger_threshold must be in [0, 1], got {trigger_threshold!r}")

        self.max_skew_s = float(max_skew_s)
        self.stale_after_s = float(stale_after_s)
        self.trigger_threshold = float(trigger_threshold)
        self._clock = clock
        weights = dict(DEFAULT_MODALITY_WEIGHTS)
        if modality_weights:
            for k, v in modality_weights.items():
                if k not in VALID_MODALITIES:
                    raise ValueError(f"Unknown modality weight key: {k!r}")
                weights[k] = max(0.0, min(1.0, float(v)))
        self._modality_weights = weights

        self._lock = threading.RLock()
        # Strictly partitioned by (tenant_id, sensor_id) and (tenant_id, camera_id)
        self._sensors: dict[tuple[int, str], _RegisteredSensor] = {}
        self._camera_sensors: dict[tuple[int, int], set[str]] = {}
        self._latest_obs: dict[tuple[int, int], dict[str, SensorObservation]] = {}
        self._camera_privacy: dict[tuple[int, int], bool] = {}

    def now(self) -> float:
        return float(self._clock())

    def reset(self) -> None:
        with self._lock:
            self._sensors.clear()
            self._camera_sensors.clear()
            self._latest_obs.clear()
            self._camera_privacy.clear()

    def set_radar_only_privacy(self, tenant_id: int, camera_id: int, enabled: bool) -> None:
        key = (int(tenant_id), int(camera_id))
        with self._lock:
            self._camera_privacy[key] = bool(enabled)

    def _compute_health_locked(self, sensor: _RegisteredSensor, now: float) -> SensorHealthRecord:
        if sensor.offline:
            state: SensorHealthState = "offline"
            reason = sensor.offline_reason or "sensor_offline"
        elif not sensor.calibrated:
            state = "uncalibrated"
            reason = "calibration_required"
        elif sensor.last_seen_ts is None:
            state = "offline"
            reason = "never_seen"
        elif (now - sensor.last_seen_ts) > self.stale_after_s:
            age = now - sensor.last_seen_ts
            state = "stale"
            reason = f"stale_age_{age:.2f}s"
        else:
            state = "online"
            reason = "ok"

        return SensorHealthRecord(
            tenant_id=sensor.tenant_id,
            camera_id=sensor.camera_id,
            sensor_id=sensor.sensor_id,
            modality=sensor.modality,
            state=state,
            last_seen_ts=sensor.last_seen_ts,
            calibrated=sensor.calibrated,
            calibration_rmse=sensor.calibration_rmse,
            reason=reason,
        )

    def register_sensor(
        self,
        tenant_id: int,
        camera_id: int,
        sensor_id: str,
        modality: Modality,
        *,
        calibrated: bool = True,
        calibration_rmse: float | None = None,
        last_seen_ts: float | None = None,
        offline: bool = False,
    ) -> SensorHealthRecord:
        if modality not in VALID_MODALITIES:
            raise ValueError(f"Unsupported sensor modality: {modality!r}")
        tid = int(tenant_id)
        cid = int(camera_id)
        sid = str(sensor_id)

        with self._lock:
            key = (tid, sid)
            existing = self._sensors.get(key)
            if existing is not None and existing.camera_id != cid:
                old_cam_set = self._camera_sensors.get((tid, existing.camera_id))
                if old_cam_set is not None:
                    old_cam_set.discard(sid)
            sensor = _RegisteredSensor(
                tenant_id=tid,
                camera_id=cid,
                sensor_id=sid,
                modality=modality,
                calibrated=bool(calibrated),
                calibration_rmse=float(calibration_rmse) if calibration_rmse is not None else None,
                last_seen_ts=(
                    float(last_seen_ts)
                    if last_seen_ts is not None
                    else (existing.last_seen_ts if existing is not None else None)
                ),
                offline=bool(offline),
            )
            self._sensors[key] = sensor
            self._camera_sensors.setdefault((tid, cid), set()).add(sid)
            return self._compute_health_locked(sensor, self.now())

    def ensure_sensor_registered(
        self,
        tenant_id: int,
        camera_id: int,
        sensor_id: str,
        modality: Modality,
        *,
        calibrated: bool = True,
    ) -> SensorHealthRecord:
        """Register sensor only if absent; preserves live heartbeat/calibration otherwise."""
        tid = int(tenant_id)
        sid = str(sensor_id)
        with self._lock:
            existing = self._sensors.get((tid, sid))
            if existing is not None:
                return self._compute_health_locked(existing, self.now())
            return self.register_sensor(
                tid,
                int(camera_id),
                sid,
                modality,
                calibrated=calibrated,
            )

    def record_heartbeat(
        self,
        tenant_id: int,
        sensor_id: str,
        *,
        monotonic_ts: float | None = None,
        camera_id: int | None = None,
        modality: Modality | None = None,
    ) -> SensorHealthRecord:
        tid = int(tenant_id)
        sid = str(sensor_id)
        ts = float(self.now() if monotonic_ts is None else monotonic_ts)
        if not math.isfinite(ts):
            raise ValueError(f"Heartbeat monotonic_ts must be finite, got {ts!r}")

        with self._lock:
            sensor = self._sensors.get((tid, sid))
            if sensor is None:
                if camera_id is None or modality is None:
                    raise KeyError(f"Sensor {(tid, sid)!r} is not registered")
                self.register_sensor(tid, int(camera_id), sid, modality, last_seen_ts=ts)
                sensor = self._sensors[(tid, sid)]
            else:
                if sensor.last_seen_ts is None or ts >= sensor.last_seen_ts:
                    sensor.last_seen_ts = ts
                sensor.offline = False
                sensor.offline_reason = ""
            return self._compute_health_locked(sensor, ts)

    def set_calibrated(
        self,
        tenant_id: int,
        sensor_id: str,
        calibrated: bool,
        *,
        rmse: float | None = None,
        camera_id: int | None = None,
        modality: Modality | None = None,
    ) -> SensorHealthRecord:
        tid = int(tenant_id)
        sid = str(sensor_id)
        if rmse is not None and (not math.isfinite(rmse) or rmse < 0.0):
            raise ValueError(f"Calibration RMSE must be finite and >= 0, got {rmse!r}")

        with self._lock:
            sensor = self._sensors.get((tid, sid))
            if sensor is None:
                if camera_id is None or modality is None:
                    raise KeyError(f"Sensor {(tid, sid)!r} is not registered")
                self.register_sensor(
                    tid,
                    int(camera_id),
                    sid,
                    modality,
                    calibrated=calibrated,
                    calibration_rmse=rmse,
                )
                sensor = self._sensors[(tid, sid)]
            else:
                sensor.calibrated = bool(calibrated)
                if rmse is not None:
                    sensor.calibration_rmse = float(rmse)
                elif not calibrated:
                    sensor.calibration_rmse = None
            return self._compute_health_locked(sensor, self.now())

    def set_offline(
        self,
        tenant_id: int,
        sensor_id: str,
        offline: bool = True,
        *,
        reason: str = "marked_offline",
    ) -> SensorHealthRecord:
        tid = int(tenant_id)
        sid = str(sensor_id)
        with self._lock:
            sensor = self._sensors.get((tid, sid))
            if sensor is None:
                raise KeyError(f"Sensor {(tid, sid)!r} is not registered")
            sensor.offline = bool(offline)
            sensor.offline_reason = str(reason) if offline else ""
            return self._compute_health_locked(sensor, self.now())

    def get_sensor_health(
        self,
        tenant_id: int,
        *,
        camera_id: int | None = None,
        now: float | None = None,
    ) -> list[SensorHealthRecord]:
        tid = int(tenant_id)
        current_ts = float(self.now() if now is None else now)
        with self._lock:
            records: list[SensorHealthRecord] = []
            for (s_tid, _sid), sensor in self._sensors.items():
                if s_tid != tid:
                    continue
                if camera_id is not None and sensor.camera_id != int(camera_id):
                    continue
                records.append(self._compute_health_locked(sensor, current_ts))
            records.sort(key=lambda r: (r.camera_id, r.modality, r.sensor_id))
            return records

    def ingest(self, observation: SensorObservation) -> SensorHealthRecord:
        """Record a tenant-scoped sensor observation and update sensor freshness."""
        tid = observation.tenant_id
        cid = observation.camera_id
        sid = observation.sensor_id

        with self._lock:
            sensor = self._sensors.get((tid, sid))
            if sensor is None:
                sensor = _RegisteredSensor(
                    tenant_id=tid,
                    camera_id=cid,
                    sensor_id=sid,
                    modality=observation.modality,
                    calibrated=True,
                    last_seen_ts=observation.monotonic_ts,
                )
                self._sensors[(tid, sid)] = sensor
                self._camera_sensors.setdefault((tid, cid), set()).add(sid)
            else:
                if sensor.camera_id != cid:
                    old_set = self._camera_sensors.get((tid, sensor.camera_id))
                    if old_set is not None:
                        old_set.discard(sid)
                    sensor.camera_id = cid
                    self._camera_sensors.setdefault((tid, cid), set()).add(sid)
                if sensor.last_seen_ts is None or observation.monotonic_ts >= sensor.last_seen_ts:
                    sensor.last_seen_ts = observation.monotonic_ts
                sensor.offline = False
                sensor.offline_reason = ""

            cam_obs = self._latest_obs.setdefault((tid, cid), {})
            prev = cam_obs.get(sid)
            if prev is None or observation.monotonic_ts >= prev.monotonic_ts:
                cam_obs[sid] = observation

            return self._compute_health_locked(sensor, observation.monotonic_ts)

    def fuse(
        self,
        tenant_id: int,
        camera_id: int,
        *,
        observations: Sequence[SensorObservation] | None = None,
        reference_ts: float | None = None,
        radar_only_privacy: bool | None = None,
        event_type: str | None = None,
    ) -> FusedEvent:
        """Correlate calibrated, time-aligned modalities for one tenant camera."""
        tid = int(tenant_id)
        cid = int(camera_id)

        with self._lock:
            privacy_active = (
                bool(radar_only_privacy)
                if radar_only_privacy is not None
                else bool(self._camera_privacy.get((tid, cid), False))
            )

            # Validate and register any explicitly passed observations first
            provided_by_sensor: dict[str, SensorObservation] = {}
            if observations is not None:
                for obs in observations:
                    if obs.tenant_id != tid or obs.camera_id != cid:
                        raise ValueError(
                            f"Cross-tenant or mismatched camera observation rejected: "
                            f"expected ({tid}, {cid}), got ({obs.tenant_id}, {obs.camera_id})"
                        )
                    # Register sensor if unseen, preserving explicit offline/calibration flags
                    sensor = self._sensors.get((tid, obs.sensor_id))
                    if sensor is None:
                        sensor = _RegisteredSensor(
                            tenant_id=tid,
                            camera_id=cid,
                            sensor_id=obs.sensor_id,
                            modality=obs.modality,
                            calibrated=True,
                            last_seen_ts=obs.monotonic_ts,
                        )
                        self._sensors[(tid, obs.sensor_id)] = sensor
                        self._camera_sensors.setdefault((tid, cid), set()).add(obs.sensor_id)
                    else:
                        if sensor.camera_id != cid:
                            old_set = self._camera_sensors.get((tid, sensor.camera_id))
                            if old_set is not None:
                                old_set.discard(obs.sensor_id)
                            sensor.camera_id = cid
                            self._camera_sensors.setdefault((tid, cid), set()).add(obs.sensor_id)
                        if not sensor.offline and (
                            sensor.last_seen_ts is None or obs.monotonic_ts >= sensor.last_seen_ts
                        ):
                            sensor.last_seen_ts = obs.monotonic_ts
                    prev = provided_by_sensor.get(obs.sensor_id)
                    if prev is None or obs.monotonic_ts >= prev.monotonic_ts:
                        provided_by_sensor[obs.sensor_id] = obs

                # Persist latest provided observations in tenant/camera buffer
                cam_buf = self._latest_obs.setdefault((tid, cid), {})
                for sid, obs in provided_by_sensor.items():
                    prev_buf = cam_buf.get(sid)
                    if prev_buf is None or obs.monotonic_ts >= prev_buf.monotonic_ts:
                        cam_buf[sid] = obs
                candidate_obs = list(provided_by_sensor.values())
            else:
                candidate_obs = list(self._latest_obs.get((tid, cid), {}).values())

            if reference_ts is not None:
                if not math.isfinite(reference_ts):
                    raise ValueError(f"reference_ts must be finite, got {reference_ts!r}")
                ref_ts = float(reference_ts)
            elif candidate_obs:
                ref_ts = max(o.monotonic_ts for o in candidate_obs)
            else:
                ref_ts = self.now()

            active_modalities_set: set[str] = set()
            degraded_modalities_set: set[str] = set()
            rejected_stale_set: set[str] = set()
            privacy_suppressed_set: set[str] = set()
            sensor_contributions: dict[str, dict[str, Any]] = {}
            excluded_sensors: list[dict[str, Any]] = []
            active_obs_weighted: list[tuple[float, SensorObservation]] = []

            # Evaluate candidate observations
            for obs in candidate_obs:
                if privacy_active and obs.modality == "optical":
                    privacy_suppressed_set.add("optical")
                    excluded_sensors.append(
                        {
                            "sensor_id": obs.sensor_id,
                            "modality": obs.modality,
                            "reason": "radar_only_privacy",
                        }
                    )
                    continue

                sensor = self._sensors.get((tid, obs.sensor_id))
                health = (
                    self._compute_health_locked(sensor, ref_ts)
                    if sensor is not None
                    else None
                )
                if health is not None and health.state in {"offline", "uncalibrated"}:
                    degraded_modalities_set.add(obs.modality)
                    excluded_sensors.append(
                        {
                            "sensor_id": obs.sensor_id,
                            "modality": obs.modality,
                            "reason": health.state,
                        }
                    )
                    continue

                skew_s = abs(obs.monotonic_ts - ref_ts)
                if skew_s > self.max_skew_s:
                    rejected_stale_set.add(obs.modality)
                    if (ref_ts - obs.monotonic_ts) > self.stale_after_s:
                        degraded_modalities_set.add(obs.modality)
                    excluded_sensors.append(
                        {
                            "sensor_id": obs.sensor_id,
                            "modality": obs.modality,
                            "reason": f"clock_skew_{skew_s:.3f}s",
                        }
                    )
                    continue

                if health is not None and health.state == "stale":
                    degraded_modalities_set.add(obs.modality)
                    rejected_stale_set.add(obs.modality)
                    excluded_sensors.append(
                        {
                            "sensor_id": obs.sensor_id,
                            "modality": obs.modality,
                            "reason": health.reason,
                        }
                    )
                    continue

                weight = self._modality_weights.get(obs.modality, 0.8)
                weighted_conf = max(0.0, min(1.0, weight * obs.confidence))
                active_modalities_set.add(obs.modality)
                active_obs_weighted.append((weighted_conf, obs))
                sensor_contributions[obs.sensor_id] = {
                    "modality": obs.modality,
                    "confidence": round(obs.confidence, 6),
                    "weight": round(weight, 4),
                    "weighted_confidence": round(weighted_conf, 6),
                    "skew_s": round(skew_s, 4),
                    "event_type": obs.event_type,
                    "payload": _sanitize_payload(obs.payload, privacy_only=privacy_active),
                }

            # Check all registered sensors on this camera for offline/stale/uncalibrated degradation
            seen_sensor_ids = {o.sensor_id for o in candidate_obs}
            for sid in sorted(self._camera_sensors.get((tid, cid), set())):
                sensor = self._sensors.get((tid, sid))
                if sensor is None:
                    continue
                if privacy_active and sensor.modality == "optical":
                    privacy_suppressed_set.add("optical")
                    continue
                health = self._compute_health_locked(sensor, ref_ts)
                if health.state != "online":
                    degraded_modalities_set.add(sensor.modality)
                    if sid not in seen_sensor_ids:
                        excluded_sensors.append(
                            {
                                "sensor_id": sid,
                                "modality": sensor.modality,
                                "reason": health.state,
                            }
                        )

            # Noisy-OR fusion: 1 - prod(1 - w_m * c_m) bounded in [0, 1]
            if active_obs_weighted:
                complement = 1.0
                for wc, _obs in active_obs_weighted:
                    complement *= 1.0 - wc
                fused_conf = max(0.0, min(1.0, 1.0 - complement))
            else:
                fused_conf = 0.0

            if event_type is not None:
                resolved_event_type = str(event_type)
            elif active_obs_weighted:
                resolved_event_type = max(active_obs_weighted, key=lambda item: item[0])[1].event_type
            elif candidate_obs:
                resolved_event_type = candidate_obs[0].event_type
            else:
                resolved_event_type = "anomaly"

            active_tuple = tuple(sorted(active_modalities_set))
            degraded_tuple = tuple(sorted(degraded_modalities_set))
            rejected_tuple = tuple(sorted(rejected_stale_set))
            triggered = bool(active_tuple) and fused_conf >= self.trigger_threshold

            return FusedEvent(
                tenant_id=tid,
                camera_id=cid,
                fused_confidence=round(fused_conf, 6),
                active_modalities=active_tuple,
                degraded_modalities=degraded_tuple,
                rejected_stale_modalities=rejected_tuple,
                radar_only_privacy=privacy_active,
                triggered=triggered,
                event_type=resolved_event_type,
                details={
                    "reference_ts": round(ref_ts, 6),
                    "trigger_threshold": self.trigger_threshold,
                    "degraded_mode": bool(degraded_tuple),
                    "privacy_suppressed_modalities": sorted(privacy_suppressed_set),
                    "sensor_contributions": sensor_contributions,
                    "excluded_sensors": excluded_sensors,
                },
            )

    def evaluate_fusion_quality(
        self, replay_trials: Iterable[Mapping[str, Any]]
    ) -> dict[str, Any]:
        """Measure precision, recall, F1, false-alarm rate, and degraded-mode recall on HIL fixtures."""
        return evaluate_fusion_quality(
            replay_trials,
            max_skew_s=self.max_skew_s,
            stale_after_s=self.stale_after_s,
            trigger_threshold=self.trigger_threshold,
            modality_weights=self._modality_weights,
        )


def evaluate_fusion_quality(
    replay_trials: Iterable[Mapping[str, Any]],
    *,
    max_skew_s: float = 2.0,
    stale_after_s: float = 15.0,
    trigger_threshold: float = 0.65,
    modality_weights: Mapping[str, float] | None = None,
) -> dict[str, Any]:
    """Run deterministic HIL replay trials and compute fusion quality metrics."""
    tp = fp = tn = fn = 0
    degraded_tp = degraded_fn = degraded_total = 0
    skew_rejections_total = 0
    per_trial: list[dict[str, Any]] = []

    for idx, trial in enumerate(replay_trials):
        trial_id = str(trial.get("trial_id", f"trial_{idx}"))
        tid = int(trial.get("tenant_id", 1))
        cid = int(trial.get("camera_id", 1))
        expected = bool(trial.get("expected_trigger", trial.get("label", False)))
        ref_ts = trial.get("reference_ts")
        privacy = bool(trial.get("radar_only_privacy", False))

        # Fresh isolated engine per trial so replay trials cannot cross-contaminate
        engine = MultiModalFusionEngine(
            max_skew_s=max_skew_s,
            stale_after_s=stale_after_s,
            trigger_threshold=trigger_threshold,
            modality_weights=modality_weights,
        )
        for reg in trial.get("registered_sensors", []):
            engine.register_sensor(
                tenant_id=tid,
                camera_id=cid,
                sensor_id=str(reg["sensor_id"]),
                modality=reg["modality"],
                calibrated=bool(reg.get("calibrated", True)),
                calibration_rmse=reg.get("calibration_rmse"),
                last_seen_ts=reg.get("last_seen_ts"),
                offline=bool(reg.get("offline", False)),
            )

        obs_list: list[SensorObservation] = []
        for raw_obs in trial.get("observations", []):
            if isinstance(raw_obs, SensorObservation):
                obs_list.append(raw_obs)
            else:
                obs_list.append(
                    SensorObservation(
                        tenant_id=int(raw_obs.get("tenant_id", tid)),
                        camera_id=int(raw_obs.get("camera_id", cid)),
                        sensor_id=str(raw_obs["sensor_id"]),
                        modality=raw_obs["modality"],
                        monotonic_ts=float(raw_obs["monotonic_ts"]),
                        confidence=float(raw_obs["confidence"]),
                        event_type=str(raw_obs.get("event_type", "anomaly")),
                        payload=dict(raw_obs.get("payload", {})),
                    )
                )

        fused = engine.fuse(
            tid,
            cid,
            observations=obs_list,
            reference_ts=float(ref_ts) if ref_ts is not None else None,
            radar_only_privacy=privacy,
            event_type=trial.get("event_type"),
        )

        predicted = fused.triggered
        if expected and predicted:
            tp += 1
        elif not expected and predicted:
            fp += 1
        elif not expected and not predicted:
            tn += 1
        else:
            fn += 1

        is_degraded = bool(trial.get("degraded", False)) or bool(fused.degraded_modalities)
        if is_degraded:
            degraded_total += 1
            if expected and predicted:
                degraded_tp += 1
            elif expected and not predicted:
                degraded_fn += 1

        skew_rejections_total += len(fused.rejected_stale_modalities)
        per_trial.append(
            {
                "trial_id": trial_id,
                "expected_trigger": expected,
                "triggered": predicted,
                "fused_confidence": fused.fused_confidence,
                "active_modalities": list(fused.active_modalities),
                "degraded_modalities": list(fused.degraded_modalities),
                "rejected_stale_modalities": list(fused.rejected_stale_modalities),
                "degraded_mode": is_degraded,
            }
        )

    total = tp + fp + tn + fn
    precision = tp / (tp + fp) if (tp + fp) > 0 else 1.0
    recall = tp / (tp + fn) if (tp + fn) > 0 else 1.0
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0
    false_alarm_rate = fp / (fp + tn) if (fp + tn) > 0 else 0.0
    degraded_mode_recall = (
        degraded_tp / (degraded_tp + degraded_fn)
        if (degraded_tp + degraded_fn) > 0
        else 1.0
    )

    return {
        "total_trials": total,
        "tp": tp,
        "fp": fp,
        "tn": tn,
        "fn": fn,
        "precision": round(precision, 6),
        "recall": round(recall, 6),
        "f1": round(f1, 6),
        "false_alarm_rate": round(false_alarm_rate, 6),
        "degraded_mode_trials": degraded_total,
        "degraded_mode_recall": round(degraded_mode_recall, 6),
        "skew_rejections_total": skew_rejections_total,
        "per_trial": per_trial,
    }
