# Plan: Face Recognition as the Front-Line Feature (PR #3) and Precursor Detection (PR #4)

Status: DRAFT v1, for expert panel review. Sentinel 2.4.0 → 3.0.0 after both PRs.

## 0. Context and ground truth (from code research)

- Face recognition is **dormant**. Nothing matches faces live: `detect_faces()` is only
  used at enrollment, `match_face()` only in tests, nothing writes
  `FaceRecognitionLog` or emits `face_*` alerts.
- The capability is hard-wired off outside test environments (`capabilities.py:232`).
- Runtime dependencies are not installed anywhere.
- It uses **InsightFace buffalo_s**, whose model weights are licensed for
  **non-commercial research only**, so it cannot ship in a commercial product.
- Enrollment runs in the API process, but the core API image has no numpy or OpenCV
  and a 512 MB memory limit.
- The inference service (`scripts/run_all_pipelines.py`) runs one shared YOLO model with
  per-camera state, with frame divisors by resource mode, bounded batches, and thermal
  throttling. Alerts go through the `sentinel:alerts` Redis stream to `alert_worker`
  and notifications.
- The inference images ship `opencv-python-headless==4.11.0.86` (py3.10 locks), which
  has `cv2.FaceDetectorYN` and `cv2.FaceRecognizerSF`. The Jetson image uses apt
  OpenCV (Ubuntu 24.04 → 4.6.0), which can run the YuNet 2022mar model but not 2023mar.
- Legal: biometric identification triggers BIPA (IL), CUBI (TX), RCW 19.375 (WA),
  NYC signage law, the Portland private-entity ban, GDPR Art. 9, and EU AI Act
  Art. 5(1)(e) (no untargeted scraping into FR databases).
- FTC v. Rite Aid (2023) sets the US "reasonable safeguards" baseline: accuracy
  testing, human review, notice, retention limits.

## 1. Product decisions (user-directed, with my calls marked)

1. Face recognition **ships installed, bundled, and ON by default**. No model
   provisioning step, and it works offline out of the box on AMD64 CPU, ARM64 CPU,
   and Jetson.
2. **On by default** means: the engine runs on every enabled camera, and enrollment
   and watchlist matching work immediately after install.
3. My call: lawful by design. These are defaults, not opt-ins:
   - **Non-enrolled faces are processed transiently and never stored**: no
     embedding, no thumbnail, no log. Unknown-face logging is a per-tenant opt-in.
   - **Jurisdiction setting** on the tenant, chosen at onboarding, default `us_general`.
     - Portland (public accommodation) **hard-disables** live matching.
     - EU/UK, Illinois, Texas, and Washington-health contexts require an owner
       attestation of a lawful basis, consent, and signage before live matching starts.
       Until then, enrollment works and the dashboard explains what is missing.
   - **Signage/notice kit**: a downloadable entrance-sign template plus a
     public retention-policy text.
   - **Enrollment requires a recorded basis**: consent (with method and date) for
     employees/VIP/visitors, or an incident reference for watchlist ("banned")
     entries. No auto-enrollment from footage, ever (EU AI Act Art. 5(1)(e)).
   - **Retention**: match logs 30 days (max 365); watchlist entries expire after
     365 days unless re-reviewed. Enforced by worker maintenance.
   - **Per-person erasure** (KnownFace, embedding, thumbnails, all logs, denormalized
     names) as an owner dual-control action.
   - **Human review**: alerts show the match score and the enrolled vs. live crop side
     by side. Watchlist alerts are labeled "possible match – verify".
4. Face recognition becomes a **per-camera feature**, default on, independent of the
   single-active-profile model. The legacy `face_recognition` profile template is kept
   for compatibility; it maps to "face zones only" filtering.

## 2. PR #3 — Face recognition architecture

### 2.1 Models (commercial-safe, bundled, verified)
| Model | License | Use |
|---|---|---|
| YuNet `face_detection_yunet_2023mar.onnx` (232 KB) | MIT | Detector, OpenCV ≥ 4.8 |
| YuNet `face_detection_yunet_2022mar.onnx` | MIT | Detector, OpenCV 4.5.4–4.7 (Jetson apt 4.6) |
| YuNet `face_detection_yunet_2026may.onnx` (230 KB) | MIT | Detector, OpenCV 5.x |
| SFace `face_recognition_sface_2021dec.onnx` (38.7 MB) | Apache-2.0 | 128-d embedding |

