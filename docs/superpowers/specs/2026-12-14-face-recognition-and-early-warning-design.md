# Plan v2: Face Recognition (PR #3) and Early Warning: Physical Events (PR #4)

Status: v2. This version folds in all five panel reviews of v1 (privacy counsel, CV/ML,
edge SRE, AppSec/QA, SecOps/ethics). Every item says which finding drove it (P=privacy,
C=CV/ML, S=SRE, A=AppSec/QA, O=SecOps/ethics, plus the finding number).

## 1. Product intent and the lawful-default design

- **Ships on.** On a new install the engine, models, enrollment, and matching are all
  running, with no provisioning step, and it works offline.
- **One onboarding step (about 60 s) sets the site location** (P1, O12). The owner
  picks country → state → city; timezone and IP are offered as a hint only. There is
  no silent `us_general` default.
- **Per-camera audience** (P2): `public_facing` | `employee_only` |
  `consented_population` | `residential_private`. Jurisdiction comes from the camera's
  **site**; a tenant can have several sites.
- **Gate tiers** come from a versioned rules table in `sentinel/compliance/jurisdictions.py`,
  with a citation and effective date per row (P3, P4, P5):
  - **Live 1:N matching on by default after a one-click acknowledgement**: US states not
    listed below. City overlays apply: NYC signage, Portland ME and SF are
    government-only bans, so no block for private sites.
  - **Consented-population only.** Matching is allowed only on cameras classified
    `consented_population`, and only with written-release evidence for every enrolled
    person.
    - Jurisdictions: IL, TX, WA, CO, UK. MD and other comprehensive-law states are
      restricted to the security purpose.
    - UK also needs a DPIA upload and an appropriate-policy-document flag.
  - **Hard-blocked for public-facing 1:N**: Illinois, Portland OR (public
    accommodation), EU/EEA, NY K-12.
  - **EU/EEA**: 1:N live matching is disabled. A cooperative 1:1 verification mode is
    listed as a future item, not in v1.
- **Upgrades from 2.x**: tenants enter `awaiting_confirmation`. The engine runs and
  enrollment works, but live matching waits for the owner to complete onboarding (S15).
- **Notice kit, required before live matching** (P6): an entrance sign (NYC DCWP wording
  when the site is in NYC) with QR/URL; a generated public biometric policy covering
  retention and destruction schedule, contact, contest channel, and CA/CO wording; and
  an employee-monitoring notice. The acknowledgement records who, when, and the policy
  version hash in the audit chain. The owner is re-prompted when the policy text changes.
- **Operator first-use acknowledgement** (O14): "A possible match is not an
  identification. Verify before acting." It is recorded per user.
- **Friction direction** (P11, A5, O6):
  - **Immediate** for an admin or owner, audited, with an owner notification: turning
    face recognition off per camera, lowering retention, processing a consent
    withdrawal, raising the threshold.
  - **Owner, plus dual control if 2+ owners**: turning on live matching for a camera,
    relaxing jurisdiction or audience, raising retention, enabling unknown logging,
    lowering the threshold, and adding an external crop/name notification opt-in.
    These go through the existing footage change-request system as
    `face.settings.relax` / `face.camera.enable`.
- **Default per-camera scope** (O6): onboarding asks "which cameras face entrances?"
  Those get face recognition. If the owner picks none, all public-facing cameras get it,
  with a banner explaining that.

## 2. PR #3 architecture

### 2.1 Runtime: ONNX Runtime and a separate faces service (S1, S2, C1, C7)
- **Models**: YuNet `2023mar` (MIT) and SFace `2021dec` (Apache-2.0), run through
  **onnxruntime (CPU)**.
  - YuNet output is decoded in numpy (strides 8/16/32, box + 5 landmarks, NMS).
  - Alignment uses `cv2.estimateAffinePartial2D` + `warpAffine` to the SFace 112×112
    template, which works on cv2 4.6 and later.
  - This gives one variant and identical embeddings on every platform. There is no
    OpenCV version matrix, and Jetson capture keeps the apt cv2 with GStreamer.
- **`sentinel-faces` service**: `python -m sentinel.faces.service`, using the inference
  image without torch. It runs as its own container or systemd unit with its own
  `mem_limit: 512m` and `cpus`. Face crashes therefore cannot affect detection.
  - **Inference** sends only **head crops** of tracked persons to a bounded Redis stream
    `sentinel:faces:crops` (`XADD MAXLEN ~ 500`, JPEG q90, ≤ 40 KB each). Crops are
    aspect-aware (close-up boxes use the full box), clamped to the frame, and drop the
    oldest when full. It also sends full-res landmark context, i.e. the crop's original
    coordinates and scale. Inference does no face math.
  - **The faces service**:
    - detects faces (letterboxed to a fixed 160×160 to avoid reshape cost) and maps
      landmarks back to crop full resolution;
    - applies the quality gate, aligns, embeds, and matches;
    - consumes enrollment jobs and publishes signed events;
    - reports a heartbeat and metrics.
  - cv2 and ORT objects are per thread, with a pool of 1 (2 on hosts with ≥ 8 cores).
  - Threads are pinned: `cv2.setNumThreads(1)`, ORT `intra_op_num_threads=1`, and
    `OMP_NUM_THREADS` set in compose and systemd (S12).
- **Failure isolation and degradation** (S2, S13):
  - A startup self-test runs on a bundled synthetic image.
  - A circuit breaker opens after N errors in 60 s.
  - A crash-loop guard sets `safety_disabled` after 3 unclean starts.
  - Shedding priority is detection > watchlist > known > the rest.
  - Load-based shedding kicks in when the cycle time exceeds 1.5× the target.
  - Under thermal levels: `reduce` halves the token budgets; `throttle` limits matching
    to the watchlist at 1/s per camera; `pause` turns face processing off.
  - The inference loop gets try/except per stage. A test injects a face-stage failure
    and asserts that detection alerts keep flowing.
