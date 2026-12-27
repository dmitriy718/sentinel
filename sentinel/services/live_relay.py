"""AI Vision live relay: one transient subscription per camera, fanned out.

Each API process keeps one ``redis-transient`` pub/sub subscription per
viewed camera and fans frames and packets out to its sockets in-process.

Per socket:

* a video queue of at most 2 frames (drop-oldest: under backpressure video
  frames are dropped, never metadata);
* a metadata queue capped at 64 packets (drop-oldest);
* one sender task; every send has a 2 s timeout and a timeout closes the
  socket.

Metadata is rebuilt from a whitelist per packet type. Identity names are
added only for owner/admin sockets in Analyst mode via
:func:`sentinel.services.live_identity.resolve_identity_names`; everyone else
gets "Known"/"New". Upstream fields that are not whitelisted (including any
``name``) are always dropped, so names can never leak through Redis.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import redis as redis_lib
import redis.asyncio  # noqa: F401  (redis_lib.asyncio)

from sentinel.metrics.exporter import global_metrics_registry
from sentinel.patterns.catalog import PATTERNS, SIGNAL_LEVELS, STAGES
from sentinel.patterns.manifest import PRECURSOR_CLASSES
from sentinel.services import session_revocation
from sentinel.services.live_identity import (
    FACE_BANDS,
    FACE_STATUSES,
    generic_identity_label,
    names_allowed,
    identity_sightings_today,
    resolve_identity_names,
)
from sentinel.utils.transient_redis import (
    get_transient_redis_async,
    live_demand_key,
    live_meta_channel,
    live_video_channel,
)

logger = logging.getLogger("sentinel.live")

# WebSocket close codes (application range).
CLOSE_SESSION_ENDED = 4000  # max duration or token expiry: reconnect with a new ticket
CLOSE_UNAUTHORIZED = 4401  # ticket invalid, user revoked/changed
CLOSE_FORBIDDEN = 4403  # origin, tenant or purpose rejected
CLOSE_NOT_FOUND = 4404  # camera missing or deleted
CLOSE_SEND_TIMEOUT = 4408
CLOSE_LIMIT = 4429  # viewer/socket caps
CLOSE_UNAVAILABLE = 4503  # runtime broker down

VIDEO_QUEUE_FRAMES = 2
META_QUEUE_PACKETS = 64
SEND_TIMEOUT_S = 2.0
DEMAND_REFRESH_S = 2.0
DEMAND_TTL_S = 5
HEARTBEAT_S = 20.0
MAX_UPSTREAM_META_BYTES = 16 * 1024
MAX_UPSTREAM_FRAME_BYTES = 4 * 1024 * 1024
MODES = ("guard", "analyst", "cinematic")

# Adaptive quality ladder: (JPEG quality level, fps cap). Quality drops first
# (72 -> 55 -> 40), then fps (15 -> 10 -> 5).
VIDEO_BURST = 3.0
# (encode level, fps cap). Steps 0-2 pass every captured frame (cap 0 = none): at
# full rate congestion is handled by the bounded drop-oldest video queue, and a
# cap would cut the catch-up bursts a camera delivers after a network stall.
# Only the last two steps reduce the frame rate.
QUALITY_STEPS: tuple[tuple[int, float], ...] = ((0, 0.0), (1, 0.0), (2, 0.0), (2, 10.0), (2, 5.0))
UPGRADE_AFTER_GOOD_WINDOWS = 3


def allowed_modes(role: str) -> tuple[str, ...]:
    return MODES if role in {"owner", "admin"} else ("guard", "cinematic")


def coerce_mode(role: str, mode: str | None) -> str:
    return mode if mode in allowed_modes(role) else "guard"


def origin_allowed(
    origin: str | None,
    host: str | None,
    allowed: list[str],
    *,
    require_https: bool = False,
) -> bool:
    """Same-origin or explicitly allowlisted browser origin."""
    if not origin:
        return False
    parts = urlsplit(origin)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return False
    normalized = f"{parts.scheme}://{parts.netloc}".lower()
    if normalized in {entry.rstrip("/").lower() for entry in allowed}:
        return True
    if require_https and parts.scheme != "https":
        host_only = (host or "").split(":")[0].strip().lower()
        if host_only not in {"localhost", "127.0.0.1", "::1"}:
            return False
    return bool(host) and parts.netloc.lower() == str(host).lower()


def next_quality_step(
    step: int,
    *,
    offered: int,
    dropped: int,
    client_rx_fps: float | None,
    sent_fps: float,
    good_windows: int,
) -> tuple[int, int]:
    """Return ``(step, good_windows)`` after one 2 s report window.

    Degrade when the socket dropped frames under backpressure or the browser
    received clearly fewer frames than were sent; upgrade after several
    consecutive clean windows.
    """
    congested = (offered > 0 and dropped / offered > 0.1) or (
        client_rx_fps is not None and sent_fps >= 2 and client_rx_fps < 0.75 * sent_fps
    )
    if congested:
        return min(step + 1, len(QUALITY_STEPS) - 1), 0
    good_windows += 1
    if step > 0 and good_windows >= UPGRADE_AFTER_GOOD_WINDOWS:
        return step - 1, 0
    return step, good_windows


def _num(value: Any, *, digits: int = 3) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return round(float(value), digits)


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _num_list(value: Any, length: int) -> list[float] | None:
    if not isinstance(value, list) or len(value) != length:
        return None
    out = [_num(v, digits=4) for v in value]
    return None if any(v is None for v in out) else out  # type: ignore[return-value]


def _sanitize_objs(objs: Any) -> list[dict]:
    clean = []
    if not isinstance(objs, list):
        return clean
    for obj in objs[:64]:
        if not isinstance(obj, dict) or _int(obj.get("id")) is None:
            continue
        box = _num_list(obj.get("b"), 4)
        if box is None:
            continue
        clean.append(
            {
                "id": obj["id"],
                "c": str(obj.get("c", "object"))[:24],
                "p": _num(obj.get("p"), digits=2) or 0.0,
                "b": box,
                "age": _num(obj.get("age"), digits=1) or 0.0,
                "v": _num_list(obj.get("v"), 2) or [0.0, 0.0],
            }
        )
    return clean


def _int_box(value: Any) -> list[int] | None:
    nums = _num_list(value, 4)
    if nums is None:
        return None
    return [int(round(v)) for v in nums]


def _sanitize_pt(raw_pt: Any, *, role: str, mode: str = "guard") -> dict[str, Any] | None:
    """Rebuild the optional ``pt`` pattern layer (plan §6 F7, F11).

    Never carries track IDs or identities. For ``viewer`` sockets on shadow
    cameras (``sh: True``), ``stage``, ``risk`` and ``groups`` are stripped so
    shadow scoring never leaks to viewers. Compact ST-GCN precursor hints
    (``sg``) are exposed only to ``owner``/``admin`` sockets in ``analyst`` mode.
    """
    if not isinstance(raw_pt, dict):
        return None
    sk_clean: list[dict[str, Any]] = []
    raw_sk = raw_pt.get("sk")
    if isinstance(raw_sk, list):
        for item in raw_sk[:4]:
            if not isinstance(item, dict):
                continue
            box = _int_box(item.get("b"))
            kps = item.get("k")
            if box is None or not isinstance(kps, list) or len(kps) != 17:
                continue
            kp_clean: list[list[int]] = []
            valid_kp = True
            for pt in kps:
                if not isinstance(pt, list) or len(pt) != 3:
                    valid_kp = False
                    break
                x, y, c = _num(pt[0], digits=0), _num(pt[1], digits=0), _num(pt[2], digits=0)
                if x is None or y is None or c is None:
                    valid_kp = False
                    break
                kp_clean.append([int(round(x)), int(round(y)), max(0, min(9, int(round(c))))])
            if valid_kp:
                sk_clean.append({"b": box, "k": kp_clean})
    raw_inactive = raw_pt.get("inactive")
    inactive = (
        sorted({k for k in raw_inactive if isinstance(k, str) and k in PATTERNS})[:16]
        if isinstance(raw_inactive, list)
        else []
    )
    is_shadow = bool(raw_pt.get("sh", False))
    privileged = role in {"owner", "admin"}
    had_shadow_fields = False
    if is_shadow and not privileged:
        had_shadow_fields = bool(
            sk_clean
            or raw_pt.get("stage") in STAGES
            or isinstance(raw_pt.get("rk"), dict)
            or isinstance(raw_pt.get("sg"), dict)
        )
        sk_clean = []
    out: dict[str, Any] = {"sk": sk_clean, "inactive": inactive}
    if not (is_shadow and not privileged):
        stage = raw_pt.get("stage")
        risk = _num(raw_pt.get("risk"), digits=2)
        if stage in STAGES and risk is not None:
            groups_clean: list[dict[str, Any]] = []
            raw_groups = raw_pt.get("groups")
            for grp in (raw_groups if isinstance(raw_groups, list) else [])[:8]:
                if not isinstance(grp, dict):
                    continue
                gbox = _int_box(grp.get("b"))
                pat = grp.get("pattern")
                lvl = grp.get("level")
                if gbox is not None and pat in PATTERNS and lvl in SIGNAL_LEVELS:
                    groups_clean.append({"b": gbox, "pattern": pat, "level": lvl})
            out["risk"] = max(0.0, min(1.0, risk))
            out["stage"] = stage
            out["groups"] = groups_clean
        raw_rk = raw_pt.get("rk")
        if isinstance(raw_rk, dict):
            er = _num(raw_rk.get("er"), digits=2)
            cp = _num(raw_rk.get("cp"), digits=3)
            es = _num(raw_rk.get("es"), digits=2)
            if er is not None and cp is not None and es is not None:
                out["rk"] = {
                    "er": max(0.0, min(1.0, er)),
                    "cp": max(0.0, min(1.0, cp)),
                    "es": max(0.0, min(9.99, es)),
                }
        raw_sg = raw_pt.get("sg")
        if privileged and mode == "analyst" and isinstance(raw_sg, dict):
            top_p = raw_sg.get("top_precursor")
            ttc = _num(raw_sg.get("ttc_s"), digits=2)
            conf = _num(raw_sg.get("conf"), digits=3)
            if isinstance(top_p, str) and top_p in PRECURSOR_CLASSES and ttc is not None and conf is not None:
                out["sg"] = {
                    "top_precursor": top_p,
                    "ttc_s": max(0.0, min(10.0, ttc)),
                    "conf": max(0.0, min(1.0, conf)),
                }
        if is_shadow and privileged:
            out["sh"] = True
    if (
        not out["sk"]
        and "risk" not in out
        and "rk" not in out
        and "sg" not in out
        and not out["inactive"]
        and not had_shadow_fields
    ):
        return None
    return out


def sanitize_packet(
    packet: dict,
    *,
    role: str,
    mode: str,
    names: dict[int, str] | None = None,
    seen: dict[int, int] | None = None,
) -> dict | None:
    """Rebuild ``packet`` from the whitelist for one audience; None drops it."""
    kind = packet.get("t")
    if kind == "p":
        zones = []
        raw_zones = packet.get("zones")
        for zone in raw_zones if isinstance(raw_zones, list) else []:
            if isinstance(zone, dict) and _int(zone.get("id")) is not None:
                raw_hits = zone.get("hit")
                hits = [
                    i
                    for i in (raw_hits if isinstance(raw_hits, list) else [])
                    if _int(i) is not None
                ]
                zones.append({"id": zone["id"], "hit": hits[:64]})
        raw_focus = packet.get("focus")
        focus = (
            [i for i in raw_focus if _int(i) is not None][:64]
            if isinstance(raw_focus, list)
            else []
        )
        out_p: dict[str, Any] = {
            "t": "p",
            "seq": _int(packet.get("seq")),
            "ts": _num(packet.get("ts")),
            "w": _int(packet.get("w")),
            "h": _int(packet.get("h")),
            "ms": _num(packet.get("ms"), digits=1),
            "fps": _num(packet.get("fps"), digits=1),
            "objs": _sanitize_objs(packet.get("objs")),
            "zones": zones[:64],
            "focus": focus,
        }
        pt_clean = _sanitize_pt(packet.get("pt"), role=role, mode=mode)
        if pt_clean is not None:
            out_p["pt"] = pt_clean
        return out_p
    if kind == "f":
        status = packet.get("st")
        if status not in FACE_STATUSES:
            return None
        band = packet.get("band")
        out: dict[str, Any] = {
            "t": "f",
            "seq": _int(packet.get("seq")),
            "ts": _num(packet.get("ts")),
            "id": _int(packet.get("id")),
            "st": status,
            "band": band if band in FACE_BANDS else None,
            "fb": _num_list(packet.get("fb"), 4),
            "q": _num(packet.get("q"), digits=2),
            "n": str(packet.get("n"))[:8] if isinstance(packet.get("n"), str) else None,
            "provisional": bool(packet.get("provisional", False)),
        }
        label = generic_identity_label(status)
        identity_id = _int(packet.get("identity_id"))
        if names_allowed(role, mode) and identity_id is not None:
            out["identity_id"] = identity_id
            out["label"] = (names or {}).get(identity_id) or label
            # Where and how often someone was seen is owner-only (privacy panel).
            if role == "owner" and seen is not None and identity_id in seen:
                out["seen_today"] = seen[identity_id]
        else:
            out["label"] = label
        return out
    if kind == "e":
        event_kind = packet.get("kind")
        if event_kind == "alert":
            severity = packet.get("sev")
            return {
                "t": "e",
                "kind": "alert",
                "seq": _int(packet.get("seq")),
                "ts": _num(packet.get("ts")),
                "id": _int(packet.get("id")),
                "sev": severity if severity in {"critical", "high", "medium", "low", "info"} else "medium",
                "type": str(packet.get("type", "alert"))[:40],
                "text": str(packet.get("text", ""))[:160],
                "event": str(packet.get("event", ""))[:64],
                "flood": bool(packet.get("flood", False)),
            }
        if event_kind == "enroll":
            identity_id = _int(packet.get("identity_id"))
            out = {
                "t": "e",
                "kind": "enroll",
                "seq": _int(packet.get("seq")),
                "ts": _num(packet.get("ts")),
                "id": _int(packet.get("id")),
                "text": "New person enrolled (auto-enrolled · unverified)",
            }
            if names_allowed(role, mode) and identity_id is not None:
                out["identity_id"] = identity_id
                name = (names or {}).get(identity_id)
                if name:
                    out["text"] = f"New person enrolled → {name} (auto-enrolled · unverified)"
            return out
        return None
    if kind == "s":
        out = {"t": "s"}
        if packet.get("faces") in {"ok", "stale"}:
            out["faces"] = packet["faces"]
        for key in ("faces_known", "faces_new"):
            value = _int(packet.get(key))
            if value is not None and mode != "cinematic":
                out[key] = value
        return out if len(out) > 1 else None
    return None


def packet_identity_ids(packet: dict) -> list[int]:
    identity_id = _int(packet.get("identity_id"))
    return [identity_id] if identity_id is not None else []


@dataclass(eq=False)
class LiveViewer:
    """One live socket's queues, policy and counters."""

    websocket: Any
    user_id: int
    tenant_id: int
    camera_id: int
    role: str
    mode: str = "guard"
    deadline: float = 0.0
    expiring: bool = False
    step: int = 0
    good_windows: int = 0
    video: deque = field(default_factory=lambda: deque(maxlen=VIDEO_QUEUE_FRAMES))
    meta: deque = field(default_factory=lambda: deque(maxlen=META_QUEUE_PACKETS))
    wakeup: asyncio.Event = field(default_factory=asyncio.Event)
    recheck: asyncio.Event = field(default_factory=asyncio.Event)
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    close_code: int | None = None
    close_reason: str = ""
    last_video_at: float = float("-inf")
    # Token bucket for degraded fps caps: absorbs network jitter while still
    # enforcing the average rate.
    video_tokens: float = VIDEO_BURST
    connected_at: float = field(default_factory=time.monotonic)
    offered: int = 0
    sent_frames: int = 0
    dropped_video: int = 0
    dropped_meta: int = 0
    bytes_sent: int = 0
    window_offered: int = 0
    window_dropped: int = 0
    window_sent: int = 0
    window_started: float = field(default_factory=time.monotonic)

    @property
    def level(self) -> int:
        return QUALITY_STEPS[self.step][0]

    @property
    def fps_cap(self) -> float:
        return QUALITY_STEPS[self.step][1]

    @property
    def names(self) -> bool:
        return names_allowed(self.role, self.mode)

    def offer_video(self, data: bytes, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        if self.fps_cap <= 0:
            self.last_video_at = now
            self._enqueue_video(data)
            return
        if self.last_video_at != float("-inf"):
            elapsed = max(0.0, now - self.last_video_at)
            self.video_tokens = min(VIDEO_BURST, self.video_tokens + elapsed * self.fps_cap)
        self.last_video_at = now
        if self.video_tokens < 1.0:
            return
        self.video_tokens -= 1.0
        self._enqueue_video(data)

    def _enqueue_video(self, data: bytes) -> None:
        self.offered += 1
        self.window_offered += 1
        if len(self.video) == self.video.maxlen:
            self.dropped_video += 1
            self.window_dropped += 1
            global_metrics_registry.increment_counter(
                "sentinel_live_drops_total", labels={"kind": "video", "reason": "backpressure"}
            )
        self.video.append(data)
        self.wakeup.set()

    def offer_meta(self, text: str) -> None:
        if len(self.meta) == self.meta.maxlen:
            self.dropped_meta += 1
            global_metrics_registry.increment_counter(
                "sentinel_live_drops_total", labels={"kind": "meta", "reason": "queue"}
            )
        self.meta.append(text)
        self.wakeup.set()

    def send_json(self, payload: dict) -> None:
        self.offer_meta(json.dumps(payload, separators=(",", ":")))

    def request_close(self, code: int, reason: str) -> None:
        if self.close_code is None:
            self.close_code = code
            self.close_reason = reason[:120]
        self.closed.set()
        self.wakeup.set()

    async def run_sender(self) -> None:
        """Send queued metadata first, then the newest video frame."""
        while not self.closed.is_set():
            await self.wakeup.wait()
            self.wakeup.clear()
            try:
                while self.meta and not self.closed.is_set():
                    text = self.meta.popleft()
                    await asyncio.wait_for(self.websocket.send_text(text), SEND_TIMEOUT_S)
                    self.bytes_sent += len(text)
                    global_metrics_registry.increment_counter(
                        "sentinel_live_relay_bytes_total", float(len(text)), labels={"kind": "meta"}
                    )
                if self.video and not self.closed.is_set():
                    frame = self.video.popleft()
                    await asyncio.wait_for(self.websocket.send_bytes(frame), SEND_TIMEOUT_S)
                    self.sent_frames += 1
                    self.window_sent += 1
                    self.bytes_sent += len(frame)
                    global_metrics_registry.increment_counter(
                        "sentinel_live_relay_bytes_total", float(len(frame)), labels={"kind": "video"}
                    )
            except asyncio.TimeoutError:
                self.request_close(CLOSE_SEND_TIMEOUT, "Send timed out")
                return
            except Exception:
                self.request_close(1006, "Connection lost")
                return
            if self.meta or self.video:
                self.wakeup.set()

    def report_receive_rate(self, client_rx_fps: float | None, now: float | None = None) -> bool:
        """Apply one adaptive-quality window; returns True when the step changed."""
        now = time.monotonic() if now is None else now
        elapsed = max(now - self.window_started, 0.5)
        sent_fps = self.window_sent / elapsed
        previous = self.step
        self.step, self.good_windows = next_quality_step(
            self.step,
            offered=self.window_offered,
            dropped=self.window_dropped,
            client_rx_fps=client_rx_fps,
            sent_fps=sent_fps,
            good_windows=self.good_windows,
        )
        self.window_offered = self.window_dropped = self.window_sent = 0
        self.window_started = now
        return self.step != previous


class LimitExceeded(Exception):
    pass


@dataclass(frozen=True)
class LiveLimits:
    per_camera: int
    per_process: int
    per_user: int


class CameraChannel:
    """One transient subscription for one camera, fanned out to viewers."""

    def __init__(self, hub: LiveHub, camera_id: int, tenant_id: int) -> None:
        self.hub = hub
        self.camera_id = camera_id
        self.tenant_id = tenant_id
        self.viewers: set[LiveViewer] = set()
        self._levels_changed = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self.relay_up = False

    def needed_levels(self) -> set[int]:
        return {viewer.level for viewer in self.viewers}

    def levels_changed(self) -> None:
        self._levels_changed.set()

    def start(self) -> None:
        if not self._tasks:
            self._tasks = [
                asyncio.create_task(self._listen(), name=f"live-listen-{self.camera_id}"),
                asyncio.create_task(self._refresh_demand(), name=f"live-demand-{self.camera_id}"),
            ]

    async def stop(self) -> None:
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    async def _publish_faces_state(self) -> None:
        """Tell viewers whether identity matching is alive for this camera (drives AI PAUSED)."""
        state = await faces_state_for(self.camera_id)
        if state is None:
            return
        now = asyncio.get_running_loop().time()
        if state != getattr(self, "_faces_state", None) or now - getattr(self, "_faces_sent_at", 0.0) >= 10:
            self._faces_state, self._faces_sent_at = state, now
            for viewer in list(self.viewers):
                viewer.send_json({"t": "s", "faces": state})

    def _broadcast_status(self, relay: str) -> None:
        for viewer in list(self.viewers):
            viewer.send_json({"t": "s", "relay": relay})

    async def _refresh_demand(self) -> None:
        client = None
        while self.viewers:
            try:
                if client is None:
                    client = self.hub.client_factory()
                pipe = client.pipeline(transaction=False)
                for level in self.needed_levels():
                    pipe.set(live_demand_key(self.camera_id, level), b"1", ex=DEMAND_TTL_S)
                await pipe.execute()
                await self._publish_faces_state()
            except (redis_lib.RedisError, OSError):
                if client is not None:
                    await _close_quietly(client)
                client = None
            try:
                await asyncio.wait_for(self._levels_changed.wait(), DEMAND_REFRESH_S)
                self._levels_changed.clear()
            except asyncio.TimeoutError:
                pass
        if client is not None:
            await _close_quietly(client)

    async def _listen(self) -> None:
        backoff = 0.5
        meta_channel = live_meta_channel(self.camera_id).encode()
        while self.viewers:
            client = self.hub.client_factory(socket_timeout=None)
            pubsub = client.pubsub(ignore_subscribe_messages=True)
            subscribed: set[bytes] = set()
            try:
                while self.viewers:
                    wanted = {meta_channel} | {
                        live_video_channel(self.camera_id, level).encode()
                        for level in self.needed_levels()
                    }
                    if wanted != subscribed:
                        added, removed = wanted - subscribed, subscribed - wanted
                        if added:
                            await pubsub.subscribe(*added)
                        if removed:
                            await pubsub.unsubscribe(*removed)
                        subscribed = wanted
                        if not self.relay_up:
                            self.relay_up = True
                            self._broadcast_status("up")
                        backoff = 0.5
                    message = await pubsub.get_message(timeout=0.5)
                    if message is None or message.get("type") != "message":
                        continue
                    await self.dispatch(message["channel"], message["data"])
            except asyncio.CancelledError:
                raise
            except (redis_lib.RedisError, OSError) as exc:
                logger.debug("Live relay for camera %s lost redis-transient: %s", self.camera_id, exc)
                if self.relay_up:
                    self.relay_up = False
                    self._broadcast_status("down")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 5.0)
            finally:
                try:
                    await pubsub.aclose()
                except Exception:
                    pass
                await _close_quietly(client)

    async def dispatch(self, channel: bytes | str, data: bytes | str) -> None:
        if isinstance(channel, str):
            channel = channel.encode()
        if isinstance(data, str):
            data = data.encode()
        meta_channel = live_meta_channel(self.camera_id).encode()
        if channel == meta_channel:
            await self._dispatch_meta(data)
            return
        for level in (0, 1, 2):
            if channel == live_video_channel(self.camera_id, level).encode():
                if len(data) > MAX_UPSTREAM_FRAME_BYTES:
                    return
                for viewer in list(self.viewers):
                    if viewer.level == level:
                        viewer.offer_video(data)
                return

    async def _dispatch_meta(self, data: bytes) -> None:
        if len(data) > MAX_UPSTREAM_META_BYTES:
            return
        try:
            packet = json.loads(data)
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(packet, dict):
            return
        names: dict[int, str] = {}
        ids = packet_identity_ids(packet)
        if ids and any(viewer.names for viewer in self.viewers):
            try:
                names = await resolve_identity_names(self.tenant_id, ids)
            except Exception:
                logger.warning("Identity name resolution failed; showing generic labels")
                names = {}
        seen: dict[int, int] = {}
        if ids and packet.get("t") == "f" and any(v.names and v.role == "owner" for v in self.viewers):
            try:
                seen = await identity_sightings_today(self.tenant_id, ids)
            except Exception:
                seen = {}
        cache: dict[tuple[str, str, bool], str | None] = {}
        for viewer in list(self.viewers):
            audience = (viewer.role, viewer.mode, viewer.names)
            if audience not in cache:
                try:
                    clean = sanitize_packet(
                        packet,
                        role=viewer.role,
                        mode=viewer.mode,
                        names=names,
                        seen=seen,
                    )
                    cache[audience] = (
                        None if clean is None else json.dumps(clean, separators=(",", ":"))
                    )
                except Exception:
                    logger.exception(
                        "Failed to sanitize live metadata packet for camera %s",
                        self.camera_id,
                    )
                    cache[audience] = None
            text = cache[audience]
            if text is not None:
                viewer.offer_meta(text)