- The files are downloaded at **image build time** by pinned URL plus sha256. Startup
  never downloads.
- Install location: `/opt/sentinel/models/face/`, with `.sha256` and
  `.provenance.json` written through `ModelManager` (license, source URL,
  acquisition).
- Non-Docker installs (systemd, Windows) use
  `scripts/download_models.py --face`, which is run by provisioning.
- At runtime the detector variant is chosen by `cv2.__version__`, and both files'
  checksums are verified before loading.
- `THIRD_PARTY_NOTICES.md` gets a face-model section, including the dataset-provenance
  caveat.
- InsightFace code paths and the buffalo_s reference are removed.

### 2.2 Engine (`sentinel/faces/engine.py`, inference image only)
- `FaceEngine` loads YuNet and SFace once per process (the "one shared model"
  invariant). It holds no per-camera state.
- `detect(frame, person_boxes)`:
  - It runs only when the YOLO frame has ≥1 `person` detection.
  - YuNet runs on the expanded upper region of each person box (head region),
    resized to ≤ 320 px.
  - At most 8 faces per frame.
- Quality gate, applied identically at enrollment and at match time:
  - detector score ≥ 0.85;
  - inter-ocular distance ≥ 24 px (face ≥ ~48 px);
  - Laplacian variance ≥ 40;
  - yaw/roll from landmarks within ±35°.
- `embed()` uses `alignCrop` then `feature` to produce an L2-normalized 128-d
  float32 vector.
- Matching:
  - Cosine similarity against a per-tenant in-memory gallery (numpy matrix, a single
    matmul).
  - Default threshold **0.42** (SFace published 0.363). A conservative margin
    reduces false matches. It is configurable per tenant within [0.36, 0.60].
  - Top-1 must beat top-2 by ≥ 0.05, or the result is "ambiguous" and not alerted.
- Per-track identity cache, keyed by tracker ID: a track is re-identified at most
  every 2 s. The best-quality face over the track is used, and an alert fires once
  per track per identity.
- Budgets:
  - ≤ 6 face embeddings per second per camera and ≤ 30 per second per process
    (token buckets).
  - CPU thread pool size 1–2.
  - Measured memory added: target < 150 MB RSS.

### 2.3 Gallery and enrollment
- `KnownFace` gains:
  - `embedding_model` (`sface-2021dec`);
  - `embedding` stored **encrypted at rest** (Fernet, same key infrastructure as
    camera credentials);
  - `consent_basis` (`consent`, `employment`, `incident`, `other`);
  - `consent_method`, `consent_recorded_at`, `basis_reference`, `expires_at`,
    `enrollment_status` (`pending|ready|failed`);
  - `reviewed_by`.
- Multiple samples per person: a `KnownFaceSample` table with 1–5 embeddings. The
  gallery holds them all, and the max similarity is used.
- Enrollment flow:
  1. The API (no cv2) validates the upload, writes the image to `faces/<tenant>/`, and
     creates rows with `enrollment_status=pending`.
  2. It pushes a job to the bounded Redis list `sentinel:faces:enroll`.
  3. The inference service consumes the job, runs the same quality gate, embeds, and
     stores the encrypted embedding (`ready`), or `failed` with a reason (no face,
     multiple faces, low quality).
  4. It publishes `sentinel:faces:gallery-reload:<tenant>`.
  5. The UI polls status.
- No embeddings of anyone not explicitly enrolled are ever stored.

### 2.4 Events, logs, alerts
- The inference service publishes `face_match` events on `sentinel:alerts`, containing:
  - type `face_recognized` (info), or `face_watchlist` (critical, from label `banned`
    / `alert_on_sight`);
  - tenant, camera, track, known_face_id, similarity, bbox, and a live face crop
    (JPEG, written by inference to `faces/<tenant>/log/`).
- `face_unknown` is emitted only if the tenant opted in to unknown logging.
- `alert_worker` persists a `FaceRecognitionLog` for matches only, and creates an
  `Alert` for watchlist and `alert_on_sight` matches. Notifications use the existing
  pipeline, with dedup per (identity, camera) for 10 minutes.
