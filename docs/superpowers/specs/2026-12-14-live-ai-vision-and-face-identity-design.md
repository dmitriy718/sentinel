# Design: AI Vision Live View + Face Identity (consented sites)

Date: 2026-12-14 · Branches: `feat/live-ai-vision` (stacked on `feat/camera-wizard-gpu`), `feat/face-recognition` (rebased on top).
Product-owner requests (verbatim intent):
1. Live video is unwatchably laggy. Make it smooth enough for a guard to watch all shift.
2. Make the feed compelling: "a glimpse into the mind of the AI", with animations that show what the model is thinking.
3. Brio camera becomes the face test camera. **Identify and store** every face that comes and goes. Everyone entering has signed the release and agreements (consented population).
4. Keep finishing the unfinished parts (faces service, then Early Warning).

## 0. Measured problem (homeserv, 2 bridge cameras at 1280×720, 15 fps)

| Symptom | Cause | Evidence |
|---|---|---|
| ~7.5 fps, gaps up to 0.27 s | Live frames are only published from the *inference* loop (balanced mode processes every 2nd cycle) | Redis key change rate measured at 7.4 / 7.6 fps |
| Latency drifts | `cv2.VideoCapture.read()` is called once per cycle, slower than the source, so the decoder buffer backs up | Reads are paced by inference |
| Boxes "jump" | Boxes are burned into JPEGs at inference rate | — |
| Startup stall | `WebRTCPlayer` tries WHEP first; `WebRTCManager` returns a *synthesized* SDP (stub, no gateway) before the MJPEG fallback | `sentinel/services/webrtc.py` |

## 1. Video plane: smooth and exactly synced

**Per-camera capture reader thread** (inference). It reads continuously at source rate and keeps only the latest frame (no backlog, so no drift). The inference loop takes the newest frame, never a stale one.

- When at least one viewer is subscribed (checked with `PUBSUB NUMSUB` every 2 s), the reader also JPEG-encodes **raw** frames at source fps (≤ 15–20, longest side ≤ 1280, quality 72). It publishes them as `sentinel:live:{cam}:v` = 16-byte header (`seq u64`, `capture_ts f64`) + JPEG. With no viewers there is zero encode cost.
- The inference loop publishes a **perception packet** per inferred frame on `sentinel:live:{cam}:m` (JSON, ≤ 4 KB) that references the frame's `seq`/`capture_ts`:
  ```json
  {"t":"p","seq":1234,"ts":1797240000.123,"w":1280,"h":720,"ms":6.1,"fps":11.8,
   "objs":[{"id":3,"c":"person","p":0.91,"b":[x1,y1,x2,y2],"age":14.2,"v":[dx,dy]}],
   "zones":[{"id":2,"hit":[3]}], "focus":[3]}
  ```
  Face results arrive as separate packets from the faces service (§3):
  `{"t":"f","seq":…,"id":3,"st":"matching|known|new|enrolled|lowq|none","name":"Visitor 2","band":"strong","fb":[x,y,w,h],"q":0.82,"n":"2/3"}`.
  Alert and trace events are relayed as `{"t":"e","kind":"alert","id":3,"text":"…"}`.
- **One WebSocket per viewed camera**: `/ws/live/{cam}?ticket=…` (stream-ticket purpose `live`, tenant-checked camera, single use). The API relays the binary video and JSON meta channels.
  - Backpressure: if the socket's send queue holds > 2 frames, drop frames (never meta).
  - Role filter: identity names only go to owner/admin. Viewers see "known person" plus the band.
- **Client sync**: a frame is drawn when it arrives. Its overlay uses the newest packet with `seq ≤ frame.seq`, then extrapolates positions by velocity × Δt (capped at 300 ms) and eases toward each new packet. Boxes stay glued to people even though inference runs slower than video.
- **The fake WebRTC path is removed from the default.** `WebRTCPlayer` now uses WHEP only when `/api/stream/config` reports a real gateway (`webrtc_gateway_available`). The synthesized-SDP code path is deleted (it can never produce media).
- **Legacy compatibility**: `sentinel:frame:{cam}` (snapshot, preview, zone editor, MJPEG) keeps working, refreshed from the reader at ≤ 5 fps.

Budget on homeserv: decode 2×15 fps 720p plus encode ≈ 1 core, and ≈ 0.8 MB/s per viewed camera at full quality.

