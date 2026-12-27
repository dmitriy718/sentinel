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
from sentinel.faces.gallery import EMBEDDING_MODEL, embedding_to_bytes
from sentinel.faces.live import CROPS_STREAM, resolved_key
from sentinel.faces.model_manifest import get_embedding_model_spec
from sentinel.utils.transient_redis import live_meta_channel
from sentinel.faces.matching import (
    AUTO_ENROLL_MIN_IOD,
    ENROLL_SAMPLE_SPACING_S,
    ENROLL_SAMPLES_FAST,
    Gallery,
    NovelFaceClusterQueue,
    PAIRWISE_MIN,
    ProvisionalMap,
    Sample,
    TrackState,
    auto_enroll_skip_reason,
    auto_enroll_tier,
    band_for,
    enroll_rejected_key,
    l2n,
    passes_auto_enroll_gate,
    quality_weighted_mean,
    resolve_auto_enroll_thresholds,
    validated_recognized_threshold,
)

logger = logging.getLogger("sentinel.faces.service")

GROUP = "faces"
EVENTS_STREAM = "sentinel:faces:events"
EVENTS_MAXLEN = 10_000
HEARTBEAT_KEY = "sentinel:faces:heartbeat"
METRICS_KEY = "sentinel:faces:metrics"
SERVICE_FUNNEL_KEY_PREFIX = "sentinel:faces:service_funnel:"
SERVICE_FUNNEL_TTL_SECONDS = 120


def service_funnel_key(camera_id: int) -> str:
    return f"{SERVICE_FUNNEL_KEY_PREFIX}{int(camera_id)}"
CROP_MAX_AGE_S = 2.0
RESOLVED_TTL_S = 5  # resolved tracks are re-verified every 5 s
CONTEXT_TTL_S = 1.0
MAX_ALIGNED_BYTES = 2 * 1024 * 1024
MAX_ALIGNED_SIDE = 512
MAX_ALIGNED_PIXELS = 512 * 512
GALLERY_POLL_S = 5.0
PROVISIONAL_GALLERY_POLL_S = 0.5
HEARTBEAT_EVERY_S = 10.0
TRACK_IDLE_S = 60.0
RECOGNIZED_REPEAT_S = 5.0