- **Model artifacts** (S5, S6):
  - `sentinel/faces/model_manifest.py` is the single source of truth: filename,
    commit-pinned URL, sha256, size, SPDX id, and source.
  - Dockerfiles use a `FROM scratch AS face-models` stage with
    `ADD --checksum=sha256:… <pinned-url>`. Files land in `/opt/sentinel/models/face`
    owned by root with mode 0444.
  - `ModelManager.verify_artifact(spec)` checks against the **code-pinned** hash, so a
    tampered file plus a tampered sidecar is refused.
  - `scripts/download_models.py --face` covers systemd and Windows installs, using the
    same manifest and a `storage.face_models_dir` config key.
- **Compose** (S3):
  - `runtime: nvidia`, the NVIDIA environment variables, and `devices` move to
    `docker-compose.jetson.yml` / `docker-compose.gpu.yml`.
  - New service `faces`.
  - `docker-compose.e2e.yml` is test-only: mediamtx RTSP plus an ffmpeg loop of a
    test clip. No production `file` camera source type is added.
- **Jetson** (S7): recompile `requirements-jetson.lock` for Python 3.12 / aarch64, and
  add a build smoke step: the Python version, `cv2.__file__`, `GStreamer: YES`, ORT
  loading both models, and a detect+embed on a fixture.
  Jetson runtime numbers are "pending target evidence".

### 2.2 Matching quality (C3, C4, C5, C6, C8)
- **Quality gates** are computed on the aligned 112×112 crop:
  - **Live**: detector score ≥ 0.80, IOD ≥ 24 px in source pixels, Laplacian variance
    ≥ 30 on the aligned crop, |yaw| ≤ 25°, |roll| ≤ 25°, and a pitch proxy.
  - **Enrollment (stricter)**: score ≥ 0.90, IOD ≥ 60, sharpness ≥ 60, a frontal pose,
    and exactly one face.
  - **Duplicate / look-alike warning** if a new enrollment is within 0.5 cosine of
    another identity.
- **Thresholds**:
  - Defaults are derived from a measured impostor distribution
    (`scripts/evaluate_faces.py`). They are separate for **recognized (info)** and
    **watchlist (alert)**.
  - The watchlist default is chosen for a per-comparison FAR of ≤ 1e-5 on the
    evaluation set, with a hard floor of 0.45. The general floor is 0.40.
  - The ambiguity margin (top-1 − top-2 computed **over identities**) has a floor of
    0.05 and is not lowerable.
  - The UI shows the operating point (estimated false alerts per day from gallery size ×
    faces per day), not just a number.
- **Temporal agreement**: a watchlist alert needs ≥ 2 of the last 3 quality-passing
  frames on the same track above the threshold, or a quality-weighted mean track
  embedding above it.
- **Track cache**: keyed by (tenant, camera, track). It only suppresses re-embedding and
  never labels a track on its own. It is invalidated on a box jump or size jump.
  Primary dedup is (identity, camera, 10 min).
  - `CentroidTracker.update` returns the det→track mapping.
  - On-screen filter (`_is_on_screen`) is respected so TVs and posters are ignored.
- **Positioning**: entrance and access-point recognition. Not an access-control
  credential (no liveness detection).
  - A per-camera **face-capture suitability** metric (share of tracks yielding a
    matchable face, median IOD) is shown in camera health with placement guidance.
- **Pluggable `FaceEmbedder`** with a versioned `embedding_model`. On a model change,
  samples are re-embedded from stored enrollment images.

### 2.3 Data model, migration 012, encryption (S4, A9, A10, P13)
- `known_faces` gains `enrollment_status`, `consent_basis`, `consent_method`,
  `consent_recorded_at`, `release_doc_sha256`, `notice_version`, `collector_user_id`,
  `basis_reference_incident_id`, `withdrawn_at`, `expires_at`, `reviewed_by`,
  `review_due_at`, `false_match_count`, `suspended_at`, `source`
  (`uploaded` | `incident_still`), and `legacy_unverified`.
- The legacy `embedding` column is kept, written as `b""`, and never read.
- New `known_face_samples` table: id, known_face_id, tenant_id, image_path, status
  (`pending|ready|failed`), failure_reason, attempts, encrypted_embedding,
  embedding_model, quality, created_at.
- `face_settings` (per tenant) and `sites` (id, tenant_id, country, region, city,
  site_type). `cameras` gains `site_id`, `audience`, and
  `face_recognition_enabled DEFAULT 1`.
- **Migration 012**:
  - Rebuild `known_faces` with nullable columns.
  - Mark legacy InsightFace rows `legacy_unverified` + `needs_reenrollment`, and
    re-embed from the stored thumbnail if it passes the enrollment gate.
  - Overwrite and purge the plaintext 512-d blobs, then run
    `PRAGMA secure_delete=ON` + `VACUUM`.
  - Legacy watchlist rows get `expires_at = now + 30 d`.
  - Tests: a 2.4.0 DB snapshot migrates, the migration is idempotent, and grepping the
    raw DB file finds no plaintext embedding bytes.
- **Encryption**:
  - Embeddings use AES-GCM with keys from `HKDF(device_key, "face-embedding-v1")`
    and a key id (`fe:v1:<kid>`).
  - AAD = `tenant|face|sample|model`, which prevents swapping blobs between rows.
  - Enrollment images and crops are encrypted with `HKDF(device_key, "face-media-v1")`
    and served decrypted by the API.
  - There is a `sentinelctl faces rekey` command.
  - A missing key means not-ready, not a crash.
  - The API never decrypts embeddings. Redis carries ciphertext only.
  - Backups exclude the key, which is documented.

### 2.4 Enrollment pipeline (A2, S9, S10)
- **API flow**:
  - It checks magic bytes and limits uploads to ≤ 10 MB, writing to
    `faces/<tenant>/enroll/` (encrypted, EXIF stripped).
  - It inserts sample rows as `pending` (the DB is the outbox).
  - It sends `XADD sentinel:faces:enroll {sample_id, nonce, hmac}` with `MAXLEN ~ 1000`.
  - It returns 429 when a tenant has more than 50 pending samples.