- Live face crops for log entries are evidence. They are hashed and sealed in the
  audit chain like clips.

### 2.5 Capability and configuration
- `InferenceConfig.face_recognition_enabled = True` by default.
- `face_model: Literal["sface-2021dec"]`.
- The `face_detection_size` config value is reused for the detector input cap.
- Real readiness replaces `is_test_env`. The inference service publishes a heartbeat
  `sentinel:capability:face_recognition` containing: models verified, OpenCV version,
  detector variant, and last error.
  - `capabilities.py`: available = config enabled and models installed; ready =
    heartbeat fresh (≤ 30 s) and verified.
  - The faces router stays reachable when not ready (status, list, enroll-queue),
    instead of returning 503 for everything.
- The 4096 MB face profile hardware requirement is removed; it runs on CPU.
- Per camera: new column `cameras.face_recognition_enabled BOOLEAN DEFAULT 1`
  (migration 012). Turning it **off** for a camera is a coverage reduction, so it needs
  owner approval (new coverage op). Turning it on is immediate.
- Per tenant: `face_settings` (jurisdiction, attestation, threshold,
  unknown-logging, log retention).
  - Lowering protections (enabling unknown logging, raising retention) is an
    owner-only change.
  - Threshold changes are owner-only and audited.

### 2.6 Privacy and governance features
- **Jurisdiction gate**: the Portland, EU, UK, IL, TX, and WA rules above.
  Hard-disable plus attestation records. These are stored in the audit chain.
- **Notice kit**: an endpoint returning a printable sign (NYC DCWP-style wording) and
  retention-policy text populated with the tenant's settings.
- **Retention**: maintenance purges face logs older than the retention window, and
  their crops; and expires KnownFace watchlist entries past `expires_at`, unless
  renewed with review.
- **Subject erasure**: `face.erase_subject` is a dual-control action. It deletes
  KnownFace, samples, enrollment images, logs, and log crops, and nulls `matched_name`.
- **Subject export** (access request): a JSON + image bundle for one person.
- Audit chain entries for enroll, update, delete, erase, settings changes, and
  attestation.

### 2.7 Front-line UX
- Face Recognition moves to the top of the sidebar ("People").
- Dashboard card: live recent matches with thumbnails and engine health.
- Face page:
  - engine status and health;
  - enroll wizard: 1–5 photos, label, consent basis, watchlist reason, expiry;
  - processing status;
  - gallery with sample management;
  - match log with live vs. enrolled crops and similarity;
  - per-camera toggles;
  - compliance panel (jurisdiction, attestation, signage kit, retention);
  - per-person erase/export.
- Alerts page renders face alerts with side-by-side crops.

### 2.8 Validation (production readiness evidence)
- Unit tests: quality gate, gallery matching, ambiguity rule, token buckets, track
  cache, encryption round-trip, model checksum and variant selection, jurisdiction
  gate, retention, erasure.
- Integration tests:
  - inference → stream → worker → log/alert with a fake engine;
  - enrollment job round trip;
  - API gating;
  - migration 012.
- Real-model tests (marked, run in the inference image), using public-domain
  portraits fetched at test time and **not committed**:
  - enroll person A from photo 1, match person A in photo 2 above the threshold;
  - person B does not match;
  - group photo detects multiple faces.
- Accuracy harness `scripts/evaluate_faces.py`: runs on a user-supplied labeled pairs
  folder (e.g. LFW) and reports TAR@FAR and the threshold curve.
- Performance harness `scripts/benchmark_faces.py`: per-face latency and RSS on the
  host. Results are recorded in `docs/releases/3.0.0-validation.md`. Jetson numbers
  are explicitly marked "pending target evidence" (CLAUDE.md).
- E2E: the Docker stack with the inference image on CPU (no GPU here) plays a test
  video or an image sequence through a file-source camera. A watchlist alert appears
  in the UI (browser check).

## 3. PR #4 — Precursor ("pre-incident") detection

### 3.1 Honest framing
- No model can reliably predict crimes. This feature detects **observable behavioral
  precursors** in real time and raises **early-warning alerts for human review**,
  with a calibrated risk score and the contributing signals.
- It never uses face identity, demographics, clothing, or appearance attributes as
  risk inputs (fairness and legal).
- Copy says "early warning – verify", never "crime detected".