@dataclass
class _Cached:
    value: object
    at: float
    version: int | None = None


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
        gpu_coordinator=None,
        vram_ledger=None,
        worker_id: str | None = None,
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
        self._camera_funnel: dict[int, dict[str, int]] = {}
        self.metrics = {
            "crops_consumed": 0, "crops_stale": 0, "crops_rejected": 0, "crops_gate_closed": 0,
            "nogroup_recreated": 0, "recognized": 0, "uncertain": 0, "uncertain_aborted": 0,
            "novel": 0, "enroll_proposed": 0, "tier_a_enrolled": 0, "tier_b_enrolled": 0,
            "cluster_enrolled": 0, "cluster_skipped_ambiguous": 0, "events_emitted": 0,
        }
        self.last_crop_at: float | None = None
        self.running = True
        self.consumer = f"faces-{os.getpid()}"
        self.gpu_coordinator = gpu_coordinator
        self.vram_ledger = vram_ledger
        self.worker_id = str(worker_id or self.consumer)

    @property
    def embedding_model(self) -> str:
        return str(getattr(self.embedder, "model_id", EMBEDDING_MODEL) or EMBEDDING_MODEL)

    @property
    def embedding_dim(self) -> int:
        configured = getattr(self.embedder, "embedding_dim", None)
        if configured is not None:
            return int(configured)
        return get_embedding_model_spec(self.embedding_model).dim

    @property
    def encryption_version(self) -> str:
        configured = getattr(self.embedder, "encryption_version", None)
        if configured:
            return str(configured)
        return get_embedding_model_spec(self.embedding_model).encryption_version

    # ── plumbing ───────────────────────────────────────────────────────

    def _bump_camera_funnel(self, camera_id: int, field: str, delta: int = 1) -> None:
        counts = self._camera_funnel.setdefault(int(camera_id), {})
        counts[field] = counts.get(field, 0) + delta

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

    def _redis_context_version(self, camera_id: int) -> int | None:
        try:
            raw = self.main.get(f"sentinel:faces:context_version:{int(camera_id)}")
        except Exception:
            return None
        if raw is None:
            return None
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    def context(self, camera_id: int):
        cached = self._contexts.get(camera_id)
        now = self._clock()
        remote_version = self._redis_context_version(camera_id)
        if (
            cached is None
            or now - cached.at > CONTEXT_TTL_S
            or (remote_version is not None and cached.version != remote_version)
        ):
            cached = _Cached(self._load_context(camera_id), now, version=remote_version)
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

    def _drain_gpu_for_pause(self) -> None:
        try:
            import torch  # noqa: PLC0415

            if torch.cuda.is_available():
                torch.cuda.synchronize()
        except Exception:
            logger.debug("Faces GPU pause CUDA sync skipped", exc_info=True)

    def check_gpu_pause(self) -> bool:
        """Poll coordinator for an active GPU pause request; graceful no-op if unavailable."""
        if self.gpu_coordinator is None:
            return False
        try:
            return bool(
                self.gpu_coordinator.ack_pause_if_requested(
                    self.worker_id,
                    drain_fn=self._drain_gpu_for_pause,
                )
            )
        except Exception:
            logger.debug("Faces GPU pause coordinator poll skipped", exc_info=True)
            return False

    def poll_once(self, block_ms: int = 1000) -> int:
        if self.check_gpu_pause():
            time.sleep(min(0.05, max(0.01, float(block_ms) / 1000.0)))
            return 0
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
            self._bump_camera_funnel(camera_id, "drop_stale")
            return
        try:
            payload = json.loads(messages.open_crop(camera_id, track_id, capture_ts, msg_id, blob))
        except (messages.MessageRejected, ValueError):
            self.metrics["crops_rejected"] += 1
            self._bump_camera_funnel(camera_id, "drop_rejected")
            return
        ctx = self.context(camera_id)
        if ctx is None or not ctx.gate.open:
            self.metrics["crops_gate_closed"] += 1  # re-check: the gate may have closed since capture
            self._bump_camera_funnel(camera_id, "drop_gate_closed")
            return
        self.metrics["crops_consumed"] += 1
        self._bump_camera_funnel(camera_id, "crops_consumed")
        self.last_crop_at = self._wall()

        import cv2  # noqa: PLC0415

        from sentinel.faces.engine import ImageDecodeError, image_dimensions  # noqa: PLC0415

        try:
            aligned_bytes = base64.b64decode(payload["aligned"], validate=True)
            if not aligned_bytes or len(aligned_bytes) > MAX_ALIGNED_BYTES:
                raise ImageDecodeError("Aligned crop exceeds byte limit")
            aw, ah = image_dimensions(aligned_bytes)
            if aw < 1 or ah < 1 or aw > MAX_ALIGNED_SIDE or ah > MAX_ALIGNED_SIDE or aw * ah > MAX_ALIGNED_PIXELS:
                raise ImageDecodeError("Aligned crop dimensions exceed limit")
        except (KeyError, TypeError, ValueError, ImageDecodeError):
            self.metrics["crops_rejected"] += 1
            self._bump_camera_funnel(camera_id, "drop_rejected")
            return

        aligned = cv2.imdecode(np.frombuffer(aligned_bytes, np.uint8), cv2.IMREAD_COLOR)
        if aligned is None or aligned.shape[:2] != (112, 112):
            self.metrics["crops_rejected"] += 1
            self._bump_camera_funnel(camera_id, "drop_rejected")
            return
        thumb = base64.b64decode(payload["thumb"])
        quality = payload.get("quality") or {}
        emb = l2n(self.embedder.embed(aligned))
        model_id = self.embedding_model
        model_dim = self.embedding_dim
        if emb.shape != (model_dim,):
            self.metrics["crops_rejected"] += 1
            self._bump_camera_funnel(camera_id, "drop_rejected")
            return
        gallery = self.gallery(ctx.tenant_id)
        state = self._track(camera_id, track_id)
        trace = self._trace(camera_id)
        who = f"track #{track_id}"
        ctx_rec = getattr(ctx, "recognized_threshold", None)
        eff_recognized = validated_recognized_threshold(ctx_rec, gallery.recognized_threshold)
        ctx_min_iod = getattr(ctx, "auto_enroll_min_iod", None)
        ctx_max_yaw = getattr(ctx, "auto_enroll_max_yaw", None)
        ctx_min_score = getattr(ctx, "auto_enroll_min_score", None)
        result = gallery.match(emb, model_name=model_id, recognized_threshold=eff_recognized)
        packet = {"t": "f", "seq": payload.get("seq"), "ts": capture_ts, "id": track_id,
                  "fb": payload.get("fb"), "q": quality.get("score"), "identity_id": None,
                  "provisional": False, "band": None}

        if payload.get("overlapping") or payload.get("box_jump"):
            state.abort_collection()

        if result.kind == "candidate":
            agreed = state.record(result.identity_id)
            agree_n = sum(1 for d in state.decisions if d == result.identity_id)
            ident = gallery.identity_for(result.identity_id, model_id) or gallery.identities[result.identity_id]
            band = band_for(result.top1, recognized_threshold=eff_recognized)
            packet.update(identity_id=result.identity_id, provisional=ident.provisional,
                          band=band, n=f"{agree_n}/{len(state.decisions)}")
            if agreed is None:
                packet["st"] = "matching"
                self._publish(camera_id, packet)
                return
            packet["st"] = "known"
            self.metrics["recognized"] += 1
            self._bump_camera_funnel(camera_id, "recognized")
            state.abort_collection()
            self._novel_clusters.clear_matching(camera_id, emb, threshold=eff_recognized, clear_guards=True)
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
                    f"identity: {who} → {{identity}} · {band} match "
                    f"(similarity {result.top1:.2f}, not a probability) · {agree_n}/{len(state.decisions)} "
                    f"frames agree{provenance}",
                    track=track_id, identity_id=agreed, st="known",
                )
                self._emit("recognized", camera_id, lambda mid, ts: {
                    "identity_id": agreed, "track": track_id, "similarity": round(result.top1, 4),
                    "margin": round(result.margin, 4), "band": band,
                    "agree": f"{agree_n}/{len(state.decisions)}", "quality": quality,
                    "embedding_model": model_id,
                    "embedding_dim": model_dim,
                    "thumb": messages.seal_blob(camera_id, mid, ts, "recognized", thumb),
                })
            if gallery.growth_allowed(
                agreed,
                result.top1,
                result.margin,
                float(quality.get("yaw", 0)),
                model_name=model_id,
            ) and \
                    passes_auto_enroll_gate(
                        quality,
                        min_iod=ctx_min_iod,
                        max_yaw=ctx_max_yaw,
                        min_score=ctx_min_score,
                    ) and not payload.get("overlapping"):
                vec = embedding_to_bytes(emb, model=model_id, expected_dim=model_dim)
                enc_ver = self.encryption_version
                self._emit("grow_sample", camera_id, lambda mid, ts: {
                    "identity_id": agreed, "track": track_id, "similarity": round(result.top1, 4),
                    "quality": quality,
                    "embedding_model": model_id,
                    "embedding_dim": model_dim,
                    "encryption_version": enc_ver,
                    "embedding": messages.seal_blob(camera_id, mid, ts, "grow_sample", vec),
                })
            return

        state.record(None)
        if result.kind == "uncertain":
            self.metrics["uncertain"] += 1
            self._bump_camera_funnel(camera_id, "uncertain")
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
                self._bump_camera_funnel(camera_id, "drop_uncertain_aborted")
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
        self._bump_camera_funnel(camera_id, "novel")
        if gallery.is_suppressed(emb, model_name=model_id):
            self._bump_camera_funnel(camera_id, "drop_suppressed")
            packet["st"] = "none"
            self._publish(camera_id, packet)
            trace.emit_throttled(
                f"suppressed:{camera_id}:{track_id}", 30.0, "face",
                f"identity: {who} matches a do-not-re-enroll request → not stored", track=track_id,
            )
            return
        if not ctx.auto_enroll:
            self._bump_camera_funnel(camera_id, "drop_auto_enroll_off")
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
                self._bump_camera_funnel(camera_id, "drop_provisional_pending")
                packet["st"] = "new"
                self._publish(camera_id, packet)
                return
        while (provisional_key := self._provisional.matches(emb, tenant_id=ctx.tenant_id)) is not None:
            if not self._clear_discarded_provisional(provisional_key):
                self._bump_camera_funnel(camera_id, "drop_provisional_pending")
                packet["st"] = "new"
                self._publish(camera_id, packet)
                return  # already proposed; waiting for the worker to commit it
        resolved_ae = resolve_auto_enroll_thresholds(
            min_iod=ctx_min_iod,
            max_yaw=ctx_max_yaw,
            min_score=ctx_min_score,
        )
        eff_min_iod = resolved_ae[0] if resolved_ae is not None else AUTO_ENROLL_MIN_IOD
        tier = auto_enroll_tier(
            quality,
            min_iod=ctx_min_iod,
            max_yaw=ctx_max_yaw,
            min_score=ctx_min_score,
        )
        if tier is None or payload.get("overlapping") or payload.get("box_jump"):
            if payload.get("overlapping"):
                skip_reason = "overlapping"
            elif payload.get("box_jump"):
                skip_reason = "box_jump"
            else:
                skip_reason = auto_enroll_skip_reason(
                    quality,
                    min_iod=ctx_min_iod,
                    max_yaw=ctx_max_yaw,
                    min_score=ctx_min_score,
                )
            self._bump_camera_funnel(camera_id, f"drop_{skip_reason}")
            packet.update(st="lowq", n=f"{len(state.collected)}/{state.target_samples}")
            self._publish(camera_id, packet)
            trace.emit_throttled(
                f"lowq:{camera_id}:{track_id}:{skip_reason}", 5.0, "face",
                f"identity: {who} is a new person, but this view is not good enough to enroll "
                f"({skip_reason}; needs a sharp, frontal face with eyes at least {eff_min_iod:g} px apart)",
                track=track_id,
            )
            return
        state.record_novel_decision(result.top1)
        cluster_guard_tripped = self._novel_clusters.check_novel_guard(
            camera_id, emb, result.top1, ts=capture_ts
        )
        if state.uncertain_tripped or cluster_guard_tripped:
            self._bump_camera_funnel(camera_id, "drop_uncertain_hold")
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
            enroll_tier = (
                "tier_a"
                if state.collected_tiers and all(t == "tier_a" for t in state.collected_tiers)
                else "tier_b"
            )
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
                enroll_tier=enroll_tier,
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
            enroll_tier = "tier_a" if len(cluster_samples) == ENROLL_SAMPLES_FAST else "tier_b"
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
                enroll_tier=enroll_tier,
                tenant_id=ctx.tenant_id,
                baseline_gallery_version=gallery.version,
            )
            return
        if cluster_status == "skipped_ambiguous":
            self.metrics["cluster_skipped_ambiguous"] += 1
            self._bump_camera_funnel(camera_id, "drop_cluster_ambiguous")
        elif cluster_status == "too_soon":
            self._bump_camera_funnel(camera_id, "drop_too_soon")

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
        enroll_tier: str = "tier_b",
        tenant_id: int | None = None,
        baseline_gallery_version: int | None = None,
    ) -> None:
        enroll_key = f"{camera_id}:{track_id}:{first_ts:.3f}"
        best_thumb = max(samples, key=lambda s: float(s.quality.get("sharpness", 0))).thumb
        mean = quality_weighted_mean(samples)
        model_id = self.embedding_model
        model_dim = self.embedding_dim
        enc_ver = self.encryption_version
        self._emit("enroll_new", camera_id, lambda mid, ts: {
            "enroll_key": enroll_key, "track": track_id, "first_ts": first_ts,
            "embedding_model": model_id,
            "embedding_dim": model_dim,
            "encryption_version": enc_ver,
            "samples": [
                {"quality": s.quality,
                 "embedding_model": model_id,
                 "embedding_dim": model_dim,
                 "encryption_version": enc_ver,
                 "embedding": messages.seal_blob(
                     camera_id, mid, ts, f"enroll_new:{i}",
                     embedding_to_bytes(s.embedding, model=model_id, expected_dim=model_dim),
                 )}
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
        self._bump_camera_funnel(camera_id, "enroll_proposed")
        if enroll_tier == "tier_a":
            self.metrics["tier_a_enrolled"] += 1
            self._bump_camera_funnel(camera_id, "tier_a_enrolled")
        else:
            self.metrics["tier_b_enrolled"] += 1
            self._bump_camera_funnel(camera_id, "tier_b_enrolled")
        if via_cluster:
            self.metrics["cluster_enrolled"] += 1
            self._bump_camera_funnel(camera_id, "cluster_enrolled")
        trace.emit(
            "face",
            f"identity: {who} is a new person at a consented site → proposed as a provisional identity "
            "(auto-enrolled, unverified until linked to a signed release)",
            track=track_id,
        )

    # ── heartbeat / metrics ────────────────────────────────────────────

    def heartbeat(self) -> None:
        clusters_by_cam = self.active_clusters_by_camera()
        body = {
            "device_id": self.device_id,
            "state": "ready" if self.models_verified else "degraded",
            "models_verified": self.models_verified,
            "embedding_model": self.embedding_model,
            "embedding_dim": self.embedding_dim,
            "loop_tick_at": self._wall(),
            "last_crop_received_at": self.last_crop_at,
            "gallery_versions": {str(t): g.version for t, g in self._galleries.items()},
            "provisional_pending": len(self._provisional),
            "active_clusters": self.active_clusters,
            "active_clusters_by_camera": {
                str(cam): cnt for cam, cnt in clusters_by_cam.items()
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
        if self.gpu_coordinator is not None:
            try:
                self.gpu_coordinator.heartbeat_worker(
                    self.worker_id,
                    role="faces",
                    pid=os.getpid(),
                )
            except Exception:
                logger.debug("Faces GPU worker heartbeat failed", exc_info=True)
        if self.vram_ledger is not None:
            try:
                self.vram_ledger.renew_own_redis_leases(self.main)
            except Exception:
                logger.debug("Faces VRAM lease renewal failed", exc_info=True)
        for cam_id in set(self._camera_funnel) | set(clusters_by_cam):
            counts = dict(self._camera_funnel.get(cam_id, {}))
            for base_field in (
                "crops_consumed",
                "recognized",
                "uncertain",
                "novel",
                "enroll_proposed",
                "tier_a_enrolled",
                "tier_b_enrolled",
                "cluster_enrolled",
            ):
                counts.setdefault(base_field, 0)
            counts["active_clusters"] = int(clusters_by_cam.get(cam_id, 0))
            try:
                key = service_funnel_key(cam_id)
                self.main.hset(key, mapping={k: str(v) for k, v in counts.items()})
                self.main.expire(key, SERVICE_FUNNEL_TTL_SECONDS)
            except Exception:
                logger.debug("Service funnel write failed for camera %s", cam_id, exc_info=True)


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


def _validate_faces_startup(config) -> None:
    """Validate startup configuration for the faces worker; fail closed in production."""
    from sentinel.startup_validation import validate_startup_config

    report = validate_startup_config(config, role="faces")
    for finding in report.warnings:
        logger.warning(
            "Startup validation warning [%s/%s]: %s",
            finding.component,
            finding.code,
            finding.message,
        )
    for finding in report.errors:
        logger.error(
            "Startup validation error [%s/%s]: %s",
            finding.component,
            finding.code,
            finding.message,
        )
    if config.environment == "production" and not report.ok:
        summary = "; ".join(f"{f.code}: {f.message}" for f in report.errors)
        raise RuntimeError(
            f"Refusing to start Sentinel faces worker in production with fatal configuration errors: {summary}"
        )


def _release_faces_redis_vram_leases(vram_ledger, redis_client, gpu_uuid: str | None = None) -> None:
    """Release own Redis VRAM leases cleanly on faces worker shutdown or retry."""
    if vram_ledger is None or redis_client is None:
        return
    from sentinel.gpu_runtime.vram_ledger import SLOT_FACE_ORT_P2
    from sentinel.inference.gpu import FACES_VRAM_LEASE_TAG

    uid = gpu_uuid or f"gpu-{vram_ledger.device_index}"
    released: set[tuple[str, str]] = set()
    try:
        leases = vram_ledger.read_redis_leases(redis_client, gpu_uuid=uid)
        for lease in leases.values():
            if lease.get("owner_id") == vram_ledger.owner_id:
                slot_name = str(lease.get("slot") or "")
                tag = str(lease.get("tag") or "")
                if slot_name and tag:
                    vram_ledger.release_redis_slot(redis_client, slot_name, tag, gpu_uuid=uid)
                    released.add((slot_name, tag))
    except Exception:
        logger.debug("Could not enumerate faces Redis VRAM leases on shutdown", exc_info=True)
    if (SLOT_FACE_ORT_P2, FACES_VRAM_LEASE_TAG) not in released:
        try:
            vram_ledger.release_redis_slot(
                redis_client, SLOT_FACE_ORT_P2, FACES_VRAM_LEASE_TAG, gpu_uuid=uid
            )
        except Exception:
            logger.debug("Could not release faces default Redis VRAM lease", exc_info=True)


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
    _validate_faces_startup(config)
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

    main_redis = redis.Redis.from_url(
        config.redis.url,
        socket_connect_timeout=5,
        socket_timeout=5,
    )

    embedder = None
    vram_ledger = None
    gpu = None
    while not stop_requested:
        vram_ledger = None
        try:
            gpu = require_gpu(0)
            try:
                vram_ledger = configure_gpu_vram_ledger(
                    gpu,
                    role="faces",
                    apply_hardware_caps=False,
                    redis_client=main_redis,
                )
            except Exception:
                if config.environment == "production":
                    logger.error(
                        "Redis VRAM coordination failed in production; refusing uncoordinated fallback",
                        exc_info=True,
                    )
                    raise
                logger.warning(
                    "Redis VRAM coordination unavailable during faces startup; falling back to local ledger",
                    exc_info=True,
                )
                vram_ledger = configure_gpu_vram_ledger(
                    gpu,
                    role="faces",
                    apply_hardware_caps=False,
                    redis_client=None,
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
            _release_faces_redis_vram_leases(vram_ledger, main_redis)
            logger.warning("Faces service standby (%s); re-checking in 30 s", exc)
            _idle_sleep(30.0)

    if stop_requested or embedder is None or gpu is None:
        _release_faces_redis_vram_leases(vram_ledger, main_redis)
        try:
            main_redis.close()
        except Exception:
            logger.debug("Could not close faces Redis client on early exit", exc_info=True)
        return

    loop = asyncio.new_event_loop()
    engine = get_engine(config.database.url)

    def run_db(fn):
        async def go():
            from sqlalchemy.ext.asyncio import async_sessionmaker  # noqa: PLC0415

            async with async_sessionmaker(engine, expire_on_commit=False)() as session:
                return await fn(session)
        return loop.run_until_complete(go())

    transient = get_transient_redis(config, socket_timeout=5)
    from sentinel.gpu_runtime.coordinator import GPUWorkerCoordinator  # noqa: PLC0415

    gpu_coordinator = GPUWorkerCoordinator(
        main_redis,
        gpu_uuid=f"gpu-{gpu.device_index}",
        device_index=gpu.device_index,
    )
    service = FacesService(
        embedder=embedder,
        transient=transient,
        main=main_redis,
        load_context=lambda cam: run_db(lambda s: load_camera_context(s, cam, faces_enabled=config.faces.enabled)),
        load_gallery=lambda tid: run_db(lambda s: load_gallery(s, tid)),
        load_version=lambda tid: run_db(lambda s: gallery_version(s, tid)),
        trace_factory=lambda cam: InferenceTrace(main_redis, cam),
        device_id=os.getenv("SENTINEL_DEVICE_ID", ""),
        gpu_coordinator=gpu_coordinator,
        vram_ledger=vram_ledger,
    )
    try:
        gpu_coordinator.register_worker(service.worker_id, role="faces", pid=os.getpid())
    except Exception:
        logger.debug("Faces GPU worker registration skipped (Redis unavailable)", exc_info=True)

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
        _release_faces_redis_vram_leases(
            vram_ledger, main_redis, gpu_uuid=gpu_coordinator.gpu_uuid
        )
        try:
            gpu_coordinator.unregister_worker(service.worker_id)
        except Exception:
            logger.debug("Faces GPU worker unregister skipped", exc_info=True)
        for sock in (main_redis, transient):
            try:
                sock.close()
            except Exception:
                pass
        loop.run_until_complete(engine.dispose())
        loop.close()