- **Adaptive quality for slower links.** The client reports a measured receive rate every 2 s. The relay lowers JPEG quality first (72 → 55 → 40), then fps (15 → 10 → 5), to keep the queue at or below 1 frame.
- **The WHEP/WebRTC stub is removed entirely.** That covers the endpoint, the `WebRTCManager` synthesized SDP, the `webrtc_*` config, and the player's WHEP attempt. It never carried media, so removing it closes ledger C1 with no deferred gateway.

## 2. "AI Vision" overlay: the mind of the model, made visible

Canvas layer over the video, driven by `requestAnimationFrame` at display rate. Every visual element is backed by a real field in a packet; nothing is decorative fiction. The design language is calm, precise, and legible at a glance for a guard, and rich when you look closely.

1. **Lock-on reticles.** A new track gets corner brackets that snap in from 1.4× to 1.0× over 220 ms with a brief glow. The color is stable per track, shared with the terminal. The label chip reads `PERSON #3`, with a confidence meter (segmented bar, no %) and dwell time `0:14`.
2. **Motion trails and intent.** Each track shows a fading centroid trail (last ~3 s) plus a faint heading chevron from its velocity, so you see where the model thinks someone is going.
3. **Attention pulse.** The objects the model is focusing on this frame (`focus`: being face-checked or inside a zone) get a slow breathing outline. When nothing is happening, a subtle radar-sweep scan line crosses the frame once per inference pass, showing the model is looking. Its period is tied to real inference fps.
4. **Face lock (faces service).** A thin ring rotates around the head while matching, with a sample counter `2/3`. On a result, an **identity card** slides out beside the box:
   - known: `Visitor 2 · strong match · seen 5× today`
   - new: a flash, then `New person enrolled → Visitor 6`
   - low quality: a ghost hint, `face too small / turned away`
   - Similarity is shown in bands (Strong / Possible / Weak), never %.
5. **Zones.** Polygons are drawn with a soft fill. While occupied they glow and pulse in the zone's color; a hit shows a tether line from the person to the zone label.
6. **Alert moment.** A red shockwave ring expands from the subject, the screen edges vignette-pulse twice, and a toast-style banner pins the event (`ALERT · Intrusion · Back door`). It links to the clip.
7. **HUD** (top-left glass chip):
   - `AI VISION ● LIVE`, video fps, AI fps, GPU ms (sparkline), tracked count, faces known/new today.
   - Toggles: Boxes · Trails · Faces · Zones · HUD.
   - Modes: **Analyst** (everything), **Guard** (calm: boxes, zones, alerts, cards only), **Cinematic** (full motion with a darker vignette, for wall displays). `prefers-reduced-motion` forces Guard mode with no sweeps.
8. **Linked model trace (right panel).**
   - Each line carries its track color chip. Hovering a line highlights that track on video, and hovering a box highlights its lines.
   - New lines type in quickly (~1 frame per 8 characters, capped).
   - A "Now watching" strip above the log shows live track cards: thumbnail-less, with class, dwell, zone, and identity.
   - Lines are filterable by stage (detect, track, rule, face, alert, pattern).
9. **Timeline ribbon** under the video: the last 5 minutes of activity (people count) with event ticks (alerts, enrollments) to show rhythm at a glance.

Performance budget: overlay ≤ 2 ms per frame with 20 tracks on a mid laptop (canvas 2D, no DOM per box). Accessibility: visuals are not color-only (labels and shapes), the overlay can be toggled off, and the trace stays a screen-reader log.

## 3. Face identity at consented sites (identify and store)

Builds on the panel-approved spec (section A: faces service) and amendment J (GPU-only).

**Policy gate (unchanged, enforced upstream).** Live faces are processed only where `evaluate_camera_gate` is open. New on top of the gate:
- **Auto-enrollment** ("identify and store faces that come and go") is allowed only when all of the following hold:
  1. the camera audience is `consented_population`;
  2. the tenant setting `auto_enroll_consented` is true, toggled by an owner (dual control with 2+ owners), with an attestation: "every person who can appear on these cameras has signed the biometric release";
  3. the gate is open.

  Never on public-facing, employee-only, or residential cameras.