_SHARED_MAIN_CLIENT = None
_SHARED_MAIN_CLIENT_URL = None
_SHARED_MAIN_INFLIGHT = 0


async def faces_state_for(camera_id: int) -> str | None:
    """"ok"/"stale" when face recognition is open for this camera, else None."""
    import json as _json  # noqa: PLC0415

    from sentinel.config import load_config  # noqa: PLC0415
    from sentinel.faces.live import FACE_STATUS_KEY  # noqa: PLC0415
    from sentinel.faces.service import HEARTBEAT_KEY, read_heartbeat  # noqa: PLC0415

    global _SHARED_MAIN_CLIENT, _SHARED_MAIN_CLIENT_URL, _SHARED_MAIN_INFLIGHT
    url = load_config().redis.url
    loop = asyncio.get_running_loop()
    client = _SHARED_MAIN_CLIENT
    stale_to_close = None
    if client is None or _SHARED_MAIN_CLIENT_URL != url or getattr(client, "_loop", None) is not loop:
        if client is not None and _SHARED_MAIN_INFLIGHT == 0:
            stale_to_close = client
        client = _main_redis_async()
        try:
            client._loop = loop
        except Exception:
            pass
        _SHARED_MAIN_CLIENT = client
        _SHARED_MAIN_CLIENT_URL = url
    if stale_to_close is not None:
        await _close_quietly(stale_to_close)
    _SHARED_MAIN_INFLIGHT += 1
    try:
        raw_status, raw_beat = await client.mget([FACE_STATUS_KEY, HEARTBEAT_KEY])
    except (redis_lib.RedisError, OSError):
        if _SHARED_MAIN_CLIENT is client:
            _SHARED_MAIN_CLIENT = None
        return None
    finally:
        _SHARED_MAIN_INFLIGHT = max(0, _SHARED_MAIN_INFLIGHT - 1)
    try:
        status = _json.loads(raw_status) if raw_status else {}
    except ValueError:
        status = {}
    if camera_id not in (status.get("open_cameras") or []):
        return None
    beat = read_heartbeat(raw_beat)
    return "ok" if beat and beat.get("state") == "ready" else "stale"


