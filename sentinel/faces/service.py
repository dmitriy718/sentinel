"""Faces service: GPU identity matching and automatic enrollment proposals.

Consumes encrypted crops from ``redis-transient`` (``sentinel:faces:crops``),
embeds them with SFace on the GPU (ONNX Runtime CUDA EP, never CPU), matches
them against the tenant gallery, and emits signed events for the worker (the
only component that writes face data to the database). It also publishes
overlay packets for the live view and human-readable trace lines.

Names never leave the database: events, overlay packets and trace lines carry
``identity_id`` only (trace lines use an ``{identity}`` placeholder plus
``identity_id`` in their data; the API resolves it per viewer role and mode).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import signal
import time
from collections import OrderedDict
from dataclasses import dataclass

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
os.environ.setdefault("OMP_NUM_THREADS", "1")

import numpy as np  # noqa: E402

from sentinel.faces import messages
from sentinel.faces.live import CROPS_STREAM, resolved_key
from sentinel.utils.transient_redis import live_meta_channel
from sentinel.faces.matching import (
    AUTO_ENROLL_MIN_IOD,
    ENROLL_SAMPLE_SPACING_S,
    Gallery,
    NovelFaceClusterQueue,
    PAIRWISE_MIN,
    ProvisionalMap,
    RECOGNIZED,
    Sample,
    TrackState,
    auto_enroll_tier,
    band_for,
    enroll_rejected_key,
    l2n,
    passes_auto_enroll_gate,
    quality_weighted_mean,
)

logger = logging.getLogger("sentinel.faces.service")

GROUP = "faces"
EVENTS_STREAM = "sentinel:faces:events"
EVENTS_MAXLEN = 10_000
HEARTBEAT_KEY = "sentinel:faces:heartbeat"
METRICS_KEY = "sentinel:faces:metrics"
CROP_MAX_AGE_S = 2.0
RESOLVED_TTL_S = 5  # resolved tracks are re-verified every 5 s
CONTEXT_TTL_S = 5.0
GALLERY_POLL_S = 5.0
PROVISIONAL_GALLERY_POLL_S = 0.5
HEARTBEAT_EVERY_S = 10.0
TRACK_IDLE_S = 60.0
RECOGNIZED_REPEAT_S = 5.0




@dataclass
class _Cached:
    value: object
    at: float


class FacesService:
    def __init__(
        self,
        *,
        embedder,
        transient,
        main,
        load_context,
        load_gallery,
        load_version,
        trace_factory,
        device_id: str = "",
        models_verified: bool = True,
        clock=time.monotonic,
        wall=time.time,
    ) -> None:
        self.embedder = embedder
        self.transient = transient
        self.main = main
        self._load_context = load_context  # camera_id -> CameraFaceContext | None
        self._load_gallery = load_gallery  # tenant_id -> Gallery
        self._load_version = load_version  # tenant_id -> int (DB)
        self._trace_factory = trace_factory  # camera_id -> InferenceTrace
        self.device_id = device_id
        self.models_verified = models_verified
        self._clock, self._wall = clock, wall
        self._contexts: dict[int, _Cached] = {}
        self._galleries: dict[int, Gallery] = {}
        self._gallery_checked: dict[int, float] = {}
        self._tracks: OrderedDict[tuple[int, int], TrackState] = OrderedDict()
        self._provisional = ProvisionalMap(clock=clock)
        self._novel_clusters = NovelFaceClusterQueue(clock=clock)
        self._traces: dict[int, object] = {}
        self.metrics = {
            "crops_consumed": 0, "crops_stale": 0, "crops_rejected": 0, "crops_gate_closed": 0,
            "nogroup_recreated": 0, "recognized": 0, "uncertain": 0, "uncertain_aborted": 0,
            "novel": 0, "enroll_proposed": 0, "cluster_enrolled": 0,
            "cluster_skipped_ambiguous": 0, "events_emitted": 0,
        }
        self.last_crop_at: float | None = None
        self.running = True
        self.consumer = f"faces-{os.getpid()}"

    # ── plumbing ───────────────────────────────────────────────────────

    def _trace(self, camera_id: int):
        if camera_id not in self._traces:
            self._traces[camera_id] = self._trace_factory(camera_id)
        return self._traces[camera_id]

    def ensure_group(self) -> None:
        try:
            self.transient.xgroup_create(CROPS_STREAM, GROUP, id="$", mkstream=True)
        except Exception as exc:  # BUSYGROUP: already exists
            if "BUSYGROUP" not in str(exc):
                raise

    def context(self, camera_id: int):
        cached = self._contexts.get(camera_id)
        now = self._clock()
        if cached is None or now - cached.at > CONTEXT_TTL_S:
            cached = _Cached(self._load_context(camera_id), now)
            self._contexts[camera_id] = cached
        return cached.value

    def gallery(self, tenant_id: int) -> Gallery:
        now = self._clock()
        current = self._galleries.get(tenant_id)
        poll_interval = PROVISIONAL_GALLERY_POLL_S if self._provisional.has_pending(tenant_id) else GALLERY_POLL_S
        if current is None or now - self._gallery_checked.get(tenant_id, 0.0) >= poll_interval:
            self._gallery_checked[tenant_id] = now
            version = self._redis_version(tenant_id)
            if version is None:
                version = self._load_version(tenant_id)  # cold start / transient key loss
            if current is None or version != current.version:
                current = self._load_gallery(tenant_id)
                self._galleries[tenant_id] = current
            self._provisional.evict_below_version(tenant_id, current.version)
        return current

    def _redis_version(self, tenant_id: int) -> int | None:
        from sentinel.faces.gallery import gallery_version_key  # noqa: PLC0415

        try:
            raw = self.main.get(gallery_version_key(tenant_id))
        except Exception:
            return None
        return int(raw) if raw is not None else None

    def _track(self, camera_id: int, track_id: int) -> TrackState:
        key = (camera_id, track_id)
        state = self._tracks.get(key)
        if state is None:
            state = TrackState()
            self._tracks[key] = state
        self._tracks.move_to_end(key)
        state.last_seen = self._clock()
        while len(self._tracks) > 2048:
            self._tracks.popitem(last=False)
        return state

    def prune_tracks(self) -> None:
        now = self._clock()
        for key in [k for k, s in self._tracks.items() if now - s.last_seen > TRACK_IDLE_S]:
            del self._tracks[key]
        self._novel_clusters.prune()

    @property
    def active_clusters(self) -> int:
        return len(self._novel_clusters)

    def active_clusters_by_camera(self) -> dict[int, int]:
        return self._novel_clusters.active_counts_by_camera()

    def clear_provisional(self, enroll_key: str) -> bool:
        """Remove a pending provisional entry and unblock any track waiting on it."""
        removed = self._provisional.remove(enroll_key)
        cleared_track = False
        for state in self._tracks.values():
            if state.enroll_key == enroll_key:
                state.clear_enrolled()
                cleared_track = True
        return removed or cleared_track

    def _clear_discarded_provisional(self, enroll_key: str | None) -> bool:
        if not enroll_key:
            return False
        key = enroll_rejected_key(enroll_key)
        try:
            rejected = self.main.get(key)
        except Exception:
            return False
        if not rejected:
            return False
        self.clear_provisional(enroll_key)
        try:
            self.main.delete(key)
        except Exception:
            pass
        return True

    def _publish(self, camera_id: int, packet: dict) -> None:
        try:
            self.transient.publish(live_meta_channel(camera_id), json.dumps(packet, separators=(",", ":")))
        except Exception:
            pass  # live view degrades; matching continues

    def _emit(self, kind: str, camera_id: int, payload_fn) -> None:
        """Build a signed event; ``payload_fn(msg_id, ts)`` seals any blobs."""
        msg_id, ts = messages.new_msg_id(), self._wall()
        fields = messages.build_envelope(
            messages.EVENT_PURPOSE, kind, camera_id, payload_fn(msg_id, ts), msg_id=msg_id, ts=ts
        )
        self.main.xadd(EVENTS_STREAM, fields, maxlen=EVENTS_MAXLEN, approximate=True)
        self.metrics["events_emitted"] += 1

    # ── main loop ──────────────────────────────────────────────────────

    def poll_once(self, block_ms: int = 1000) -> int:
        try:
            batch = self.transient.xreadgroup(GROUP, self.consumer, {CROPS_STREAM: ">"}, count=16, block=block_ms)
        except Exception as exc:
            text = str(exc)
            # Real Redis: "NOGROUP No such key ... or consumer group"; some servers word it differently.
            if "NOGROUP" in text or "requires the key to exist" in text:
                self.metrics["nogroup_recreated"] += 1
                self.ensure_group()  # redis-transient restarted: stream and group are gone
                return 0
            raise
        handled = 0
        for _stream, entries in batch or []:
            for entry_id, fields in entries:
                try:
                    self.handle_crop(fields)
                except Exception:
                    logger.exception("Face crop handling failed")
                finally:
                    try:
                        self.transient.xack(CROPS_STREAM, GROUP, entry_id)
                        self.transient.xdel(CROPS_STREAM, entry_id)  # crops never linger
                    except Exception:
                        pass
                handled += 1
        return handled

    def handle_crop(self, fields: dict) -> None:
        f = {(k.decode() if isinstance(k, bytes) else k): v for k, v in fields.items()}
        try:
            msg_id = f["msg_id"].decode() if isinstance(f["msg_id"], bytes) else f["msg_id"]
            camera_id = int(f["camera_id"])
            track_id = int(f["track"])
            capture_ts = float(f["ts"])
            blob = f["blob"] if isinstance(f["blob"], bytes) else f["blob"].encode()
        except (KeyError, ValueError):
            self.metrics["crops_rejected"] += 1
            return
        if self._wall() - capture_ts > CROP_MAX_AGE_S:
            self.metrics["crops_stale"] += 1
            return
        try:
            payload = json.loads(messages.open_crop(camera_id, track_id, capture_ts, msg_id, blob))
        except (messages.MessageRejected, ValueError):
            self.metrics["crops_rejected"] += 1
            return
        ctx = self.context(camera_id)
        if ctx is None or not ctx.gate.open:
            self.metrics["crops_gate_closed"] += 1  # re-check: the gate may have closed since capture
            return
        self.metrics["crops_consumed"] += 1
        self.last_crop_at = self._wall()

        import cv2  # noqa: PLC0415

        aligned = cv2.imdecode(np.frombuffer(base64.b64decode(payload["aligned"]), np.uint8), cv2.IMREAD_COLOR)
        if aligned is None or aligned.shape[:2] != (112, 112):
            self.metrics["crops_rejected"] += 1
            return
        thumb = base64.b64decode(payload["thumb"])
        quality = payload.get("quality") or {}
        emb = l2n(self.embedder.embed(aligned))
        gallery = self.gallery(ctx.tenant_id)
        state = self._track(camera_id, track_id)
        trace = self._trace(camera_id)
        who = f"track #{track_id}"
        result = gallery.match(emb)
        packet = {"t": "f", "seq": payload.get("seq"), "ts": capture_ts, "id": track_id,
                  "fb": payload.get("fb"), "q": quality.get("score"), "identity_id": None,
                  "provisional": False, "band": None}

        if payload.get("overlapping") or payload.get("box_jump"):
            state.abort_collection()

        if result.kind == "candidate":
            agreed = state.record(result.identity_id)
            agree_n = sum(1 for d in state.decisions if d == result.identity_id)
            ident = gallery.identities[result.identity_id]
            packet.update(identity_id=result.identity_id, provisional=ident.provisional,
                          band=band_for(result.top1), n=f"{agree_n}/{len(state.decisions)}")
            if agreed is None:
                packet["st"] = "matching"
                self._publish(camera_id, packet)
                return
            packet["st"] = "known"
            self.metrics["recognized"] += 1
            state.abort_collection()
            self._novel_clusters.clear_matching(camera_id, emb, threshold=RECOGNIZED, clear_guards=True)
            try:
                self.transient.set(resolved_key(camera_id, track_id), str(agreed), ex=RESOLVED_TTL_S)
            except Exception:
                pass
            self._publish(camera_id, packet)
            last = state.last_recognized
            now = self._clock()
            if last is None or last[0] != agreed or now - last[1] >= RECOGNIZED_REPEAT_S:
                state.last_recognized = (agreed, now)
                provenance = " · auto-enrolled, unverified" if ident.provisional else ""
                trace.emit(
                    "face",
                    f"identity: {who} → {{identity}} · {band_for(result.top1)} match "
                    f"(similarity {result.top1:.2f}, not a probability) · {agree_n}/{len(state.decisions)} "
                    f"frames agree{provenance}",
                    track=track_id, identity_id=agreed, st="known",
                )
                self._emit("recognized", camera_id, lambda mid, ts: {
                    "identity_id": agreed, "track": track_id, "similarity": round(result.top1, 4),
                    "margin": round(result.margin, 4), "band": band_for(result.top1),
                    "agree": f"{agree_n}/{len(state.decisions)}", "quality": quality,
                    "thumb": messages.seal_blob(camera_id, mid, ts, "recognized", thumb),
                })
            if gallery.growth_allowed(agreed, result.top1, result.margin, float(quality.get("yaw", 0))) and \
                    passes_auto_enroll_gate(quality) and not payload.get("overlapping"):
                vec = emb.astype("<f4").tobytes()
                self._emit("grow_sample", camera_id, lambda mid, ts: {
                    "identity_id": agreed, "track": track_id, "similarity": round(result.top1, 4),
                    "quality": quality,
                    "embedding": messages.seal_blob(camera_id, mid, ts, "grow_sample", vec),
                })
            return

        state.record(None)
        if result.kind == "uncertain":
            self.metrics["uncertain"] += 1
            packet["st"] = "uncertain"
            self._publish(camera_id, packet)
            if not ctx.auto_enroll or payload.get("overlapping") or payload.get("box_jump"):
                if not ctx.auto_enroll:
                    state.abort_collection()
                trace.emit_throttled(
                    f"uncertain:{camera_id}:{track_id}", 5.0, "face",
                    f"identity: {who} is uncertain (closest similarity {result.top1:.2f} is between the "
                    f"new-person and match bands) → not recognised, not enrolled",
                    track=track_id,
                )
                return
            track_aborted = state.record_uncertain(result.top1)
            cluster_aborted = self._novel_clusters.record_uncertain(
                camera_id, emb, result.top1, ts=capture_ts
            )
            if track_aborted or cluster_aborted:
                self.metrics["uncertain_aborted"] += 1
                for prev in state.collected:
                    self._novel_clusters.clear_matching(camera_id, prev.embedding, threshold=PAIRWISE_MIN)
                self._novel_clusters.clear_matching(camera_id, emb, threshold=PAIRWISE_MIN)
                state.abort_collection(clear_uncertain=False)
                trace.emit_throttled(
                    f"uncertain_abort:{camera_id}:{track_id}", 5.0, "face",
                    f"identity: {who} is uncertain (closest similarity {result.top1:.2f} is between the "
                    f"new-person and match bands) → not recognised, enrollment aborted",
                    track=track_id,
                )
            else:
                trace.emit_throttled(
                    f"uncertain:{camera_id}:{track_id}", 5.0, "face",
                    f"identity: {who} is uncertain (closest similarity {result.top1:.2f} is between the "
                    f"new-person and match bands) → pausing enrollment, not recognised",
                    track=track_id,
                )
            return

        self.metrics["novel"] += 1
        if gallery.is_suppressed(emb):
            packet["st"] = "none"
            self._publish(camera_id, packet)
            trace.emit_throttled(
                f"suppressed:{camera_id}:{track_id}", 30.0, "face",
                f"identity: {who} matches a do-not-re-enroll request → not stored", track=track_id,
            )
            return
        if not ctx.auto_enroll:
            packet["st"] = "none"
            self._publish(camera_id, packet)
            trace.emit_throttled(
                f"unknown:{camera_id}:{track_id}", 10.0, "face",
                f"identity: {who} is not enrolled → unknown person, nothing stored ({ctx.auto_enroll_reason})",
                track=track_id,
            )
            return
        if state.enrolled:
            if not (state.enroll_key and self._clear_discarded_provisional(state.enroll_key)):
                packet["st"] = "new"
                self._publish(camera_id, packet)
                return
        while (provisional_key := self._provisional.matches(emb, tenant_id=ctx.tenant_id)) is not None:
            if not self._clear_discarded_provisional(provisional_key):
                packet["st"] = "new"
                self._publish(camera_id, packet)
                return  # already proposed; waiting for the worker to commit it
        eff_min_iod = AUTO_ENROLL_MIN_IOD
        tier = auto_enroll_tier(quality)
        if tier is None or payload.get("overlapping") or payload.get("box_jump"):
            packet.update(st="lowq", n=f"{len(state.collected)}/{state.target_samples}")
            self._publish(camera_id, packet)
            trace.emit_throttled(
                f"lowq:{camera_id}:{track_id}", 5.0, "face",
                f"identity: {who} is a new person, but this view is not good enough to enroll "
                f"(needs a sharp, frontal face with eyes at least {eff_min_iod:g} px apart)",
                track=track_id,
            )
            return
        state.record_novel_decision(result.top1)
        cluster_guard_tripped = self._novel_clusters.check_novel_guard(
            camera_id, emb, result.top1, ts=capture_ts
        )
        if state.uncertain_tripped or cluster_guard_tripped:
            state.abort_collection(clear_uncertain=False)
            packet["st"] = "uncertain"
            self._publish(camera_id, packet)
            trace.emit_throttled(
                f"uncertain_hold:{camera_id}:{track_id}", 5.0, "face",
                f"identity: {who} recently matched near the uncertain band → holding enrollment",
                track=track_id,
            )
            return
        sample = Sample(emb, quality, capture_ts, thumb)
        ready = state.offer_sample(sample, tier=tier)
        if ready:
            samples = list(state.collected)
            first_ts = state.first_ts or samples[0].ts
            packet.update(st="new", n=f"{len(samples)}/{len(samples)}")
            self._publish(camera_id, packet)
            self._emit_enroll_new(
                camera_id=camera_id,
                track_id=track_id,
                state=state,
                trace=trace,
                who=who,
                samples=samples,
                first_ts=first_ts,
                via_cluster=False,
                tenant_id=ctx.tenant_id,
                baseline_gallery_version=gallery.version,
            )
            return

        cluster_status, cluster_samples = self._novel_clusters.offer(
            camera_id,
            sample,
            tier=tier,
            min_spacing_s=ENROLL_SAMPLE_SPACING_S,
            similarity=result.top1,
            check_guard=False,
        )
        if cluster_status == "ready" and cluster_samples:
            first_ts = cluster_samples[0].ts
            packet.update(st="new", n=f"{len(cluster_samples)}/{len(cluster_samples)}")
            self._publish(camera_id, packet)
            self._emit_enroll_new(
                camera_id=camera_id,
                track_id=track_id,
                state=state,
                trace=trace,
                who=who,
                samples=cluster_samples,
                first_ts=first_ts,
                via_cluster=True,
                tenant_id=ctx.tenant_id,
                baseline_gallery_version=gallery.version,
            )
            return
        if cluster_status == "skipped_ambiguous":
            self.metrics["cluster_skipped_ambiguous"] += 1

        target = state.target_samples
        packet.update(st="new", n=f"{len(state.collected)}/{target}")
        self._publish(camera_id, packet)
        trace.emit_throttled(
            f"collect:{camera_id}:{track_id}:{len(state.collected)}", 30.0, "face",
            f"identity: {who} is a new person → collecting enrollment samples "
            f"{len(state.collected)}/{target} (at least {ENROLL_SAMPLE_SPACING_S:g} s apart)",
            track=track_id,
        )

    def _emit_enroll_new(
        self,
        *,
        camera_id: int,
        track_id: int,
        state: TrackState,
        trace,
        who: str,
        samples: list[Sample],
        first_ts: float,
        via_cluster: bool,
        tenant_id: int | None = None,
        baseline_gallery_version: int | None = None,
    ) -> None:
        enroll_key = f"{camera_id}:{track_id}:{first_ts:.3f}"
        best_thumb = max(samples, key=lambda s: float(s.quality.get("sharpness", 0))).thumb
        mean = quality_weighted_mean(samples)
        self._emit("enroll_new", camera_id, lambda mid, ts: {
            "enroll_key": enroll_key, "track": track_id, "first_ts": first_ts,
            "samples": [
                {"quality": s.quality,
                 "embedding": messages.seal_blob(camera_id, mid, ts, f"enroll_new:{i}", s.embedding.astype("<f4").tobytes())}
                for i, s in enumerate(samples)
            ],
            "thumb": messages.seal_blob(camera_id, mid, ts, "enroll_new:thumb", best_thumb),
        })
        state.enrolled = True
        state.enroll_key = enroll_key
        state.abort_collection()
        self._novel_clusters.clear_matching(camera_id, mean, threshold=PAIRWISE_MIN, clear_guards=True)
        for sample in samples:
            self._novel_clusters.clear_matching(camera_id, sample.embedding, threshold=PAIRWISE_MIN, clear_guards=True)
        for (cam_id, _tid), other_state in self._tracks.items():
            if cam_id == camera_id and other_state is not state and other_state.collected:
                if any(
                    (other_vec := l2n(s.embedding)).shape == mean.shape
                    and float(np.dot(mean, other_vec)) >= PAIRWISE_MIN
                    for s in other_state.collected
                ):
                    other_state.abort_collection()
        self._provisional.add_bundle(
            enroll_key,
            [*(s.embedding for s in samples), mean],
            baseline_gallery_version=baseline_gallery_version,
            tenant_id=tenant_id,
        )
        self.metrics["enroll_proposed"] += 1
        if via_cluster:
            self.metrics["cluster_enrolled"] += 1
        trace.emit(
            "face",
            f"identity: {who} is a new person at a consented site → proposed as a provisional identity "
            "(auto-enrolled, unverified until linked to a signed release)",
            track=track_id,
        )

    # ── heartbeat / metrics ────────────────────────────────────────────

    def heartbeat(self) -> None:
        body = {
            "device_id": self.device_id,
            "state": "ready" if self.models_verified else "degraded",
            "models_verified": self.models_verified,
            "loop_tick_at": self._wall(),
            "last_crop_received_at": self.last_crop_at,
            "gallery_versions": {str(t): g.version for t, g in self._galleries.items()},
            "provisional_pending": len(self._provisional),
            "active_clusters": self.active_clusters,
            "active_clusters_by_camera": {
                str(cam): cnt for cam, cnt in self.active_clusters_by_camera().items()
            },
        }
        envelope = messages.build_envelope(
            messages.HEARTBEAT_PURPOSE, "heartbeat", 0, body, ts=self._wall()
        )
        try:
            self.main.set(HEARTBEAT_KEY, json.dumps(envelope), ex=30)
            self.main.hset(METRICS_KEY, mapping={k: str(v) for k, v in self.metrics.items()})
            self.main.expire(METRICS_KEY, 120)
        except Exception:
            logger.debug("Heartbeat write failed", exc_info=True)


def read_heartbeat(raw, *, now: float | None = None, max_age: float = 30.0) -> dict | None:
    """Verify a stored heartbeat (signature + freshness); None if missing or invalid."""
    if not raw:
        return None
    try:
        fields = json.loads(raw)
        env = messages.open_envelope(
            messages.HEARTBEAT_PURPOSE, fields, now=now, max_age=max_age, allowed_types=frozenset({"heartbeat"})
        )
    except (ValueError, messages.MessageRejected):
        return None
    return env.payload


# ── process entry point ──────────────────────────────────────────────────


def main() -> None:  # pragma: no cover - exercised by the Docker E2E
    import threading

    from sentinel.config import load_config
    from sentinel.faces.engine import FaceEmbedder
    from sentinel.faces.gallery import gallery_version, load_gallery
    from sentinel.faces.gates import load_camera_context
    from sentinel.faces.model_manifest import EMBEDDER_MODEL, face_models_dir, resolve_face_models
    from sentinel.inference.gpu import GPUUnavailableError, require_gpu
    from sentinel.inference.trace import InferenceTrace
    from sentinel.models.base import get_engine
    from sentinel.utils.logging import setup_logging
    from sentinel.utils.transient_redis import get_transient_redis

    import redis

    setup_logging()
    config = load_config()
    stop_requested = False

    def _request_stop(*_) -> None:
        nonlocal stop_requested
        stop_requested = True

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, _request_stop)
        signal.signal(signal.SIGINT, _request_stop)

    def _idle_sleep(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while not stop_requested and time.monotonic() < deadline:
            time.sleep(min(1.0, max(0.05, deadline - time.monotonic())))

    if not config.faces.enabled:
        logger.info("Faces service idling cleanly because faces.enabled=false")
        while not stop_requested:
            _idle_sleep(30.0)
        return

    from sentinel.faces.model_manifest import FaceModelError  # noqa: PLC0415
    from sentinel.inference.gpu import configure_gpu_vram_ledger  # noqa: PLC0415

    embedder = None
    while not stop_requested:
        try:
            gpu = require_gpu(0)
            vram_ledger = configure_gpu_vram_ledger(
                gpu,
                role="faces",
                apply_hardware_caps=False,
            )
            path = resolve_face_models(face_models_dir(config))[EMBEDDER_MODEL]
            embedder = FaceEmbedder(
                path,
                device_id=gpu.device_index,
                vram_ledger=vram_ledger,
            )
            logger.info("Faces service ready on GPU %s", gpu.name)
            break
        except (GPUUnavailableError, FaceModelError, ImportError, RuntimeError) as exc:
            logger.warning("Faces service standby (%s); re-checking in 30 s", exc)
            _idle_sleep(30.0)

    if stop_requested or embedder is None:
        return

    loop = asyncio.new_event_loop()
    engine = get_engine(config.database.url)

    def run_db(fn):
        async def go():
            from sqlalchemy.ext.asyncio import async_sessionmaker  # noqa: PLC0415

            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                return await fn(session)
        return loop.run_until_complete(go())

    main_redis = redis.Redis.from_url(
        config.redis.url,
        socket_connect_timeout=5,
        socket_timeout=5,
    )
    transient = get_transient_redis(config, socket_timeout=5)
    service = FacesService(
        embedder=embedder,
        transient=transient,
        main=main_redis,
        load_context=lambda cam: run_db(lambda s: load_camera_context(s, cam, faces_enabled=config.faces.enabled)),
        load_gallery=lambda tid: run_db(lambda s: load_gallery(s, tid)),
        load_version=lambda tid: run_db(lambda s: gallery_version(s, tid)),
        trace_factory=lambda cam: InferenceTrace(main_redis, cam),
        device_id=os.getenv("SENTINEL_DEVICE_ID", ""),
    )

    def stop(*_):
        _request_stop()
        service.running = False

    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
    last_beat = 0.0
    try:
        while service.running and not stop_requested:
            try:
                service.ensure_group()
                while service.running and not stop_requested:
                    service.poll_once(block_ms=1000)
                    now = time.monotonic()
                    if now - last_beat >= HEARTBEAT_EVERY_S:
                        last_beat = now
                        service.heartbeat()
                        service.prune_tracks()
            except redis.RedisError as exc:
                logger.warning("Faces service Redis error (%s); retrying in 2 s", exc)
                _idle_sleep(2.0)
    finally:
        for sock in (main_redis, transient):
            try:
                sock.close()
            except Exception:
                pass
        loop.run_until_complete(engine.dispose())
        loop.close()
