# Unreleased — AI Vision Live View

Status: unreleased (branch `feat/live-ai-vision`). Version number is assigned at
release time.

Live video was about 7.5 fps with gaps up to 0.27 s because frames were only
published from the inference loop. This change gives every camera a capture
reader that streams at the source frame rate, and draws the detector's output
as an overlay synchronized to the exact frame on screen.

## Upgrade steps

| Step | Docker Compose | Native (systemd) |
|---|---|---|
| Transient Redis | `docker compose up -d` starts `redis-transient`; `data-init` creates `/mnt/sentinel-data/redis-secrets` and its password | Install `systemd/sentinel-redis-transient.service` (listens on 127.0.0.1:6380; generates its password on first start) and enable it |
| Configuration | Provided by Compose (`SENTINEL_REDIS__TRANSIENT_URL`, `SENTINEL_REDIS__TRANSIENT_PASSWORD_FILE`) | Set `redis.transient_url` and `redis.transient_password_file` (see `config/sentinel.yaml.example`) |
| Reverse proxy | `nginx/sentinel.conf` now forwards `Host $http_host` on `/ws/` | Custom proxies must pass WebSocket upgrades and the original `Host` (with port) on `/ws/` |
| Old settings | `streaming.webrtc_*`, `streaming.mjpeg_fallback_enabled` and `inference.capture_workers` are ignored and can be deleted | Same |

Nothing depends on `redis-transient` at startup. Without it, detection, alerts
and recording continue; Live View reports "Live view unavailable".

## API changes

| Endpoint | Before | Now |
|---|---|---|
| `POST /api/stream/{id}/whep`, `DELETE /api/stream/{id}/whep/{session}` | Synthesized SDP that never carried media | Removed |
| `POST /api/stream/ticket` | Purposes `stream`, `preview` | Adds `live` (single use, refused while Redis is down) |
| `GET /api/stream/config` | WebRTC flags | Live-view transport and limits |
| `/ws/live/{camera_id}?ticket=…` | — | AI Vision live view (binary frames + JSON packets) |
| `GET/PUT /api/live/preferences` | — | Overlay mode per user (`guard` default; `analyst` owner/admin only) |
| `GET /api/inference/trace/{id}` | — | Optional `mode`; identity names only for owner/admin in Analyst mode |
| `/metrics` | — | `sentinel_live_*` and `sentinel_transient_redis_*` series |

## Security and privacy

- Live tickets are single use; sockets check Origin, tenant, user, role, token
  version and session on connect, every 60 s and immediately on sign-out,
  password, role or deactivation changes. Caps: 4 viewers per camera, 12 per
  API process, 6 per user (close code 4429). Sessions end at access-token
  expiry (seamless rollover) and after 12 h at most. Connect and disconnect
  are audited.
- Frames are kept only in `redis-transient` (no persistence). The main Redis
  volume never contains JPEG data.
- Face packets carry identity ids, not names; names are resolved per socket
  for owner/admin sessions in Analyst mode. Viewers, Guard and Cinematic
  displays see "Known"/"New" only.

## Operator-facing changes

- New overlay vocabulary (documented in the knowledge base article "Live View,
  AI Vision Overlay & Profile Switching"): predicted boxes, heading, detector
  score (uncalibrated), AI PAUSED – video only, Now watching, timeline ribbon.
- Guard is the default mode for every role and is saved per user.

## Verification

- Backend: unit and API/WebSocket tests for tickets, cross-tenant access,
  reuse, purpose mismatch, revocation, Origin, caps, backpressure, name
  filtering for every packet type, demand-key gating and reader latest-frame
  semantics.
- Dashboard: vitest for overlay math, jitter buffer, stale state, modes and
  role gating, reduced motion, trace linking, axe-core checks and copy lint.
- Target evidence still required on the GPU host before release: delivered
  fps ≥ 14 of 15 with p95 inter-frame gap < 120 ms, glass-to-glass latency
  including the jitter buffer, and a scan of the main Redis volume for JPEG
  data.