- Auto-enrolled identities: label `visitor`, name `Visitor N` (owner/admin can rename), `consent_basis=consent`, `consent_method=site_release`, `source=auto_consented`, a review due in 30 days, and expiry following the retention setting (default 365 days unless re-seen). Erasure works as specified (immediate for consent-basis entries).

**Pipeline.**
1. **Inference (crop producer).**
   - Selection: a gate-open camera, a person track, a face passing the live quality gate, not already resolved (resolution cached for 30 s, invalidated on a box jump).
   - Rate caps: 1 crop per track per 500 ms, ≤ 6/s per camera.
   - Message: the aligned 112×112 crop plus a 160 px head thumbnail, AES-GCM under `face-crop-v1` with AAD `camera|track|ts|msg_id`, sent to **`redis-transient`** `sentinel:faces:crops` (MAXLEN ~256; non-persistent instance, `requirepass`).
2. **Faces service** (new container from the inference image, GPU, `scripts/run_faces_service.py`).
   - Intake: a consumer group; drop crops > 2 s old; decrypt; derive the tenant from the camera through the DB (read-only); **re-check the gate**.
   - Embedding: SFace on CUDA EP.
   - Matching: against the tenant gallery (decrypted in memory only; reloaded on a `gallery_version` change ≤ 5 s). The identity-level top-1/top-2 margin is ≥ 0.05. Thresholds: recognized 0.42, watchlist 0.50.
   - Temporal agreement: 2 of the last 3 frames on the track.
   - New faces: if there is no match and auto-enroll is allowed, collect 3 quality-passing samples on the track with a pairwise cosine ≥ 0.50. Then emit `enroll_new` with the mean embedding encrypted under `face-job-v1`, and keep a provisional in-memory identity so the same person is not enrolled twice before the worker commits.
   - Events go to main Redis `sentinel:faces:events`, HMAC-signed with `face-event-v1`, with unique ids and a 30 s freshness window. Overlay packets (`t:"f"`) and trace lines are metadata only.
   - Signed heartbeat every 10 s (`face-heartbeat-v1`): models verified, gallery versions applied, loop tick.
3. **Worker (sole persister).**
   - Validation: verify the MAC and freshness, then re-validate the camera's tenant, the gate, auto-enroll eligibility, and that the face is active, non-legacy, non-suspended, and not expired.
   - `recognized` creates a `FaceRecognitionLog` row with dedup on (identity, camera, 10 min) and an encrypted thumbnail (`face-media-v1`) under `faces/<tenant>/log/<camera>/`.
   - `enroll_new` creates a `KnownFace` plus a `KnownFaceSample`. The embedding is re-encrypted with the final AAD `tenant|face|sample|model`, the thumbnail is stored encrypted, and `gallery_version` is bumped in the DB and in Redis (`INCR`).
4. **API and UI.**
   - API: `/api/faces/identities` (list, rename, label, erase), `/api/faces/identities/{id}/thumbnail` (decrypted, owner/admin), `/api/faces/sightings`, and `/api/faces/status` from the signed heartbeat. Plus the onboarding endpoints the gate needs: site, audience, policy acknowledgement, and auto-enroll with attestation.
   - The People page shows a grid of identities with thumbnail, name (inline rename), first and last seen, sighting count, and a source badge, plus a sightings timeline. The legacy InsightFace upload path is removed.

**Test setup (homeserv, product-owner instruction).**
- The Brio camera becomes `consented_population`; the Arducam stays `public_facing`, so it serves as a control that must produce zero crops.
- Site, onboarding, and auto-enroll are set through the new onboarding API, not raw SQL, with the product owner's confirmation of signed releases recorded as the attestation.
- The site state must be confirmed by the product owner.

## 4. Tests and evidence
- **Unit:**
  - capture reader keeps only the latest frame; no encoding without viewers;
  - packet schema and size;
  - WS ticket, tenant, and role filter; backpressure drops frames, not meta;
  - crop rate caps, and zero crops on a closed gate or a public-facing camera;
  - crop and event crypto round-trip, AAD binding, replay and freshness rejection;
  - matcher margin and temporal agreement;
  - auto-enroll is only allowed on consented cameras, with no duplicate enrollment while provisional;
  - worker re-validation rejects a forged or stale event and a gate closed between emit and persist;
  - gallery version reload.