- **Faces service flow**:
  - It loads the tenant and path from the DB, read-only, and checks
    `is_relative_to(faces/<tenant>/enroll)`.
  - It guards against decode bombs (≤ 40 MP, ≤ 8000 px per side).
  - It runs the gate and embeds, then sends the ciphertext result to the
    `sentinel:faces:enroll-results` stream.
  - **The worker persists results.** SQLite writers stay {api, worker}.
  - It runs a consumer group with XAUTOCLAIM after 5 min, 3 attempts, then `failed`.
    On startup and every reconcile, it rescans `pending` rows.
- **Gallery versions**: `face_gallery_version` per tenant in the DB and mirrored to
  Redis with `INCR`. The faces service polls it every ≤ 5 s and reports applied versions
  in its heartbeat. **Erasure and revocation only complete once that ack arrives** (A3).
- **Caps** (A8): gallery 500 per tenant (configurable up to 10,000), watchlist 100,
  enrollment 20/h per user and 100/day per tenant, export 5/day per owner. Within a
  tenant, near-duplicate embeddings block enrolling the same person under multiple
  names. Every enrollment has an attestation checkbox.

### 2.5 Events, verification, alerts (A1, O1, O2, O3, O5, O7, A11)
- **`FaceMatchEvent`** is HMAC-SHA256 signed with `HKDF(device_key, "face-event-v1")`;
  bad MACs go to dead-letter.
- **The worker re-validates everything server-side**:
  - the face is active, ready, not expired, not suspended, and in the same tenant;
  - the camera belongs to the tenant, has face recognition enabled, and the gate is
    open;
  - similarity is at or above the **current** threshold;
  - name and label come from the DB;
  - the crop path is under `faces/<tenant>/log/<camera>/` and its sha256 matches.
- **Residual risk is documented**: a compromised faces service can still forge events.
  Human verification is the mitigation. Redis ACLs per service are a documented
  follow-up hardening item.