### 3.2 Signals
1. **Pose**: a shared YOLO pose model (Ultralytics `yolo11n-pose`, AGPL-3.0, the same
   license family as the current detector, bundled with sha256 and provenance). It
   produces 17 keypoints per person.
2. **Tracking**: the existing tracker gives per-person trajectories.
3. **Audio**: the existing acoustic detector (shouting, screaming, glass, gunshot),
   optionally fused when the camera has audio.
4. **Objects**: COCO knife and baseball bat as weapon cues, with conservative
   thresholds.

### 3.3 Precursor patterns (v1)
| Pattern | Features | Stage |
|---|---|---|
| Escalating confrontation | 2+ people facing each other at < 1.2 m (scaled by person height) for > 3 s, closing distance, raised arm/hand velocity toward the other, optional shouting audio | early warning |
| Physical aggression (shove/strike) | wrist velocity spike into the other's torso box, sudden backward displacement of the other | alert |
| Fight | sustained multi-limb high-velocity interaction, ≥ 2 people, ≥ 2 s | critical |
| Person down | torso angle near horizontal plus low hip height for > 5 s after a fall motion | alert |
| Crowd convergence / sudden dispersal | rapid density increase toward a point, or radial outward running | early warning |
| Weapon presence | knife or bat detection near a hand keypoint for ≥ 3 frames | critical |
| Loitering with pacing near entry | dwell > N min in a zone with back-and-forth path | early warning |

### 3.4 Scoring
- Per pattern: a logistic model over normalized features, with hand-set initial
  weights documented in code. Temporal smoothing uses EMA and hysteresis (enter ≥ 0.7,
  exit ≤ 0.4).
- The output is a per-group "risk score" in 0–1 plus a stage. Thresholds are per
  camera with three sensitivity presets.
- **Calibration loop**: operator feedback (true/false) on precursor alerts is stored.
  `scripts/calibrate_precursors.py` refits weights per site with Platt scaling and
  reports precision and lead time.
- A pluggable learned classifier interface (`PrecursorClassifier`) allows a future
  licensed action-recognition model. Commonly used academic violence datasets
  (e.g. RWF-2000) are non-commercial, so none is bundled.

### 3.5 Runtime and budgets
- The pose model runs only when ≥ 2 persons are tracked (or 1 for person-down), every
  Nth frame per the resource mode.
- Feature extraction is in numpy. Per-camera state is bounded: ≤ 32 tracks and a 10 s
  ring buffer.
- Events `precursor_*` go to the existing alert stream, with severity by stage, a clip
  with pre-roll (the existing recorder), and dedup per (camera, group) for 2 min.
- A per-camera on/off toggle defaults to on. Turning it off is a coverage reduction,
  so it needs owner approval.

### 3.6 Validation
- Unit tests per feature extractor and pattern on synthetic keypoint trajectories:
  approaching pair, shove impulse, fall, dispersal.
- Replay harness `scripts/evaluate_precursors.py` on user-supplied labeled clips.
  Reports lead time, precision, and recall per pattern.
- E2E: a scripted synthetic pose stream produces the stage progression of early
  warning → alert → critical, visible in the UI.
- Performance on CPU. Jetson numbers are marked pending.

## 4. Sequencing
1. Finish PR #2 follow-ups and the E2E verification of PR #2 (in progress).
2. PR #3 (face recognition), on a branch off PR #2:
   - models and engine;
   - enrollment jobs;
   - inference integration;
   - worker persistence;
   - governance;
   - UX;
   - tests;
   - Docker image verification;
   - E2E;
   - reviewer pass.
3. PR #4 (precursors), branched off PR #3, with the same steps. Version 3.0.0 lands in
   PR #4.

## 5. Open risks for the panel
- Dataset provenance of SFace training data (legal review recommended).
- OpenCV 4.6 on Jetson: verify that the 2022mar YuNet parses there. The fallback is pip
  opencv-headless in the Jetson venv, but GStreamer-enabled system cv2 must remain the
  capture library.
- CPU budget on Jetson Orin Nano with N cameras: face and pose stages must degrade
  gracefully under thermal throttle.
- "On by default" versus lawful-basis requirements: the jurisdiction gate design must
  not silently make the feature useless in the US default case, while still being
  lawful.
