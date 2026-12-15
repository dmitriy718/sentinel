# Early Warning: Physical Events — implementation plan (PR #6, release 3.0.0)

Source of truth: `2026-12-14-face-recognition-and-early-warning-design.md` §3 (panel-approved),
§H corrections, §I. This plan turns that spec into code, lists every deviation, and fixes
the contracts so backend, policy/API and frontend can be built in parallel.

> **Reading order:** §7 overrides §6 (final contracts, revision 3), which overrides §5, which overrides §0–§4.
> Stale contract text in §1.4, §2.1, §2.2, §2.4 and §2.5 is superseded; build against §6.

Branch: `feat/early-warning` stacked on `feat/face-recognition` (PR #5). Not merged.

## 0. Deviations from the approved spec (panel must rule on these)

| # | Spec said | Plan does | Why |
|---|---|---|---|
| D1 | onnxruntime (CPU or GPU) | **CUDA EP only**; the stage refuses to start if `CUDAExecutionProvider` is not the active provider (same check as the faces engine). | Product owner rule: inference never runs on CPU. |
| D2 | "Pin the COCO-only checkpoint if available" | **RTMPose-t body7** (`rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504`, zip sha256 `937003a7…05cb`, `end2end.onnx` sha256 `a6c2f6a3…a70f`). OpenMMLab publishes no COCO-only ONNX for RTMPose-t (aic-coco and coco variants return 404 as ONNX; the .pth variants are AIC-pretrained anyway). Code is Apache-2.0; body7 training data includes datasets with research-only terms (AIC, Halpe, PoseTrack18…). | Provenance recorded in the manifest and the legal-signoff release gate (`docs/legal/MODEL_PROVENANCE.md`), as §H requires. |
| D3 | — | Weight provenance is a **release gate** (documented, listed in release notes as owner action), not a runtime gate. Runtime stays default-on per §3.4. | Matches how SFace provenance was handled in PR #5. |
| D4 | Crowd convergence/dispersal via optical-flow divergence | **Track-field divergence** (divergence of tracked-person velocity vectors around the group centroid, ≥ 6 people). | Dense optical flow would be CPU image processing on every frame; track velocities already exist and are GPU-derived. Still opt-in per camera with the venue flag. |
| D5 | Golden test "against rtmlib output on a fixture" | Golden fixture generated **once** on homeserv with rtmlib (CUDA EP) on a synthetic person image; committed as JSON (keypoints only, no image of a real person — the synthetic image is committed). Test marked `real_model`, runs on the GPU host with `--noconftest`; CI runs the pure-numpy SimCC/affine unit tests. | CI has no GPU; real-model tests already follow this pattern. |
| D6 | Tracker upgrade "ByteTrack-style" | Own implementation (`sentinel/inference/bytetrack.py`): constant-velocity Kalman in xyah with dt from capture timestamps, two-stage association (high/low score), per class, IoU cost; exact Hungarian (numpy Munkres) per connected component of IoU>0, deterministic greedy fallback above 64 boxes (traced). No scipy. Same public interface as `CentroidTracker` (`tracks`, `update`, `current`, `last_update`, `Track` fields) so the rest of the pipeline is unchanged. | Avoid new deps in the inference lock; numpy only. |

## 1. Architecture

```
capture → YOLO (GPU) → ByteTrack → [existing rules/alerts, faces stage]
                                  → PatternStage (in the inference runtime, shared, like LiveFaceStage)
                                       ├─ InteractionGate (boxes only, every frame, cheap)
                                       ├─ BurstScheduler (global pose budget, per-camera 10–15 fps)
                                       ├─ PoseEngine RTMPose-t (ORT CUDA EP, batched crops)
                                       ├─ KeypointHistory (per track, 1.5 s ring, capture timestamps)
                                       ├─ FeatureExtractor (allowlisted scalars only)
                                       ├─ PatternScorers (LR + priors, min fps, stage mapping)
                                       └─ outputs: trace stage "pattern", live packet "pt" layer,
                                                   event envelope → sentinel:alerts (signed, like faces)
alert_worker → PatternEvent row (+ Alert row unless timeline-only/shadow) → API → UI
```

* Lives in `sentinel/patterns/`: `manifest.py`, `pose.py`, `gate.py`, `burst.py`, `history.py`,
  `features.py`, `scoring.py`, `catalog.py` (pattern definitions, defaults, severities, SOP
  defaults), `policy.py` (jurisdiction/audience/venue gating → effective per-pattern state),
  `stage.py`, `messages.py` (event envelope), `persist.py` (worker side), `calibration.py`,
  `sampling.py`.
* Tracker: `sentinel/inference/bytetrack.py`; pipeline switches to it (`CentroidTracker` stays
  for tests/back-compat, unused by the pipeline).

### 1.1 Gate and burst sampling
* Gate (every inference frame, boxes only): person pairs whose foot-point distance /
  mean box height < 1.2 **or** closing speed (normalized by box height, from capture
  timestamps) > 1.5 h/s while distance < 2.5; person + `knife`/`scissors`/`baseball bat`
  box overlapping the person box expanded by 20 %; any person whose box aspect (w/h)
  jumps > 0.6 within 1 s (person-down candidate); ≥ 6 people for crowd (opt-in only).
* Groups = connected components of the proximity graph.
* BurstScheduler: global budget `patterns.pose_budget_per_s` (default 120 crops/s on an
  8 GB RTX-class GPU), per-camera cap 15 fps, burst lasts while the gate holds + 2 s.
  Fair share across cameras; if the budget cannot give a camera ≥ the pattern's minimum
  effective fps, that pattern reports `inactive_low_fps` for that camera (trace + status).
* Effective fps is measured from capture timestamps of posed frames (not wall clock).

### 1.2 Pose
* Top-down affine crop, bbox scale 1.25, fixed aspect 192:256, RGB, mean/std per §H;
  batch all crops of a frame into one ORT run (dynamic batch if the ONNX allows, else
  loop); SimCC decode: split ratio 2.0, argmax/2, confidence = min(max_x, max_y),
  keypoints with conf < 0.3 are masked; inverse affine to frame pixels.
* Provider check: raise `PoseEngineError` unless `CUDAExecutionProvider` is first and
  active; reuse `faces.engine` DLL preload helper.

### 1.3 Features (allowlist enforced by test)
Per track window (0.5–1.0 s) normalized by torso length (shoulder-mid to hip-mid; fallback
shoulder width × 1.6; fallback box height × 0.3), distances between foot points:
`approach_speed`, `min_distance`, `wrist_peak_speed`, `wrist_peak_accel`,
`limb_energy_asymmetry`, `reaction_impulse` (other person's torso displacement within
300 ms after contact), `alternation_count`, `overlap_low_velocity_s` (embrace, negative),
`hip_descent_speed`, `post_fall_stillness_s`, `aspect_change`, `raised_arm`,
`object_wrist_distance`, `group_size`, `track_divergence`, `dwell_s`, `motion_zscore`
(per-camera hourly baseline), `facing_valid` (bool; false for degenerate geometry).
Nothing else may reach the scorer: no track ids, no identity, no appearance, no
embeddings, no crops. `FEATURE_ALLOWLIST` is a frozenset; the scorer raises on unknown
keys and a test asserts the face/identity modules are never imported by `sentinel.patterns`
scoring code.

### 1.4 Patterns, scoring and stages
| key | min fps | default | stage on fire | notes |
|---|---|---|---|---|
| `rapid_approach` | 8 | on | `early_warning` — timeline only, no notification until site calibrated | |
| `contact_impulse` | 12 | on | `alert` (verify) | requires reaction impulse or asymmetry; embrace suppresses |
| `multi_person_rapid_movement` | 12 | on | `critical` (verify) | ≥ 2 people, repeated alternation, sustained > 1.5 s |
| `person_down` | 6 | on | `welfare` playbook | fall dynamics + stillness + aspect; exclusion zones |
| `weapon_near_hand` | 6 | on | `alert`; `critical` only if raised arm + proximity in same group within 3 s | |
| `crowd_convergence` | 4 | opt-in per camera with venue flag | `alert` | D4 |
| `extended_dwell` | 1 | off; owner-configured zones only | `info` (digest only, never fused/escalated) | |

* Score = σ(w·x + b) with documented priors in `catalog.py` (hand-set, documented rationale,
  labeled **uncalibrated**). Fire when score ≥ threshold(sensitivity) for ≥ k consecutive
  posed frames. Cool-down per camera+pattern (30 s) to avoid floods.
* Contributing signals = top 3 |w_i·x_i| terms, sent as names + coarse level
  (low/medium/high), never raw percentages.
* Zone/schedule exclusions (gym, dance floor, playground, benches/beds for person_down)
  reuse the existing zone model with new zone types `pattern_exclusion` +
  `pattern_exclusion_patterns` list.
* Motion baseline: per camera, per hour-of-week, running mean/var of group motion energy
  (scalars, in Redis), used for `motion_zscore`.

### 1.5 Policy / defaults (per camera, evaluated server-side; enforced in stage via settings push)
* Default on for US sites unless `site_type` is workplace-like **and** camera audience is
  `employee_only` in a state with an employee-monitoring notice law → off until notice
  acknowledged (reuse `NOTICE_EMPLOYEE_MONITORING`).
* EU/EEA/UK + site_type workplace or education → confrontation patterns
  (`rapid_approach`, `contact_impulse`, `multi_person_rapid_movement`) **disabled and not
  enable-able**; `person_down`, `weapon_near_hand` remain; notice kit gets Art. 50-style text.
* Turning off a camera/pattern or lowering sensitivity: immediate, audited, owner notified.
  Turning on/raising: owner/admin, audited (no dual control; it is not a footage change).
* Shadow mode per camera: scored and logged as PatternEvent with `shadow=true`, no Alert row,
  no notification.
* Refit approval and rollback: owner only (admins may propose). Not dual control (no footage
  change); audited.

## 2. Contracts (fixed so the three workstreams can run in parallel)

### 2.1 Event envelope (inference → `sentinel:alerts`, `type: "pattern"`)
```json
{"type":"pattern","v":1,"tenant_id":1,"camera_id":1,"pattern":"contact_impulse",
 "stage":"alert","score":0.81,"threshold":0.7,"calibrated":false,"shadow":false,
 "signals":[{"name":"reaction_impulse","level":"high"},...],
 "features":{"reaction_impulse":2.1,...},          // allowlisted scalars only
 "group_size":2,"effective_fps":12.4,"model":"rtmpose-t-body7@a6c2f6a3",
 "scorer_version":"priors-2026-12-15","capture_ts":1797...,"seq":123,
 "bbox":[x1,y1,x2,y2],                             // union box of the group, pixels
 "ts":"2026-12-15T...Z","nonce":"...","sig":"..."}  // HMAC like faces messages
```
Worker verifies signature + replay window (reuse `faces.messages` primitives), writes
`PatternEvent`, creates an `Alert` (`alert_type="pattern:<key>"`, severity from stage) unless
`stage=="early_warning"` and the site is uncalibrated, or `shadow`, or `stage=="info"`;
clip recording uses the existing alert clip path (precursor clips follow standard retention).

### 2.2 Live packet layer (perception packet gains optional `pt`)
```json
"pt": {"risk": 0.0-1.0 (scene max uncalibrated score, rendered as a meter, no %),
       "stage": "none|early_warning|alert|critical|welfare",
       "groups":[{"b":[x1,y1,x2,y2],"pattern":"rapid_approach","level":"medium"}],
       "sk":[{"id":12,"k":[[x,y,c],...17]}],   // pixels, c quantized 0-9; only posed tracks
       "inactive":["contact_impulse"]}          // low fps
```
`sk` carries track ids only for overlay alignment with boxes in the same packet; never
persisted; omitted when the viewer is not owner/admin? → **No: skeletons are not identity;
visible to every viewer allowed to watch live.** Packet budget: skeletons dropped first if
the packet exceeds `MAX_PACKET_BYTES`.

### 2.3 Trace
Stage `"pattern"`: gate open/close, burst start/stop with fps, per-pattern score crossings,
`inactive_low_fps`, events fired. Throttled. No banned words (thinking/intent/mind).

### 2.4 Database (migration 013, additive)
* `pattern_camera_settings` (camera_id PK/FK, tenant_id, enabled, shadow, sensitivity
  `low|standard|high`, patterns_json {key: bool}, venue_crowd bool, notice_ack_at,
  updated_by, updated_at).
* `pattern_site_settings` (site_id PK, tenant_id, sampling_opt_in bool, sop_json
  {early_warning|alert|critical|welfare: text}, calibrated_at, active_calibration_id).
* `pattern_events` (id, tenant_id, camera_id, alert_id nullable, pattern, stage, score,
  threshold, calibrated, shadow, signals_json, features_json, group_size, effective_fps,
  model, scorer_version, created_at). Indexed (tenant_id, camera_id, created_at).
* `pattern_feedback` (id, tenant_id, event_id FK, label `true_escalated|true_resolved|
  false_benign|unsure`, reason_code, reviewer_role, user_id, created_at; unique(event_id,
  user_id)).
* `pattern_feature_samples` (id, tenant_id, camera_id, pattern, features_json, created_at)
  — opt-in, derived scalars only, purged after 30 days or refit (retention job).
* `pattern_calibrations` (id, tenant_id, site_id, pattern, weights_json, bias, n_pos, n_neg,
  status `proposed|active|rolled_back|rejected`, proposed_by, approved_by, created_at,
  activated_at).

### 2.5 API (`/api/patterns`, tenant-scoped on every query — the PR #1 lesson)
* `GET /status` — per camera effective state (policy-resolved), per-pattern state incl.
  `disabled_by_policy` reason, `inactive_low_fps`, model/provider health.
* `GET/PUT /cameras/{id}/settings` — owner/admin; downgrades immediate + audit + owner
  notification; upgrades validated against policy (403 with reason when policy forbids).
* `GET /events` (filters camera, pattern, stage, since; viewers see non-shadow only),
  `GET /events/{id}`.
* `POST /events/{id}/feedback` — operator+; weight by role in calibration.
* `GET/PUT /sites/{id}/sop`, `GET/PUT /sites/{id}/sampling` (EU/UK requires DPIA attest).
* `GET /calibration` — per camera precision, false alerts / camera-day, N, last refit.
* `POST /calibration/propose` (admin/owner; min N = 30 labeled per pattern per site,
  ≥ 10 positives), `POST /calibration/{id}/approve` (owner), `POST /calibration/{id}/rollback`
  (owner). "≈x% of similar alerts were confirmed" only when an active calibration exists,
  with N and date.
* Fairness: `GET /calibration` includes per-camera alert-rate deviation flag (z > 2 vs site
  mean) and a "noisy camera" suggestion (precision < 30 % over 7 days, N ≥ 10).

### 2.6 Frontend
* AI Vision: `pattern` overlay layer — skeleton glyphs (bones drawn from `sk`, fading),
  group halo boxes colored by stage, a scene **risk meter** (bar, no %), stage chip, and
  "inactive (insufficient frame rate)" badges; HUD toggle "Patterns". Trace panel shows
  stage `pattern`.
* Early Warning page (`/early-warning`): events list with stage, signals, SOP card for the
  stage, "watch live" link, feedback buttons + reason; camera settings panel (enable,
  shadow, sensitivity, per-pattern toggles with policy reasons, venue flag); SOP editor;
  calibration panel; sampling opt-in. Alerts list renders `pattern:*` alerts with SOP.
* Copy rules: "uncalibrated score", observable-event language only, no "intent",
  "aggression", "thinking", "mind"; welfare framing for person down.

## 3. Tests
* Unit (CI, no GPU): SimCC decode + affine round trip; provider refusal (CPU-only session
  raises); ByteTrack ID-switch scenarios (crossing, occlusion 10 frames, low-score
  recovery); gate; burst budget fairness + `inactive_low_fps`; feature extraction on
  **synthetic keypoint trajectories** for every pattern + discriminators (hug → no contact
  alert, high-five/dance alternation in exclusion zone → none, sitting down slowly → no
  person_down, fall → welfare); feature allowlist + no identity imports; scorer stage
  mapping + cooldown; policy matrix (US/EU workplace/education/employee_only notice);
  envelope signature + replay; worker persistence (alert vs timeline-only vs shadow);
  API tenant isolation (cross-tenant camera/event/calibration → 404) and role checks;
  downgrade audit + notification; calibration min-N, approve, rollback; sampling retention
  purge; frontend Vitest for overlay layer, page, settings, feedback.
* `real_model` (GPU host): RTMPose golden within 2 px vs rtmlib; CUDA EP active;
  throughput at budget.
* E2E on homeserv: stack up with the Brio camera; skeletons visible in AI Vision when two
  people are close (owner can stage); synthetic-trajectory injection through the real
  stage → envelope → worker → API → UI; negative soak (normal scene for ≥ 1 h → 0 alerts).
* No accuracy or lead-time claims anywhere; release notes list the staged consented
  dataset + ≥ 100 camera-hour negative soak as owner prerequisites.

## 4. Release
* Version 3.0.0 (`sentinel/version.py`, frontend package, Helm/compose labels if present),
  CHANGELOG 3.0.0 covering PR #3–#6, release notes, `docs/EARLY_WARNING.md`,
  `docs/legal/DPIA_EARLY_WARNING_TEMPLATE.md`, model provenance doc update, capability
  matrix entry (without touching the user's stashed edits — new section appended in the
  branch only if the file is not in the stash; otherwise documented in EARLY_WARNING.md).

---

## 5. Revision 2: panel round 1 conditions (all five: APPROVE WITH CONDITIONS)

Deviations D1–D6 accepted by all panelists with the conditions folded in below. Where this
section conflicts with §0–§4, **this section wins**.

### R1. Runtime (SRE 1–11, CV 1–2, 7)
* **Pose off the main loop:** one pose worker thread, queue of ≤ 2 batches, drop-oldest
  (`crops_dropped{queue}`), crops copied. Results tagged `seq`/`capture_ts`; results older
  than 500 ms are discarded (never drawn on later frames).
* **ORT session:** via `faces.engine.create_cuda_session` (CPU fallback disabled, provider
  asserted), `gpu_mem_limit=512 MiB`, `arena_extend_strategy=kSameAsRequested`, fixed batch
  buckets 1/2/4/8/16 with padding (model has a dynamic `batch` axis). At load: sha256 vs
  manifest and output shapes (N,17,384)/(N,17,512); mismatch → stage refuses ("not running:
  <reason>"), YOLO and faces unaffected.
* **Circuit breaker:** 5 errors in 60 s → stage off, back-off 30 s → 10 min; state in status
  and trace.
* **Burst vs divisor/thermal:** per-camera divisor; a camera in a burst bypasses the global
  divisor within the global budget (its extra YOLO frames count against the budget). Bursts
  are disabled at `throttle`/`pause`; patterns then report `inactive_low_fps` reason
  `thermal`. Effective fps = median interval of posed capture timestamps + max-gap rule.
* **Budget default** derived from a measured run on homeserv (peak VRAM, loop p95 at 1/2
  cameras with faces + pose); recorded in docs. Until measured: 60 crops/s.
* **Detector threshold:** YOLO runs at conf 0.1; all boxes go to the tracker; boxes are
  re-filtered at `confidence_threshold` before rules, counting, alerts and the faces stage.
  New tracks start only at ≥ `confidence_threshold` (default 0.5, so counts are unchanged);
  tentative tracks need 2 hits before `current()`. Regression tests prove existing alerts,
  counts, line-crossing and dwell outputs are unchanged on crossing/occlusion scenarios.
* **Tracker time:** `update(..., capture_ts)` stores `capture_timestamps`; `last_seen` stays
  monotonic; Kalman F/Q from dt (per-second velocities); `max_disappeared` in seconds.
  Property test vs brute force n ≤ 7; CI benchmark p95 < 2 ms at 40 tracks.
* **Rollback switches:** `inference.tracker: bytetrack|centroid` (default bytetrack) and
  `patterns.enabled` (config kill switch, no DB change). Documented in 3.0.0 upgrade and
  rollback notes with "back up before upgrading" (migration 013).
* **Observability:** inference metrics hash gains pose_ms p50/p95, crops posed/s, crops
  dropped by reason (budget/queue/thermal/error), cameras in burst, inactive_low_fps count,
  pattern events/min, suppressed-by-cooldown count, main-loop cycle p95. `/api/patterns/status`
  shows provider, model hash, **provenance: pending_signoff**, breaker state, redacted
  last_error.
* **Redis:** pattern events use a spool + drain path like alerts (survive outages). Motion
  baseline in memory, flushed every 60 s to the main Redis. Settings reconcile failure keeps
  last-known state; cold start with no settings = **off** (fail closed).
* **Packets:** integer pixel keypoints, ≤ 4 skeletons (largest groups first), then drop all
  skeletons before exceeding `MAX_PACKET_BYTES`; confidence clipped to [0,1] then quantized 0–9.

### R2. Transport and worker (AppSec 1, 2, 4, 5)
* Dedicated stream **`sentinel:patterns`**, HKDF purpose key **`pattern-event-v1`**, envelope
  via `faces.messages` primitives (`msg_id` 32 hex, 30 s freshness, replay store,
  `allowed_types={"pattern"}`). Nothing goes on `sentinel:alerts`.
* Payload carries **no tenant_id**; the worker derives the tenant from the camera row
  (deleted camera → drop). Pydantic model `extra="forbid"`: pattern ∈ catalog; stage must
  equal the catalog mapping; worker computes severity; score/threshold ∈ [0,1]; features
  finite floats with allowlisted keys; signals ≤ 3; bbox clamped and **never persisted**.
* Idempotency: `pattern_events.source_msg_id` UNIQUE; alert creation keyed by it.
* Defence in depth: worker re-evaluates policy and drops events for disabled patterns.

### R3. Privacy (Privacy 1–10)
* **No track ids anywhere in the pattern layer**: `pt.sk` and `pt.groups` are aligned by box
  coordinates and a per-packet index; trace entries of stage `pattern` carry no `track=`;
  `sentinel.patterns` never reads `faces:resolved:*` or any face/identity module (import
  test). The frontend never renders identity labels inside pattern halos, on event cards or
  in notifications; "search faces in clip" is blocked for `pattern:*` alert clips. Test:
  pattern events/alerts/notifications contain no face or identity references.
* **Jurisdiction policy (fail closed):**
  * EU/EEA/UK: workplace = `site_type == office` **or** camera audience `employee_only`;
    education = `site_type == k12_school`; `site_type` null/`other` → treated as restricted.
    Restricted → confrontation patterns (`rapid_approach`, `contact_impulse`,
    `multi_person_rapid_movement`) disabled and **not enable-able** (API 403 + reason).
    Others default **off** in EU/EEA/UK (owner opt-in) with the Art. 50-style notice kit text.
  * US: default **on** except `site_type == office` (default off, owner may enable);
    `audience == employee_only` in a state on the cited employee-monitoring-notice list
    (NY Civ. Rights Law §52-c, CT Gen. Stat. §31-48d, DE Code tit. 19 §705; marked "verify
    with counsel") → off and not enable-able until notice acknowledged (audited record with
    user + notice version).
  * Any other country, unknown site/location, missing settings push, or cross-tenant site →
    **off**.
* **DPIA:** EU/EEA/UK sampling opt-in requires an uploaded DPIA document (stored with sha256,
  uploader, date; audited); the opt-in is reflected in the generated policy text.
* **Retention:** `pattern_events` follow standard alert retention; shadow and timeline-only
  events 30 days; feedback deleted with its event; samples ≤ 30 days and purged when a
  refit is activated. All in the retention job, tested.
* **Copy:** the meter is "**event score (uncalibrated)**", shown only while the gate is open
  and only at/above the early-warning threshold; "knife-like object near hand", never
  "weapon detected"; plain-language signal labels. Banned-word test over UI copy, trace,
  notifications and release notes: thinking, intent, mind, violent, violence, threat,
  suspect, attack, assault, aggressive, aggression.
* Allowlist tests cover scorer inputs, envelope features and persisted `features_json`.
* Feedback reason codes are a fixed enum; **no free text**.
* `docs/legal/MODEL_PROVENANCE.md` (new) lists every body7 dataset with licence/commercial
  terms, full sha256 values, and the fallback if counsel rejects body7 (in-house export of a
  COCO-only checkpoint or retraining). 3.0.0 tag is gated on recorded SFace + RTMPose sign-off
  in the release checklist; `/status` shows provenance pending until then.

### R4. Operator workflow (SecOps 1–13)
* **Stage → severity:** critical→critical, alert→high, welfare→high (immediate),
  early_warning→low (timeline only until that pattern is calibrated), info→info; test that
  every stage maps to a dispatcher severity.
* **Shadow and timeline-only events are reviewable:** they get a clip (same recorder,
  standard alert retention / 30 days for shadow) linked from the event; owner/admin can
  view and label shadow events; viewers never see shadow (list and detail 404).
* **SOPs:** defaults in `catalog.py` (early warning: watch live 30–60 s; alert: on-site staff
  observe and de-escalate; critical: follow the site emergency procedure after live
  confirmation; welfare: check on the person, call medical help if needed). Non-editable
  footer: "No action is taken against an individual on this alert alone." SOP edits are
  versioned and audited; each event records the SOP version shown. Max 2 KB per stage,
  plain text, escaped (XSS test).
* **Cooldown/dedupe:** configurable cooldown (default 30 s); escalation always bypasses it;
  events from the same camera and overlapping group box within the window update one Alert
  (stage upgrade + counter). Shadow events ≤ 60 per camera-hour.
* **Calibration** is per pattern; invalidated when `model` or `scorer_version` changes.
* **Weapon-like:** classes knife (on), scissors (off), baseball bat (off) as per-camera
  toggles; own detector threshold 0.25 and seen in 2 of 3 frames; critical only with raised
  arm + proximity corroboration within 3 s.
* **Welfare:** distinct non-red style/icon, excluded from threat counts and fairness stats,
  own reason codes (person_ok, assistance_given, exclusion_zone_missed).
* **Reason codes:** play, hug, sport, staff, dance, other (+ welfare codes). Conflicts:
  owner beats admin; ties → unsure.
* `extended_dwell`: events list only, never notifies (no digest exists).
* First enable suggests a 7-day shadow pilot (default stays on).
* Owner notified on **every** settings change, upgrades included. Turning shadow **on**
  counts as a downgrade (immediate + notify).
* Smoke-test soak results never appear as efficacy evidence.

### R5. Roles (AppSec 3, 9–11)
* Roles are owner/admin/viewer. Settings, SOP, feedback: owner or admin. Calibration
  propose: owner/admin; **approve/rollback: strict `require_tenant_owner`** (admin
  rejected), proposer ≠ approver. Feedback weights: owner 1.0, admin 1.0 with owner-wins
  conflict rule.
* Audit entry for every write (settings incl. shadow, notice ack, SOP, sampling, DPIA upload,
  feedback, calibration propose/approve/reject/rollback, sample purge); test per endpoint.
* Min N counts **distinct events**.

### R6. CV math (CV 4–14)
* KeypointHistory resets on a gap > 200 ms or a Kalman Mahalanobis gate violation; features
  need a continuous window or the pair abstains; ID-swap-during-contact test.
* One-Euro smoothing (documented parameters) before differentiation; `contact_impulse` and
  `multi_person_rapid_movement` minimum 12 fps; persistence defined in ms (≥ 300 ms).
* Scorer standardizes with prior (μ, σ) in `catalog.py`; signals = top |wᵢ(xᵢ−μᵢ)/σᵢ|.
  Refit: N ≥ 30 distinct events with ≥ 10 positives → bias + global scale only (Platt);
  ≥ 100 positives and ≥ 300 negatives → full refit with λ‖w−w₀‖² (numpy IRLS). Unsure
  excluded. Docs: alert-only feedback calibrates precision, not recall; sampled windows are
  presumed negatives and need the sampling opt-in.
* Person down: normalize hip descent by the median box height over the prior 1 s; ignore
  aspect jumps when the box touches the frame edge or another box.
* Motion baseline: hour-of-week bins need ≥ 30 samples, else hour-of-day, else global; z
  clipped ±5; alert windows excluded from updates.
* Fairness: Poisson rate test vs site rate, minimum 24 camera-hours exposure; noisy-camera
  suggestion when precision < 30 % over 7 days with N ≥ 10.
* Gate closing speed uses Kalman velocities. Crowd divergence needs ≥ 6 tracks ≥ 1 s old
  with Kalman velocities, else inactive; inactive when track churn is high; label
  "convergence/dispersal (tracked people)"; no mention of optical flow.

### R7. Golden test (D5 conditions)
* Regenerated with an **explicitly RGB** image into rtmlib on homeserv (CUDA EP), versions
  recorded (rtmlib, ORT 1.32.0, RTX 5060 Laptop GPU, driver 595.99.02). BGR input gives a
  measurably different result (0.37–0.44 px mean), asserted.
* Committed: generator script, synthetic images (AI-generated, no real person; provenance
  recorded), `golden.json`, and raw SimCC outputs + affine params (`golden_simcc.npz`) so CI
  checks decode + inverse affine exactly without a GPU. The GPU test compares keypoints with
  conf ≥ 0.3 in both outputs (≥ 12 per person) within 2 px and **fails, not skips**, when the
  model, fixture or GPU is missing (release run).
* Coverage ≥ 85 % on `sentinel/patterns/*` and `bytetrack.py`; `--strict-markers`;
  accessibility tests on the meter, stage chip and feedback (stage not by colour alone,
  keyboard operable); forged/stale stream message rejected; `inactive_low_fps` never emits
  events.

---

## 6. Revision 3 and FINAL contracts (panel round 2 conditions)

### F1. Transport, spool, idempotency (SRE B1, AppSec 1–2)
* The stage creates the event with `msg_id` (32 hex) and `capture_ts`. The **unsigned**
  payload is published or, on Redis failure, spooled (`logs/pattern-spool/camera-N.jsonl`,
  bounded 10 000 lines, overflow counted). Signing happens at publish/drain time with a fresh
  `ts`; `msg_id` is reused.
* Stream `sentinel:patterns`, purpose key `pattern-event-v1`, `open_envelope(...,
  allowed_types={"pattern"}, replay_store=None)`. Replay/idempotency guard is
  `INSERT … ON CONFLICT (source_msg_id) DO NOTHING`, then XACK. `capture_ts` accepted up to
  15 min old; events older than 30 s are stored `delayed=true` and never notify as
  `early_warning` (alerts/critical/welfare still notify, labelled delayed).
* Tests: outage > 60 s then drain → exactly one row; 5-minute outage replay; kill between
  insert and XACK → reclaim → still one row; forged/stale signature rejected; payload
  tenant field rejected by `extra="forbid"`.

### F2. Runtime controls (SRE M1–M3, CV 3, 5)
* There is **no frame divisor** in the inference runtime; remove all divisor wording. The
  pattern stage polls `sentinel:control:throttle` (main Redis) every 5 s; `throttle`/`pause`
  → no bursts, patterns report `inactive_low_fps` reason `thermal`. Missing key or Redis
  error → keep last state for 30 s, then assume normal. Test.
* Budgets: `patterns.pose_budget_per_s` (crops/s, default 60 until measured) **and**
  `patterns.max_burst_cameras` (default 1 until measured). If main-loop p95 exceeds
  `patterns.loop_p95_target_ms` (default 120 ms), bursts are shed first.
* `faces.engine.create_cuda_session(model_path, *, device_id, provider_options=None)`;
  faces defaults unchanged (regression test). Pose passes `gpu_mem_limit=512 MiB`,
  `arena_extend_strategy=kSameAsRequested`. Frames with > 16 crops are chunked by 16.
* Effective fps counts queue drops and stale discards; max-gap = 200 ms = history reset
  threshold. A pattern whose window has a gap > 200 ms abstains; if abstentions exceed 50 %
  over 10 s it reports `inactive_low_fps`. Test.

### F3. Boxes and thresholds (AppSec 6, CV 4, SecOps minor)
* YOLO at conf 0.1 → all boxes to ByteTrack. **Rules, alerts, counting, faces stage,
  perception packet boxes and trace detections** use only detections with score ≥
  `confidence_threshold` in the current frame (per detection). The pattern stage uses every
  **confirmed** track. The weapon-like threshold (0.25, 2 of 3 frames) applies to the raw
  conf-0.1 boxes, only inside the pattern stage.
* Regression: identical rule/alert/count/line/dwell outputs on simple scenarios; occlusion
  differences documented in the CHANGELOG.

### F4. person_down (CV 2)
* Descent from box + Kalman data every frame (box-top and centre descent ÷ median box height
  over the prior 1 s), so it is measured before the gate opens. Keypoints only confirm "down
  and still". The person_down burst continues until the candidate resolves (cap 10 s, ≥ 6
  fps). Stillness is a running scalar, not the ring buffer.

### F5. Golden test (CV 1, AppSec 7)
* Committed fixture includes rtmlib's full normalized input tensor (pose_a, HWC float32)
  and warp matrices for every box. CI checks our crop + RGB + mean/std against it (max abs
  ≤ 1e-3) and decode/inverse affine against rtmlib keypoints. GPU test: mean ≤ 0.1 px,
  max ≤ 0.5 px (2 px kept as sanity bound).
* CI runs `-m "not real_model"`. Release runs set `SENTINEL_REQUIRE_REAL_MODEL=1`, turning a
  missing model/fixture/GPU into a failure; `pytest.ini` marker text updated.

### F6. Clips, retention, identity isolation (SecOps 1–2, Privacy 1, 3, AppSec 5)
* Migration 013 adds `pattern_event_clips` (id, tenant_id, event_id FK, path, sha256,
  created_at). Shadow and timeline-only events record their clip there; events that have an
  Alert use the normal `alert_clips`. Shadow/timeline-only events **and their clips** are
  deleted at min(30 days, tenant retention) unless on legal hold; events with an Alert follow
  standard retention. Retention job + tests.
* Pattern alerts write `bbox=NULL`; the dedupe box lives only in worker memory (TTL =
  cooldown). `pattern:*` clips are excluded server-side from face search (403), ReID ingest
  and NL-search embedding. Tests for each.

### F7. Notifications and shadow overlay (SecOps 3–4, minors)
* Welfare and critical skip the hourly notification budget (dispatcher test). Escalation of
  an existing Alert re-notifies. Notification text uses display labels ("Knife-like object
  near hand", "Person down — welfare check", …); the banned-word rules apply to
  notifications.
* Live `pt` layer: for **viewers** on shadow cameras, no `stage`, `groups` or `risk`
  (skeletons only); for everyone, nothing for policy-disabled patterns. Test.

### F8. Roles and DPIA (AppSec 3–4, Privacy 2)
* Calibration approve/rollback: tenant owner; proposer ≠ approver unless the tenant has
  exactly one owner (then `self_approved=true`, audited).
* EU/EEA/UK: enabling **any** pattern on a camera, and sampling, require an uploaded DPIA.
  Upload: owner only, PDF by magic bytes, ≤ 10 MB, stored outside static roots under a random
  name, sha256 + uploader + date, audited; download owner/admin of that tenant only with
  `Content-Disposition: attachment` and `nosniff`; cross-tenant 404. Tests incl. oversize and
  wrong type.
* Employee-notice state list is config-driven (`patterns.employee_notice_states`, default
  CT, NY, DE, CA), each marked "verify with counsel" with the cite and a note on scope (NY
  §52-c / DE §705 are electronic-monitoring statutes; CT §31-48d covers video; CA via CCPA
  notice at collection). "Default on" always means "where policy allows".
* Banned-word test limits release-notes scanning to the Early Warning section; UI says
  "alert counts", not "threat counts".

### F9. FINAL schema (migration 013, additive)
* `pattern_camera_settings`: camera_id PK FK, tenant_id, enabled, shadow, sensitivity enum
  (low|standard|high), patterns_json (catalog keys → bool), weapon_classes_json
  ({knife: true, scissors: false, baseball_bat: false}), venue_crowd, notice_ack_at,
  notice_ack_user_id, notice_version, updated_by, updated_at.
* `pattern_site_settings`: site_id PK, tenant_id, sampling_opt_in, sop_json, sop_version
  (int), updated_by, updated_at.
* `pattern_dpia_documents`: id, tenant_id, site_id, path, sha256, size, uploaded_by,
  uploaded_at.
* `pattern_events`: id, tenant_id, camera_id, alert_id NULL, source_msg_id UNIQUE, pattern,
  stage, severity, score, threshold, calibrated, shadow, delayed, signals_json, features_json,
  group_size, effective_fps, model, scorer_version, sop_version, escalation_count,
  capture_ts, created_at. Index (tenant_id, camera_id, created_at). **No bbox, no track id.**
* `pattern_event_clips`: as F6.
* `pattern_feedback`: id, tenant_id, event_id FK (cascade), label enum
  (true_escalated|true_resolved|false_benign|unsure), reason_code enum (play|hug|sport|
  staff|dance|other|person_ok|assistance_given|exclusion_zone_missed), reviewer_role,
  user_id, created_at; UNIQUE(event_id, user_id). No free text.
* `pattern_feature_samples`: id, tenant_id, camera_id, pattern, features_json, created_at.
* `pattern_calibrations`: id, tenant_id, site_id, pattern, kind (platt|full), weights_json,
  bias, scale, n_events, n_pos, n_neg, model, scorer_version, status
  (proposed|active|rolled_back|rejected|stale), proposed_by, approved_by, self_approved,
  created_at, activated_at. "Calibrated" = an `active` row for (site, pattern) whose
  model/scorer_version match the running ones.

### F10. FINAL event envelope payload (`type:"pattern"`, inside the signed envelope)
`{v:1, msg_id, camera_id, pattern, stage, score, threshold, calibrated, shadow,
signals:[{name, level}] (≤3), features:{allowlisted: float}, group_size, effective_fps,
model, scorer_version, capture_ts, seq, dedupe_cell}` — no tenant_id, no bbox, no track ids.
Only `dedupe_cell` (the 4×4 grid cell index of the group centre) is sent; the worker keeps
recent (camera, pattern family, cell) entries in memory and treats the cell **and its 8
neighbours** as the same group within the cooldown. Nothing about it is persisted.

### F11. FINAL live layer `pt` (in the perception packet)
`{stage?, risk?, groups?:[{b:[x1,y1,x2,y2], pattern, level}], sk:[{b:[x1,y1,x2,y2],
k:[[x,y,c]×17]}] (≤4, ints, c 0–9), inactive:[pattern…]}` — `sk` is aligned by its box,
**no ids**. `risk` is labelled "event score (uncalibrated)" in the UI and sent only while the
gate is open and at/above the early-warning threshold. Viewer + shadow camera → no
stage/risk/groups.

### F12. FINAL API (`/api/patterns`, every query tenant-scoped)
* `GET /status`; `GET/PUT /cameras/{id}/settings`; `POST /cameras/{id}/notice-ack`;
  `GET /events` / `GET /events/{id}` (viewers: non-shadow only, 404 otherwise);
  `GET /events/{id}/clip`; `POST /events/{id}/feedback` (owner/admin);
  `GET/PUT /sites/{id}/sop`; `GET/PUT /sites/{id}/sampling`;
  `POST /sites/{id}/dpia` (owner), `GET /sites/{id}/dpia` (owner/admin);
  `GET /calibration`; `POST /calibration/propose` (owner/admin);
  `POST /calibration/{id}/approve|reject|rollback` (owner, F8 rule).

---

## 7. Revision 4 (panel round 3: SecOps and Privacy APPROVE; SRE, AppSec, CV one major each)

* **G1 (SRE major) freshness on reclaim:** the worker calls `open_envelope(...,
  max_age=900, replay_store=None)` for `pattern-event-v1`, matching the 15-minute
  `capture_ts` window; duplicates are blocked by `ON CONFLICT (source_msg_id)`. Tests:
  kill before insert → reclaim after 60 s → one row; worker down 5 min with Redis up → no
  loss. Spool entries older than 15 min are dropped at drain and counted; spool files are
  mode 0600 in a service-owned directory and purged after drain. `sentinel:patterns` has an
  approximate `MAXLEN` (100 000); stream length and pending count are in metrics.
* **G2 (AppSec major) one transaction:** the `pattern_events` row, the Alert upsert /
  escalation update and the notification outbox rows are written in **one DB transaction**;
  XACK only after commit; delivery stays in the existing outbox loop. Test: crash after the
  event insert but before the Alert insert (transaction rolled back) → reclaim → exactly one
  event, one Alert, one notification set. Envelope `msg_id` must equal payload `msg_id`.
* **G3 (CV major) per-pattern max-gap:** `max_gap = max(0.2 s, 2 / min_fps)`:
  contact_impulse and multi_person_rapid_movement 200 ms; rapid_approach 250 ms;
  person_down and weapon_near_hand 333 ms. History reset
  uses the same per-pattern max-gap. Box/Kalman-based patterns (crowd_convergence,
  extended_dwell, person_down descent) are exempt from the keypoint gap rule. Test: every
  pattern can be active at exactly its minimum fps with ±1 frame of jitter.
* **Minors accepted:**
  * Burst priority when `max_burst_cameras` is saturated: welfare/person_down and
    critical-capable candidates (multi-person, weapon-like) first, then contact, then
    approach; recorded in the trace. Loop-p95 shedding uses hysteresis (shed above target for
    10 s, restore below 80 % of target for 30 s).
  * Welfare/critical budget bypass has a safety cap of 10 notifications per camera-hour.
  * Legal hold: pattern events have no hold mechanism of their own; the clause is replaced by
    the existing footage legal hold (`footage` hold on clips, if present for the clip) —
    otherwise no exception. The implementation documents which applies.
  * Early-warning events start notifying at `low` severity once that pattern is calibrated
    for the site.
  * Role matrix (tested for every endpoint): status/events/event/clip — viewer+ (shadow →
    404 for viewers; clip follows event visibility); settings PUT, SOP PUT, sampling PUT,
    feedback, calibration propose — owner/admin; notice-ack, DPIA upload, calibration
    approve/reject/rollback — owner; DPIA download — owner/admin. Self-approved calibrations
    are shown in the calibration panel and `/status`.
  * Worker dedupe memory loss on restart can create one duplicate Alert; documented.
  * Docs: CCPA is a business-wide notice-at-collection duty (not a per-camera gate); DPIA
    template mentions works-council consultation (e.g. DE BetrVG §87) and that person_down
    may reveal health data (GDPR Art. 9); DPIA documents are deleted with the site/tenant;
    frontend test that keypoints are never persisted client-side; contact push-downs hidden
    by the occlusion rule are a documented known gap.

---

## 8. Panel round 4: unanimous APPROVE (SRE, AppSec, CV; SecOps and Privacy approved in round 3)

Implementation minors folded in:
* Stale (> 15 min) or badly signed pattern messages are XACKed, counted and logged, never
  left pending (test). Future-dated `ts` within 15 min is accepted (HMAC-protected,
  documented); `MAXLEN` trimming during a very long worker outage is a documented gap.
* On `ON CONFLICT (source_msg_id)` the worker skips Alert/notification work and XACKs. The
  in-memory dedupe entry is updated only after commit.
* `max_gap_s = max(0.2, 2 / min_fps) × 1.1` (capture jitter tolerance); jitter test includes
  a drop landing exactly on the boundary.