- **Alert types**:
  - `face_watchlist` (critical) is added to SEVERITY_MAP, aliasing `face_banned`.
  - `face_recognized` writes a **log only**, with no Alert row and no notification, by
    default.
  - `face_unknown` is removed from the defaults.
  - AlertEngine dedup gains `subject_key` (known_face_id, or group_id for PR #4) in one
    dedup layer. Test: two different subjects on the same camera produce two alerts.
- **Verify-match workflow**:
  - `face_watchlist` alerts show "Possible match – verify". The operator must choose
    **Confirmed / Not this person / Unsure** before escalating. Who decided and when is
    recorded.
  - "Not this person" marks the log mismatched, suppresses the track, and increments
    `false_match_count`. At 2, the entry **auto-suspends** for owner re-review.
  - The false-match rate is shown on the compliance panel.
  - No automated adverse action: no door, PA, or dispatch integration acts on a match
    without confirmation.
- **Display**: similarity bands (Strong / Possible / Weak relative to the threshold).
  The raw value is labeled "similarity, not probability". **No percentage sign is ever
  used for an uncalibrated score**, enforced by a copy-lint test.
- **External notifications**: no crop or name by default, just "Possible watchlist match
  on <camera> – verify in Sentinel" plus a link. Turning that on is a dual-control
  opt-in. Webhooks follow the same rule.
- **False-positive path**: for `face_*` (and precursor) alerts, skip
  `save_false_positive` and the active-learning copy, and store only the verdict.
- **Alert-fatigue controls**:
  - per-camera snooze with a reason, auto-expiring after at most 4 h, audited;
  - a flood guard that collapses alerts into an "N events" card;
  - quiet-hours routing for info and medium alerts to the digest. Critical alerts always
    go through.

### 2.6 Governance: erasure, evidence, retention, roles, audit (A4, A6, A7, P7, P8, P12, P14, P15, O4, O13)
- **Data classes**:
  - **Biometric records** are erasable: KnownFace, samples, enrollment images,
    embeddings, non-alert logs and crops.
  - **Evidence** is retained under legal hold and pseudonymized on erasure:
    - crops attached to incident-linked or escalated alerts, stored in
      `clips/<tenant>/<camera>/faces/`, which is read-only to the API;
    - the hash is sealed in the chain;
    - `matched_name` and `known_face_id` are nulled;
    - "erasure deferred: legal hold incident #N" is recorded;
    - the crop is auto-erased when the hold is released.
- **The audit chain never contains PII**: subject_ref = `HMAC(HKDF "audit-subject",
  tenant|face_id)`. A test scans chain payloads after enroll and erase.
  Erasure writes a tombstone entry.
- **`face.erase_subject`** is a dual-control action (worker, not inline). It has an SLA
  that auto-escalates and executes after 7 days for a verified subject request (statutory
  clocks are 30–45 days). It removes DB rows, files, Redis entries (scrubbing stream
  entries), and the gallery (via ack).
- **Consent withdrawal triggers erasure.** Offboarding or a visitor's end date triggers a
  purge within 30 days.
- **Subject export**:
  - owner-only, with the requester's identity verification recorded;
  - JSON + images with **third-party faces blurred**, never embeddings;
  - includes purposes, retention, source, and basis;
  - written to the chain by subject_ref;
  - SLA tracker.
- **Retention**:
  - match logs default to 30 days (max 365 in the US, max 30 in EU/UK);
  - unknown logging is hard-disabled in IL, TX, WA, CO, EU, UK, and NYC; elsewhere it is
    capped at 7 days, crops only, never embeddings;
  - watchlist entries default to **90 days**, max 365, bounded by IL (3 y) / TX (1 y) /
    CO caps, with a re-review queue;
  - visitors default to 30 days;
  - employee `face_recognized` logs are off unless the owner enables them with an
    employee notice;
  - maintenance is idempotent and crash-safe (stage, then unlink).
- **Roles**:

  | Action | Who |
  |---|---|
  | Enroll employee / VIP / visitor | owner or admin |
  | Enroll or relabel to watchlist (banned or `alert_on_sight`) | owner, dual control, an incident reference that resolves to an existing Incident, a reason category from a fixed list, ≥ 2 samples, and inter-ocular ≥ 40 px on any CCTV still |
  | View match log, person history, crops | owner or admin, with reads audited |
  | Watchlist alert cards on assigned cameras (verify only) | viewer; no gallery and no history |
  | Export | owner |
  | Erase | owner, dual control |
  | Settings: tighten | owner, immediate |
  | Settings: relax | owner, dual control |
  | Anything biometric | not platform admins |

  Uses `require_footage_owner`, not `require_owner`. "Anticipated" or
  "suspected-type" watchlist entries are banned: the entry must be an identified
  individual tied to an incident. Minors: watchlist enrollment requires an attestation
  checkbox, and K-12 site types are blocked in NY.
- **Contest/appeal intake**: the notice kit names a contact and an SLA. Contests are
  logged as records linked to erasure. There is also a notice-of-enrollment letter
  template.
- **Support bundles, logs, and telemetry never contain face data, names, or embeddings**,
  covered by a regression test.

### 2.7 Front-line UX (O13, O15, O14, P21)
- The sidebar gets a top-level **"Face Recognition"** entry.
- **Onboarding**:
  - site location;
  - camera audience;
  - entrance cameras;
  - notice kit;
  - acknowledgement.
- **Enrollment wizard**:
  1. purpose and label;
  2. basis (the allowed basis per jurisdiction × label, a release upload or e-sign
     hash, or an incident reference);
  3. 1–5 photos with live quality feedback and the exact failure reason;
  4. review, with dual-control submit for the watchlist.
- **Gallery**:
  - samples, expiry, review-due queue, and suspended entries;
  - one-click consent withdrawal (which triggers erasure);
  - export and erase.
- **Match log**: live crop, enrolled crop, full-frame context, the similarity band,
  enrollment date and source, sample quality, the basis, and the verify outcome.
- **Compliance panel**:
  - the gate state per camera with a one-line reason, e.g. "Blocked: Illinois
    public-facing camera — BIPA", and what unlocks it;
  - false-match rate;
  - attestation history;
  - notice kit download;
  - retention settings.
- The dashboard card shows engine health and recent watchlist verifications. It does not
  show employee movements to every role.
- **Knowledge base rewrites**: face recognition, responsible use, compliance and
  jurisdictions, early warning. A KB content test keeps the copy in sync with the
  capability. `knowledgeAiSupport.ts:61` and the CAPABILITY_MATRIX are updated
  (coordinated with the user's in-progress edits).
- **Copy policy lint test** (P19) over the dashboard, KB, and marketing. Banned
  phrases include "predicts crime", "pre-crime", "detects intent/aggression/emotion",
  "identifies criminals", "99% accurate", "unbiased", "BIPA/GDPR compliant", and
  "no data stored".
- **Marketing Privacy.tsx** gets a section on on-premises biometric processing.

### 2.8 Observability (S14)
- The faces service flushes a `sentinel:metrics:faces:<device>` hash (EX 60) that
  `/metrics` merges. Metrics:
  - histograms: detect, embed, quality rejects by reason, matches by kind, ambiguous;
  - drops: budget drops, stage errors, breaker state;
  - gallery and enrollment: gallery samples, enrollment jobs, pending count, oldest age;
  - pipeline: shed events, loop cycle time.
- No names or IDs appear in metric labels.

### 2.9 Validation: the production-readiness gate (A18, A19, C10, P9, P10, P22)
- **Test assets**: a pinned manifest of **synthetic, AI-generated faces of non-existent
  people**. Each identity has several poses and lighting conditions, from the
  image-generator with a reference-consistent edit. They are committed with sha256 and
  licensing notes, and involve no real biometrics.
  - Determinism: `setNumThreads(1)`, golden *score ranges* with a tolerance per
    platform, never golden embeddings.
- **Unit tests**:
  - YuNet decode;
  - alignment;
  - quality gates;
  - matching, identity-level ambiguity, temporal agreement;
  - track cache;
  - token buckets;
  - encryption AAD swap rejection;
  - HMAC events and jobs;
  - manifest verification of a tampered file and sidecar;
  - jurisdiction table;
  - friction direction;
  - retention and erasure;
  - copy lint.
- **Security tests**:
  - a cross-tenant matrix over every face endpoint, media path, gallery, job, and
    version;
  - forged and unsigned event rejection;
  - path traversal;
  - a role matrix for viewer, admin, owner, and platform admin;
  - watchlist relabel bypass;
  - dual control on relaxations.
- **Erasure completeness**: after enroll → match → alert → erase, the person is absent
  from the DB, disk, Redis, gallery ack, chain payloads, exports, and the notification
  outbox. Legal-hold items are pseudonymized.
- **Failure injection**:
  - Redis down;
  - the faces service killed mid-job;
  - disk full on a crop;
  - a model sha mismatch;
  - a missing key;
  - a stale heartbeat;
  - SQLite busy;
  - erasure during an in-flight match.
- **Real-model tests** (marker `real_model`, run in the inference image): enroll
  synthetic A, A matches, B does not, plus a degradation envelope (IOD 24/32/48, JPEG
  q30, blur, yaw ±20/35°).
- **Accuracy**: `evaluate_faces.py` reports open-set FPIR/FNIR at gallery sizes
  10/100/1000 and TAR@FAR 1e-3/1e-4/1e-5 on user-supplied data, and demographic
  differentials where lawful labeled data is available.
  - **Release gate**: if no lawful demographic evaluation data is available here,
    3.0.0-validation.md says so explicitly, and the model card states "demographic
    differential not yet measured".
  - **Legal sign-off on SFace training-data provenance is a release gate.** It is
    recorded as an open item for the product owner, and the product must not use
    "commercial-safe" wording.
- **Performance gates**:
  - `benchmark_faces.py`: p95 per face and RSS against a committed baseline, failing on
    > 20% regression;
  - detection FPS with faces on falls by ≤ 10%;
  - measured image-size budget.
- **E2E** (labeled "AMD64 CPU E2E", Jetson pending):
  - the `docker-compose.e2e.yml` stack with an RTSP loop of a synthetic-face clip;
  - the result shows up as a FaceRecognitionLog row, a watchlist alert with the verify
    flow in the browser, a sealed crop, and incremented metrics.
  - Docker E2E needs a local Docker daemon. This host has none running and the default
    context points at the user's home server, so that run is left to the user unless
    approved; the native-process E2E runs here.
- **Frontend**: Vitest coverage of the wizard, verify flow, compliance panel, and
  similarity bands. Playwright + axe is a documented follow-up, since CI has none today.

## 3. PR #4: Early Warning: Physical Events (renamed; P16, P19)

### 3.1 Scope and framing (P16, P17, O8, O9, O11, C11)
- Each detected pattern is an **observable physical event**. No labels or features
  infer emotion, intent, or aggression. The score belongs to the **scene/event**, never
  to a person, and is never persisted against a track or identity.
- **Never joined to face identity**: no name enrichment and no per-person history.
  A feature-allowlist test enforces that no identity or appearance features reach the
  scorer.
- **No audio in v1**: there is no ingest path, and audio raises consent-law issues.
  The acoustic hook is listed as a future, opt-in item.
- **Patterns**:

  | Pattern | Default | Severity |
  |---|---|---|
  | Close-proximity rapid approach | on | early warning, shown in the timeline only (no notification) until the site is calibrated |
  | Contact impulse (shove/strike) | on | alert – verify |
  | Multi-person rapid movement (fight) | on | critical – verify |
  | Person down | on | **welfare check** playbook, not framed as a threat |
  | Weapon-like object near hand | on | alert – verify; critical only when corroborated by a raised-arm + proximity event |
  | Crowd convergence/dispersal | opt-in per camera with a venue flag | optical-flow divergence |
  | Extended dwell | off by default, owner-configured zones only | info/digest; never fused with other signals or escalated |

- **EU/EEA workplace or education sites**: the confrontation patterns are disabled, and
  an Art. 50-style disclosure goes in the notice kit.
- **Built-in, editable SOP per stage** on each alert card, plus "watch live":
  - early warning: watch for 30–60 s;
  - alert: on-site staff observe and de-escalate;
  - critical: follow the site emergency procedure after live confirmation.

  No action is taken against an individual on these alerts alone.

### 3.2 Pose and timing (C12, C13, C14, C15, S20)
- **Top-down pose on YOLO person crops**, only for tracks that pass a cheap box-level
  proximity/interaction gate.
  - Model: **RTMPose-t (Apache-2.0)** ONNX via the same onnxruntime, bundled through
    the model manifest.
  - This avoids the AGPL pose weights and makes cost scale with interacting people.
- **Burst sampling**: when the gate fires, that camera's involved tracks are sampled at
  10–15 fps within a global budget. Velocities come from capture timestamps, and
  window-displacement features cover 0.5–1 s.
  - Each pattern declares a minimum effective fps. Below it, the pattern reports
    "inactive (insufficient frame rate)".
- **Normalization**:
  - by torso length / shoulder width, with distances between foot points;
  - optional 4-point ground-plane homography in the zone editor;
  - facing-direction suppressed when the geometry is degenerate (overhead or fisheye).
- **Person down** uses fall dynamics (fast normalized hip descent) plus stillness plus an
  aspect change, with exclusion zones (benches, beds).
- **Discriminators against false positives**:
  - asymmetry of limb energy;
  - a reaction impulse in the other person;
  - alternation and repetition;
  - sustained low-velocity overlap read as an embrace (a negative feature);
  - zone and schedule exclusions (gym, dance floor, playground);
  - a per-camera hourly motion baseline (z-score).
- **Groups** are connected components of the proximity graph.
- **Tracker upgrade**: ByteTrack-style matching (Kalman + two-stage association)
  replaces the IoU-greedy centroid tracker. Tested on ID-switch scenarios.

### 3.3 Scoring and calibration (C15, C16, O5, O10, A17)
- Per pattern: regularized logistic regression with documented priors. The output is
  "uncalibrated score" and stage, with contributing signals shown.
- Calibration:
  - Feedback labels: True–escalated / True–resolved / False–benign
    (play/hug/sport/staff) / Unsure, with a reason code.
  - Feature vectors from **randomly sampled non-alert windows** are logged.
  - A refit (LR shrunk toward priors) needs a minimum N per site, owner approval, and is
    rollbackable. Lowering sensitivity is a coverage op.
- A calibration panel shows per-camera precision, false alerts per camera-day, and sample
  count.
- "≈x% of similar alerts here were confirmed" is shown only after calibration, with N
  and date.
- **Fairness monitoring**: per-camera alert-rate deviation flags, plus a DPIA/AI-Act
  impact template in the docs. Precursor clips follow standard alert retention.

### 3.4 Defaults and rollout (P18, O18, C17)
- Per camera: on for US non-workplace sites. Turning it off is immediate, audited, and
  notifies the owner.
- Employee-only cameras default to off in states with employee-monitoring notice laws
  until the notice is acknowledged.
- **Shadow mode** per camera (scored and logged, no notifications) is offered for pilot
  calibration.
- Evaluation:
  - **synthetic keypoint trajectories** verify the code only;
  - a **staged, consented dataset** plus a **≥ 100 camera-hour negative soak** are
    documented as release prerequisites for efficacy claims; they need the product
    owner's footage;
  - **no lead-time or accuracy claims until then.**

## 4. Sequencing and versioning
- PR #3 (face recognition) → full verification → PR #4 (early warning), with 3.0.0 set
  in PR #4 per the product owner. The panel suggested 3.0.0 for face recognition and
  3.1.0 for early warning; the owner's instruction wins, and this is noted in the
  release notes.
- Items that need the product owner and cannot be completed here:
  - legal sign-off on SFace provenance and the jurisdiction table;
  - consented or staged datasets for demographic and precursor evaluation;
  - Jetson target evidence;
  - Docker E2E on a local daemon.


---

# v3 changes: these SUPERSEDE v2 where they conflict (panel round 2)

Tags: P=privacy R2, C=CV N#, S=SRE R#, A=AppSec R#, O=SecOps.

## A. Biometric capture only behind an open gate, never persisted (P-R1, P-R2, S-R1, S-R2, A-R1, A-R2, C-N4)
- **The gate is enforced upstream.** The API keeps a per-camera "face capture allowed"
  flag in the DB and mirrors it to Redis. Inference reads it on its existing 5 s
  reconcile and **produces no head crops** for a camera whose gate is not open. "Not
  open" covers:
  - onboarding not done;
  - `awaiting_confirmation`;
  - a hard-blocked jurisdiction;
  - a consented-tier camera that is not `consented_population`;
  - face recognition switched off for the camera;
  - the kill switch.

  The faces service re-checks before matching, and the worker checks again. A test
  asserts that a camera at an Illinois public-facing site produces zero crop messages.
- **New install behavior:** enrollment works immediately. No live faces are processed
  until the ~60 s onboarding acknowledgement is done.
- **A separate non-persistent transport, `redis-transient`**, a second Redis service
  configured with `--appendonly no --save "" --maxmemory 48mb --maxmemory-policy
  allkeys-lru` and its own `requirepass`. The main Redis budget and the
  `sentinel:alerts` stream are never shared with it.
- **Crop messages** use AES-GCM under `HKDF(device_key, "face-crop-v1")`. The AAD covers
  `camera|track|capture_ts|msg_id`, so the message is both confidential and
  authenticated.
  - The faces service derives the tenant from `camera_id` through the DB, drops crops
    older than 2 s, and XDELs each crop after processing.
  - Messages carry a unique `msg_id` and are deduplicated.
- **Producer rate caps:**
  - 1 crop per unresolved track per 500 ms, keeping the best quality in the window;
  - 0 crops for tracks already resolved, until the cache is invalidated;
  - at most 6 per second per camera, plus a global cap;
  - drop counters.

  JPEG encoding runs off the detection loop, in a bounded thread. Before downscaling to
  stay under ~60 KB, JPEG quality is lowered first. Quality gates use the transmitted
  pixels (C-N5).
- **Test:** after an E2E run, grep the main `redis-data` volume for JPEG magic bytes and
  expect zero hits.
- **Signing everywhere:** HKDF info strings are separate per hop (`face-crop-v1`,
  `face-event-v1`, `face-job-v1`, `face-heartbeat-v1`).
  - The heartbeat is HMAC-signed and covers applied gallery versions plus model sha256s.
    capabilities.py and the erasure completion check verify the MAC.
  - Replay protection: unique ids plus a freshness window on every signed message.
- **Cheap network hardening now** (A-R3): `requirepass` on both Redis instances, read
  from secret files, and a compose network split so nginx cannot reach Redis. Full
  per-service ACLs remain a follow-up.

## B. Engine specifics (C-N1, N2, N3, N5, N10; S-R6)
- **Detector: YuNet `2026may` (dynamic shape, MIT)** in ORT at a fixed 160×160 input.
  The 2023mar file is not used.
  - A unit test asserts the session input shape matches what the engine feeds.
  - If 2026may turns out to be unusable, the fallback is a 640×640 mosaic of up to
    sixteen 160×160 tiles with 2023mar.
- **Decode spec**, matching OpenCV 4.8+ `face_detect.cpp`:
  - Input is BGR float32 0–255 NCHW, padded to a multiple of 32.
  - Outputs are bound **by name**.
  - `score = sqrt(clip(cls)*clip(obj))`.
  - Boxes: cx=(col+b0)s, cy=(row+b1)s, w=exp(b2)s, h=exp(b3)s.
  - Landmarks: (kps+col/row)s.
  - Then threshold, `NMSBoxes` with IoU 0.3, and top-k.
- **SFace spec:**
  - Input is **RGB** float 0–255 NCHW, 112×112, with no normalization.
  - Alignment is a numpy Umeyama similarity transform to the ArcFace 112 template,
    with YuNet landmark order mapped 1:1. RANSAC is not used.
- **Golden-parity real-model tests** (run in the inference image with cv2 4.11):
  - numpy decode vs `cv2.FaceDetectorYN`: boxes and landmarks within 1 px, scores
    within 1e-3;
  - alignment + embedding vs `alignCrop` + `feature`: cosine ≥ 0.995.
- **ORT settings:** `intra_op_num_threads=1`, `inter_op_num_threads=1`,
  `session.intra_op.allow_spinning=0`.
- **ORT pinning:** one onnxruntime version, verified to have wheels for:
  - cp310 manylinux x86_64 and aarch64 (portable images);
  - cp312 aarch64 (the Jetson container, which needs its own deps);
  - the supported Windows Python versions.

  Its dependencies (`flatbuffers`, `protobuf`, `coloredlogs`, `sympy`, `packaging`) are
  added to the locks, and `pip check` runs in the build smoke step.
- **Jetson** runs ORT on CPU only. This is recorded as "pending target evidence".

## C. Thresholds and evaluation honesty (C-N6, C-N7, P-R6, A-R9)
- **Shipped defaults** are watchlist **0.50** and recognized 0.42, with floors at 0.50
  and 0.40. They stay at those floors until `evaluate_faces.py` has run on lawful data.
  The validation doc records which applies, and the UI labels its estimate
  "estimate – source: unmeasured".
- **Demographic differential gate:**
  - Build a **demographically balanced synthetic identity set** (skin tone × gender ×
    age), with genuine pairs that vary pose ≥ 20°, lighting, and expression.
  - Measure the false-match rate per group at the watchlist threshold. If any group is
    more than 2× another, raise the floor until it isn't.
  - Disclose it as "indicative, synthetic". Real-data evaluation remains a product-owner
    item.
- **Synthetic assets:**
  - Record generator, model, prompt, seed, and terms.
  - Acceptance test: genuine pairs ≥ threshold+0.05 and impostor pairs ≤ floor−0.05
    under the real model. Assets that fail are regenerated.
  - Keep the set under 5 MB, and never use it to set thresholds or claim accuracy.
  - Memorization check: no strong match to any real identity in the test set.

## D. Governance corrections (P-R3, R4, R5, R7, A-R4, A-R5, O)
- **Jurisdiction table:**
  - The `incident` basis is **disallowed in IL, TX, and CO**, so watchlists are
    effectively off there. The compliance panel says so.
  - WA allows it under the RCW 19.375 security exception with an MHMDA attestation.
  - UK allows it only with a DPIA plus a substantial-public-interest condition.
  - Other comprehensive-law states use owner-attested opt-in consent when the law's
    threshold is met.
  - Add a CCPA "Limit use of SPI" contact line and a Baltimore "monitor" row.
- **`legacy_unverified` rows never load into the gallery** until an owner records a
  basis. Otherwise they auto-expire at 30 days. The worker re-validates this flag too.
  The worker, not the API, re-encrypts or moves legacy thumbnails.
- **Single-owner tenants:** watchlist enrollment or relabeling and any relaxation need a
  **second approver with the admin role**. With no admin, a 24 h cooling-off period plus
  re-confirmation applies, and it is audited. This extends `evaluate_quorum` with a
  `watchlist_sensitive` flag.
- **Compliance record retained for 5 years after erasure:** the encrypted signed release
  document plus consent and withdrawal timestamps, keyed by subject_ref. It holds no
  image and no embedding. It is excluded from the erasure-absence test and stated in the
  public policy.
- **Erasure auto-execution at 7 days** applies only to a recorded, verified subject
  request. Any owner can veto it, and it never touches legal-hold evidence.
- **Consent withdrawal** (immediate) applies only to consent- or employment-basis
  entries. Watchlist entries keep the dual-control erase.
- **Re-activation** goes through the watchlist dual-control path with re-review. That
  covers `is_active=true` on an expired or suspended entry and toggling `alert_on_sight`.
- **Evidence crops:** when an alert becomes evidence, the worker moves its crop into
  `clips/<tenant>/<camera>/faces/`. **The sealed sha256 is over the plaintext JPEG**,
  and verification decrypts first. This is tested.
- **No retrospective search-by-face across archived footage.**
- **Minors:** verified parental consent is required as the basis under any label.
- **The public policy states** backup rotation and maximum age, that backups are
  ciphertext, and that the key is excluded.
- **AI Act roadmap note** for the future EU 1:1 mode. **NLRA caution** in the
  early-warning knowledge base.
- **Responsible-use rule:** neither feature may be used for employee productivity or
  behavior scoring.
- **Snooze never hides `face_watchlist` or critical alerts.** They become "silenced
  (logged + badged)", and full suppression needs an owner.
- **"Unsure"** counts as not confirmed: escalation stays blocked and the alert goes to a
  second reviewer. A viewer's "Confirmed" allows only escalation to on-site staff; any
  external action needs an admin or owner.
- `/api/faces/status` returns the model, dimension 128, the effective thresholds, and
  readiness.

## E. Migration 012 (S-R3)
- No table rebuild. Inside the transaction:
  1. `PRAGMA secure_delete=ON`;
  2. `UPDATE known_faces SET embedding=x''`;
  3. ADD COLUMNs only;
  4. new tables.
- `VACUUM` runs as a post-migration maintenance job with a free-space check
  (≥ 2× DB size). Health shows "pending vacuum" until it has run. The raw-file grep test
  runs after that job.
- Rollback note: 2.4.0 cannot read migration-012 data, so take a backup before upgrading.

## F. Runtime and operations (S-R4, R5, R7–R10; C-N8)
- **E2E evidence:**
  - **Release evidence: Docker E2E with the *shipped CPU* inference image on the
    product owner's x86 server**, labeled "AMD64 CPU E2E (shipped image)".
  - **Supplementary:** a test-only CUDA 12.8 image and overlay under `tests/e2e/`,
    labeled "AMD64 CUDA E2E (test-only image)". It records driver, CUDA, and torch
    versions and the image digest.
  - **No production `docker-compose.gpu.yml` and no official CUDA image in PR #3.**
    Those belong in a separate future PR.
- **Heartbeat payload:**
  - `device_id`, `state` (starting/ready/degraded/safety_disabled);
  - `models_verified`, breaker state;
  - `loop_tick_at`, stamped by the main loop;
  - `last_crop_received_at`, applied gallery versions, redacted `last_error`;
  - an HMAC.

  Ready means the key is ≤ 30 s old, the loop tick is fresh, and the breaker is closed.
- **CPU:** `torch.set_num_threads(max(1, cores - faces_threads - 1))` in inference, and
  explicit `cpus:` on inference and faces.
- **Memory:** reconcile systemd `MemoryMax` with compose and add a faces unit at 512M.
  Record peak RSS at 1, 4, and 8 cameras.
- **Inference metrics hash:** crops produced and dropped (by reason), gate-closed skips,
  pose latency, and loop cycle time.
- **Image size:** budget AMD64 inference at ≤ 560 MiB and record the measured size per
  architecture.
- **Watchdog:** the disk-pressure policy includes `faces/*/log` and encrypted enrollment
  media.
- **SQLite:** the faces service opens it with `?mode=ro` on the shared read-write volume
  (WAL needs `-shm`). Test it next to the API and worker writers.
- **Worker tolerance:** a test confirms it acks and ignores unknown event types.
- **Kill switch:** `faces.enabled=false` in config, with no DB change needed.
- **RTMPose (PR #4):**
  - It runs in a bounded worker thread inside inference (copied crops, drop-oldest).
  - Burst mode bypasses the frame divisor for that camera only, within a global pose
    budget of crops per second. Bursts are disabled at the throttle and pause thermal
    levels.
  - The same per-stage guards apply.

## G. QA gate additions (A-R8)
- pytest markers `real_model` and `e2e` are registered and run with `--strict-markers`.
- A CI job builds the inference image and runs `-m real_model` inside it. The release
  gate **fails rather than skips** when assets are missing.
- Coverage ≥ 85% on `sentinel/faces/*`, `sentinel/compliance/*`, and the new worker
  paths.
- **vitest-axe** assertions on the wizard, verify flow, compliance panel, and alert card:
  crop alt text, similarity bands not conveyed by color alone, and keyboard operation.

## H. PR #4 corrections (P-R8, m1; C-N9; O items 3–5)
- **Sampled non-alert features** are derived scalars only (no keypoints, crops, or IDs),
  kept ≤ 30 days or until refit. They are a per-site opt-in, off in EU/UK unless a DPIA
  has been uploaded, and stated in the policy.
- **Lowering sensitivity and turning off per camera are both immediate**, audited, and
  notify the owner. This replaces "coverage op" in §3.3.
- **RTMPose-t spec:**
  - Input 256×192 (H×W), top-down affine crop with bbox scale 1.25 at a fixed aspect
    ratio.
  - RGB with mean [123.675, 116.28, 103.53] and std [58.395, 57.12, 57.375].
  - SimCC outputs (1,17,384) and (1,17,512) with split ratio 2.0; location is
    argmax/2; confidence is min(max_x, max_y) with a threshold around 0.3; then inverse
    affine.
  - Golden test against rtmlib output on a fixture: keypoints within 2 px.
  - Pin the **COCO-only checkpoint** if available. **Pose weight provenance goes into
    the legal-signoff release gate.**
- **Operations features:** a noisy-camera suggestion when precision is below X% over
  7 days; per-pattern enable per camera; feedback weighted by reviewer role; and refit
  audit entries.


## I. Final panel round 3 edits (all panelists approved; these are the conditions)
- **C-N11 (CV, condition of approval):** the acceptance filter ("assets that fail are
  regenerated") applies **only to functional-test fixtures**.
  - The demographic-differential set is generated once from fixed seeds recorded in the
    manifest, with **no score-based selection**.
  - Metric: per group, the impostor-score p99 and p99.9 and the genuine-score median,
    with a minimum pair count per group. The watchlist floor is raised if any group's
    impostor tail is materially higher.
  - This replaces the "2× FMR" ratio, which is meaningless at achievable set sizes.
  - Reported as indicative.
- **Decoder parity:** if cv2 4.11 cannot load 2026may, the decode golden test uses
  2023mar in both cv2 and ORT at 640×640. A separate ORT-only parity check compares
  2026may with 2023mar on the same input (boxes within 2 px). (CV, SRE)
- **`redis-transient` hardening:**
  - pinned digest, `read_only`, `cap_drop: ALL`, `no-new-privileges`;
  - `mem_limit` 64m, a healthcheck, internal network only;
  - a dependency of inference and faces. If it is down, crops are dropped and detection
    continues. (SRE)
- **Rollback note** ("backup before upgrading") also goes into the release notes and the
  upgrade docs. (SRE)
- **`PRAGMA secure_delete`** is set on the migration connection and on the deferred
  VACUUM connection. (AppSec)
- **Owner veto of a verified erasure request** must record a legal exception (legal
  hold, statutory retention, or an unverifiable identity), and the requester is notified
  within the statutory window. (Privacy)
- **Logs and counters** never include crop bytes or identity metadata. (Privacy)
- **Tracked follow-ups (not in these PRs):** per-service Redis ACLs; an official amd64
  CUDA image; the EU 1:1 verification mode; Playwright + axe in CI.
- **Hard release gates the product owner must clear:** legal sign-off on SFace and
  RTMPose weight provenance and on the jurisdiction table.

**Panel verdicts after round 3:** Privacy APPROVE · CV/ML APPROVE (with the C-N11 edit
above) · SRE APPROVE · AppSec/QA APPROVE · SecOps/Ethics APPROVE (round 2).

## J. Amendment 2026-12-14: GPU-only inference (product-owner directive)

The product owner directed that **inference never runs on CPU**, for any model. This
overrides the CPU-related parts of sections 2.1, B, and F:

- **Face models run on ONNX Runtime with the CUDA execution provider only**
  (`onnxruntime-gpu==1.32.0` for CUDA 13, `session.disable_cpu_ep_fallback=1`, provider verified
  after session creation). If CUDA is unavailable, the face stage reports
  "not running" with the reason. It never falls back to CPU. ORT shares the
  `nvidia-*` CUDA/cuDNN wheels already pulled in by torch cu130 and loads them with
  `onnxruntime.preload_dlls()`.
- **The official inference image is CUDA 13.0 (cu130, amd64; driver 580+).** The "official CUDA image"
  follow-up is delivered by the camera-wizard/GPU PR, which this PR builds on. Release
  E2E evidence is "AMD64 CUDA E2E (official image)" on the product owner's RTX 5060
  server. Jetson remains "pending target evidence" and must use its GPU.
- **Interim placement (this PR, first slice):** the inference process hosts the
  *crop-producer* half of the face pipeline. For cameras whose gate is open it runs
  YuNet on the GPU on tracked people's head regions and applies the live quality gate.
  It does **not** compute, store, or transmit identity templates. Every decision is
  written to the camera's live model trace (metadata only). Identity matching,
  enrollment, crop transport over `redis-transient`, and signed events stay in the
  faces service as specified in section A. Until that service ships, the trace says
  that matching is pending.
- **Gate evaluation** is read-only in the inference reconcile (5 s), using the same
  `evaluate_camera_gate` function the API will mirror to Redis. A camera with no
  `face_settings` row, or one whose site belongs to another tenant, is closed.