- **Frontend (vitest):** overlay math (interpolation, extrapolation cap), HUD modes, reduced motion, trace↔overlay linking, People page.
- **E2E (homeserv GPU, real cameras):**
  - fps ≥ 14 of 15 delivered to the browser with p95 inter-frame gap < 120 ms;
  - glass-to-glass latency measured;
  - faces enrolled and recognized again after leaving and re-entering;
  - the Arducam produces zero crops;
  - a grep of the main `redis-data` volume finds no JPEG magic.

## 5. Out of scope and follow-ups
None. Per the product owner, everything started is finished in this work. Early Warning (PR #4) adds its `pattern` overlay layer to §2 (skeleton glyphs, risk meter) as part of that PR.

## 6. Panel round 1: accepted changes (binding)

### SRE (CHANGES → all accepted)
1. **All frame traffic moves to `redis-transient`.** This covers `sentinel:live:*` and the legacy `sentinel:frame:{cam}`. The service is added to compose in this PR: `--appendonly no --save ""`, `mem_limit` 96m, `requirepass` from a secret file. Main Redis never holds JPEGs.
2. **Pub/sub buffer limit on `redis-transient`:** `--client-output-buffer-limit "pubsub 8mb 2mb 10"`. The API relay resubscribes with backoff after a disconnect.
3. **Demand key replaces NUMSUB.** The API sets `sentinel:live:{cam}:demand 1 EX 5` and refreshes it every 2 s while at least one viewer is connected. The reader encodes only while the key exists.
4. **One subscription per camera per API process**, fanned out in-process.
   - Per socket: a video `asyncio.Queue(maxsize=2)` (drop-oldest) and a meta queue capped at 64 (drop-oldest).
   - A dedicated sender task per socket, with `wait_for(send, 2 s)`. The socket closes on timeout.
5. **Viewer caps:** ≤ 4 per camera and ≤ 12 per API process (configurable), with WebSocket close code 4429 when exceeded. Ping every 20 s. The session closes at the access-token expiry (`exp`).
6. **Reader robustness.**
   - One thread per camera, capped by the licensed camera count.
   - The reader owns reconnect/backoff and the open/read timeouts. The Jetson nvv4l2 decode path is kept.
   - The latest-frame slot is a lock-protected (frame, seq, ts) tuple.
   - A global live-encode budget (default 60 frames/s total) degrades fps evenly across cameras.
7. **Faces consumer group.**
   - `NOGROUP` triggers `XGROUP CREATE $ MKSTREAM`.
   - Crops get no XAUTOCLAIM: XACK+XDEL right after decrypt.
   - Heartbeat and `gallery_version` stay on main Redis.
   - A cold start with the version key missing loads the gallery from the DB.
8. **Metrics** (Prometheus `/metrics`):
   - reader fps, drops (reader / queue / backpressure), encode ms, viewers, relay bytes/s;
   - transient memory and pub/sub clients;
   - crops consumed, stale, and NOGROUP recreations.

   The provisional-identity map is capped at ≤ 256 entries with a 120 s TTL.

### Privacy counsel (CHANGES → all accepted)
1. **Auto-enrolled = `provisional`.** A provisional identity is hidden from history and not renamable as a real person until an owner/admin links it to a **signed-release roster entry** (`release_doc_sha256`, signer name, release date, term). This adds a release roster (`face_releases`) with an upload or hash entry.
2. **Provisional identities expire in ≤ 7 days** (no renewal by re-sighting).
3. **Linked identities expire at the earliest of:** release end, withdrawal/offboarding, or 3 years after last sighting. Re-sightings never extend past the release term.
4. **The attestation text also confirms:**
   - the release discloses automatic enrollment, purpose, and retention;
   - the camera's field of view has no public area, window, or door view (or that area is privacy-masked);
   - minors have verified parental releases.

   Auto-enroll is allowed only at US consented-tier sites; it is blocked for EU/EEA and UK sites.
5. **Approving `auto_enroll_consented`.** With 2+ owners, a second owner approves. A single-owner tenant needs an admin approver or a 24 h cooling-off. Turning it off takes effect immediately.
6. **Identity names only reach owner/admin sessions** in Analyst mode. Viewer sessions, and Guard/Cinematic wall displays, get "Known"/"New" only, in packets, trace lines, and "Now watching" alike.
7. **Sightings retention and access.**
   - Sightings are kept ≤ 30 days.
   - "Seen N× today" and the sightings timeline are owner-only by default.
   - Reads of identities, thumbnails, and sightings are audited.
   - A responsible-use banner says no productivity or attendance scoring.
8. **After an erasure or withdrawal,** a re-sighted person becomes a new provisional identity only (never auto-linked). The People page flags "recently erased person may reappear as provisional", and the SOP tells the owner to revoke roster and site access.

### SecOps/ethics (CHANGES → all accepted)
1. **AI-stale state.** After > 1 s with no meta packet, or a stale faces heartbeat, extrapolation stops, the overlay greys out, and an "AI PAUSED – video only" banner shows in every mode.
2. **Predicted boxes look different** (dashed corners). A box is dropped 300 ms after its last confirming packet.
3. **No "intent".** The chevron is labelled "heading" and is hidden in Guard mode.
4. **No radar sweep.** It is replaced by a heartbeat dot that blinks at the real AI fps.
5. **Identity cards show provenance.**
   - Cards say "auto-enrolled · unverified" (provisional) and show the sample state "2/3 agree".
   - A new enrollment gets a neutral chip, with no flash.
   - Watchlist cards (future) read "Possible match – verify" and get no celebratory styling.
6. **Shockwave and vignette are for critical alerts only,** once per alert, and never for deduplicated, snoozed, or flood-collapsed alerts. Guard mode uses a banner plus a static red outline, with no vignette.
7. **Modes.**
   - Guard mode is the default for every role, persisted per user.
   - Cinematic never shows names or counts, only "known person".
   - Analyst mode is owner/admin only.
8. **Trace and copy.**
   - Alert and face lines appear instantly (no type-in).
   - The confidence bar tooltip reads "detector score (uncalibrated)".
   - The overlay terms go into the KB and operator copy, and the copy-lint test bans "thinking", "intent", "mind", and "%" (for scores) in operator-facing labels.

### AppSec/QA (CHANGES → all accepted)
1. **Live tickets are single-use** (GETDEL). With Redis down, live tickets are refused (no memory fallback for `live`). The existing in-memory fallback gets a TTL. Includes a reuse test.
2. **WebSocket session checks.**
   - On accept: load the user from the ticket; check `is_active`, role, the camera's tenant, and `deleted_at`; enforce an Origin allowlist.
   - Every 60 s, and on logout or password change (`token_version`), re-check and close on revocation or downgrade.
   - Sessions are capped at 12 h. Each user is capped at 6 sockets. Connect and disconnect are audited.
3. **Names are resolved per socket in the API.** The faces service emits only `identity_id`, so names never transit Redis. A test checks every packet type for viewers.
4. **Event payloads are protected.** Any thumbnail or embedding in `sentinel:faces:events` is AES-GCM with AAD `camera|msg_id|ts|type`. The worker XACKs and XDELs after persisting. The redis-data grep also checks for leftover payloads.
5. **Replay protection.**
   - The signed canonical payload includes `type`, `msg_id`, `ts`, and `camera_id`, with a 30 s freshness window.
   - Consumed ids are tracked with `SET NX EX 120` in both the faces service and the worker.
   - Includes a replay test.
6. **Auto-enroll eligibility is re-checked at persist time.**
   - The camera audience, the toggle, and the attestation version must still be current.
   - Caps: the tenant gallery cap, plus a per-camera daily auto-enroll cap (default 50) that pauses enrollment and notifies the owner.
   - Novelty: enroll only when top-1 < 0.30.
   - A track with an ID switch or box jump during collection is discarded.
   - The watchlist is reachable only through dual control.
7. **Retention is a hard max from enrollment** (see the reconciliation below).
   - Erasure offers an optional "do not re-enroll" suppression template, stored only with explicit consent, encrypted, and nameless.
   - Without it, re-enrollment becomes provisional and the owner is notified.
8. **Added tests:**
   - WebSocket: cross-tenant, purpose mismatch, reuse, revoked user, Origin, N-viewer backpressure, per-user socket cap.
   - Auto-enroll: track-switch, ambiguous band, cap, erased-person path, audience changed between emit and persist.
   - Frontend: vitest-axe on the People page, HUD, and card; reduced-motion renders no sweep or shockwave.
   - E2E: a Playwright WebSocket-player smoke test on homeserv.
   - Copy lint: no %.

### CV/ML (CHANGES → all accepted)
1. **Novelty band.** Below 0.30: new identity. From 0.30 to 0.42: "uncertain", meaning no enrollment and no recognition. At or above 0.42 with margin ≥ 0.05: recognized.
2. **Auto-enroll samples** are ≥ 1 s apart and pass a stricter gate: IOD ≥ 40, |yaw| ≤ 15°, enrollment sharpness.
3. **All 3 samples are persisted.** Matching is max-over-samples, and any mean is re-normalized. A confident match (≥ 0.55, a pose more than 10° different, passing the auto-enroll gate) grows the identity up to 5 samples.
4. **Duplicates and chimeras are blocked server-side.**
   - The worker checks the new embedding against the gallery: ≥ 0.42 attaches it as a sample instead of creating a new identity.
   - The idempotency key is (camera, track, first_ts).
   - A box jump or overlap between samples aborts the enrollment.
   - Owners get a "merge identities" action.
5. **Face-to-track attribution.** The chosen face's centre must lie inside the person box's x-range and top 40%, closest to the expected head point. If two faces score within 0.1 of each other, the crop is skipped.
6. **A name shows only with a match ≤ 3 s old,** then dims to "last seen as…". Resolved tracks are re-verified every 5 s, and the cache is invalidated when the person box overlaps another person box (IoU > 0.2).
7. **Overlay sync.**
   - The video is delayed by a jitter buffer of about the p95 inference latency (≤ 200 ms) so the overlay *interpolates* between packets; extrapolation is a fallback only.
   - Velocity is computed in the capture_ts domain from EMA-smoothed centres, capped at 0.5× box width, and decays to 0 over 300 ms.
   - Face boxes are sent relative to the person box.
8. **Expiry, caps, parity.**
   - Unseen visitors expire at 90 days, with a gallery cap and an FPIR note in the docs.
   - A golden test checks CUDA-EP SFace against the cv2 reference oracle (cosine ≥ 0.995), test-only.
   - The 0.42 threshold stays labelled "unmeasured".

### Reconciliation of retention (strictest of privacy, AppSec, CV)
- **Provisional (unlinked)** auto-enrolled identities expire **7 days** after first enrollment. Re-sighting never extends this.
- **Linked to a signed release**, an identity expires at the earliest of:
  - the release end date;
  - withdrawal or offboarding;
  - 90 days without a sighting;
  - a hard max of 3 years from the link date.
- **Sightings** are kept 30 days.

### Round 2 notes (binding implementation requirements)
- **Replay-id keys:** on main Redis for events, on `redis-transient` for crops.
- **`redis-transient` hardening:** healthcheck, `read_only`, `cap_drop: ALL`, pinned digest. No service hard-depends on it at startup: live view and crops degrade, detection continues.
- **Latency evidence:** the E2E glass-to-glass figure includes the jitter buffer.
- **Worker duplicate bands** (supersede CV item 4's ≥ 0.42 attach; CV round 2 blocking item). The new embedding is checked against the current gallery *and* the suppression templates:
  - top-1 < 0.30: create;
  - 0.30 to < 0.55, or margin < 0.05: discard and count it;
  - ≥ 0.55 with margin ≥ 0.05: attach as a sample, subject to the ≤ 5-sample and pose-diversity rules.
  - A suppression-template hit ≥ 0.42 means never enroll.
- **Audit chain:** `auto_enroll` approval, `face_releases` roster writes, and identity merges are audit-chain entries keyed by subject_ref (no names).
- **Timeouts scale with AI fps:** box drop = max(300 ms, 2× the observed packet interval); the stale timeout scales the same way.
- **Suppression templates** are stored only with a written (e-sign accepted) release for that purpose, and kept for the release term or 3 years at most. They appear in the subject export and the public policy.
- **Provisional identities' sightings and recognitions** expire at 7 days and are purged with the identity.
- **Public biometric policy and release template** must state: auto-enrollment, the 7-day provisional window, the 90-day unseen and 3-year caps, and the suppression option. `BIOMETRIC_POLICY_TEXT` is updated, which changes the hash and requires re-acknowledgement.

**Panel round 2 verdicts:** SRE APPROVE · AppSec/QA APPROVE · Privacy APPROVE · CV/ML APPROVE · SecOps/Ethics APPROVE.