def _main_redis_async(*, socket_timeout: float | None = 1.0):
    from sentinel.config import load_config

    return redis_lib.asyncio.Redis.from_url(
        load_config().redis.url,
        socket_connect_timeout=1.0,
        socket_timeout=socket_timeout,
    )


async def _close_quietly(client) -> None:
    if client is None:
        return
    try:
        aclose = getattr(client, "aclose", None)
        if callable(aclose):
            await aclose()
        else:
            close = getattr(client, "close", None)
            if callable(close):
                res = close()
                if asyncio.iscoroutine(res):
                    await res
    except Exception:
        pass


class LiveHub:
    """Process-wide registry of live sockets and camera subscriptions."""

    def __init__(
        self,
        client_factory: Callable[..., Any] | None = None,
        main_client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self.client_factory = client_factory or get_transient_redis_async
        self.main_client_factory = main_client_factory or _main_redis_async
        self.channels: dict[int, CameraChannel] = {}
        self.viewers: set[LiveViewer] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._revocation_task: asyncio.Task | None = None

    def _bind_loop(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            if self._unsubscribe is not None:
                self._unsubscribe()
            self._unsubscribe = session_revocation.subscribe(self._on_revocation_threadsafe)
        if self._revocation_task is None or self._revocation_task.done():
            self._revocation_task = asyncio.create_task(
                self._listen_remote_revocations(), name="live-revocations"
            )

    async def _listen_remote_revocations(self) -> None:
        """Re-check sockets when another API process reports a revocation."""
        backoff = 1.0
        while self.viewers:
            client = self.main_client_factory()
            pubsub = client.pubsub(ignore_subscribe_messages=True)
            try:
                await pubsub.subscribe(session_revocation.REVOCATION_CHANNEL)
                backoff = 1.0
                while self.viewers:
                    message = await pubsub.get_message(timeout=0.5)
                    if message and message.get("type") == "message":
                        self.wake_users(session_revocation.parse_remote(message["data"]))
            except asyncio.CancelledError:
                raise
            except (redis_lib.RedisError, OSError):
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            except Exception:
                logger.exception("Unexpected error in remote revocation listener; retrying")
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)
            finally:
                try:
                    await pubsub.aclose()
                except Exception:
                    pass
                await _close_quietly(client)

    def _on_revocation_threadsafe(self, user_ids: set[int]) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self.wake_users(user_ids)
        else:
            loop.call_soon_threadsafe(self.wake_users, user_ids)

    def wake_users(self, user_ids: set[int]) -> None:
        """Trigger an immediate re-validation of these users' sockets."""
        for viewer in list(self.viewers):
            if viewer.user_id in user_ids:
                viewer.recheck.set()

    def _counted(self, viewers) -> int:
        return sum(1 for viewer in viewers if not viewer.expiring)

    def admit(self, viewer: LiveViewer, limits: LiveLimits) -> None:
        """Register ``viewer`` or raise :class:`LimitExceeded` (no awaits: atomic)."""
        self._bind_loop()
        if self._counted(self.viewers) >= limits.per_process:
            raise LimitExceeded("This server is at its live viewer limit")
        channel = self.channels.get(viewer.camera_id)
        if channel is not None:
            if channel.tenant_id != viewer.tenant_id:
                raise PermissionError("Camera channel tenant mismatch")
            if self._counted(channel.viewers) >= limits.per_camera:
                raise LimitExceeded("This camera is at its live viewer limit")
        if self._counted(v for v in self.viewers if v.user_id == viewer.user_id) >= limits.per_user:
            raise LimitExceeded("You have too many live views open")
        if channel is None:
            channel = CameraChannel(self, viewer.camera_id, viewer.tenant_id)
            self.channels[viewer.camera_id] = channel
        channel.viewers.add(viewer)
        self.viewers.add(viewer)
        channel.start()
        channel.levels_changed()
        self._update_gauges()

    async def release(self, viewer: LiveViewer) -> None:
        self.viewers.discard(viewer)
        channel = self.channels.get(viewer.camera_id)
        if channel is not None:
            channel.viewers.discard(viewer)
            if not channel.viewers:
                del self.channels[viewer.camera_id]
                await channel.stop()
            else:
                channel.levels_changed()
        if not self.viewers:
            if self._unsubscribe is not None:
                self._unsubscribe()
                self._unsubscribe = None
            self._loop = None
            task, self._revocation_task = self._revocation_task, None
            if task is not None:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        self._update_gauges()

    def quality_changed(self, viewer: LiveViewer) -> None:
        channel = self.channels.get(viewer.camera_id)
        if channel is not None:
            channel.levels_changed()

    def _update_gauges(self) -> None:
        global_metrics_registry.set_gauge("sentinel_live_viewers", float(len(self.viewers)))
        global_metrics_registry.set_gauge("sentinel_live_cameras_relayed", float(len(self.channels)))


hub = LiveHub()


def reset_hub(
    client_factory: Callable[..., Any] | None = None,
    main_client_factory: Callable[[], Any] | None = None,
) -> LiveHub:
    """Replace the process hub (tests)."""
    global hub
    hub = LiveHub(client_factory, main_client_factory)
    return hub
