# Early Warning: Physical Events — Technical, Operational & Governance Guide

**Early Warning: Physical Events** (`sentinel/patterns/`) analyses multi-person movement geometry and pose kinematics on local camera streams to surface observable physical events—such as a person falling to the floor, a rapid push, or a knife-like object near a wrist—for live human review.

---

## 1. Core Framing & Governance Rules

1. **Observable physical events only:** Every pattern measures visible body or bounding-box motion over a 0.5–1.0 s window. Scores belong strictly to a **scene group and time window**, never to an individual, track, or identity. No feature, model, UI element, trace message, or notification infers emotions, internal motives, or mental states.
2. **Copy & display discipline:**
   - All uncalibrated scores are displayed as **event score (uncalibrated)** on a bar meter (`0.0–1.0`) without percentage signs (`%`), visible only while the interaction gate is open and the score is at or above the early-warning threshold.
   - Contributing signals display at most the top 3 plain-language physical labels from `sentinel.patterns.catalog.SIGNAL_LABELS` with coarse levels (`low`, `medium`, `high`).
   - All operator-facing copy, UI labels, live trace lines, and notifications are validated against `sentinel.patterns.catalog.BANNED_WORDS` via `sentinel.patterns.notify.assert_clean`.
3. **Human-in-the-loop review:** Every event card and notification carries an editable site Standard Operating Procedure (SOP) followed by the fixed, non-editable disclaimer footer:
   > `No action is taken against an individual on this alert alone.`
4. **No audio capture:** Sentinel 3.0 Early Warning processes video frames only; no audio stream is ingested or analysed.
5. **Prohibited use:** Early Warning must never be used to measure employee productivity, work pace, break duration, or protected labor activity.

---

## 2. Pattern Catalog, Minimum FPS, Max-Gap Tolerance & Priors

`sentinel/patterns/catalog.py` (`SCORER_VERSION = "priors-2026-12-15"`, `MODEL_ID = "rtmpose-t-body7@a6c2f6a3"`) defines seven patterns. Each keypoint-based pattern requires a minimum effective pose frame rate (`min_fps`, measured from real `capture_ts` intervals of posed frames) and tolerates at most one dropped frame at `min_fps` plus 10% capture jitter:

$$\text{max\_gap\_s} = \max\!\left(0.2,\; \frac{2.0}{\text{min\_fps}}\right) \times 1.1$$

If a camera's pose rate drops below `min_fps`, or if more than 50% of scoring windows over 10 s abstain because of inter-frame gaps exceeding `max_gap_s`, the pattern transitions to `inactive_low_fps` and emits **zero events**.

### Complete Pattern Specification

| Pattern Key | Display Label | Stage on Fire | Dispatcher Severity | `min_fps` | `max_gap_s` | Base Threshold | Persistence | Default (Where Policy Allows) | Confrontation Group |
|---|---|---|---|---:|---:|---:|---:|---|---|
| `rapid_approach` | Close-proximity rapid approach | `early_warning` | `low` (timeline-only until site-calibrated) | `8` fps | `0.275 s` (`250 ms × 1.1`) | `0.70` | `300 ms` | On | Yes |
| `contact_impulse` | Contact impulse (push or strike) | `alert` | `high` | `12` fps | `0.220 s` (`200 ms × 1.1`) | `0.75` | `300 ms` | On | Yes |
| `multi_person_rapid_movement` | Multi-person rapid movement | `critical` | `critical` | `12` fps | `0.220 s` (`200 ms × 1.1`) | `0.80` | `1500 ms` | On | Yes |
| `person_down` | Person down — welfare check | `welfare` | `high` (welfare playbook) | `6` fps | `0.367 s` (`333 ms × 1.1`)\* | `0.70` | `300 ms` | On | No |
| `weapon_near_hand` | Knife-like object near hand | `alert` (`critical` if corroborated\*\*) | `high` (`critical` if corroborated) | `6` fps | `0.367 s` (`333 ms × 1.1`) | `0.65` | `300 ms` | On | No |
| `crowd_convergence` | Convergence/dispersal (tracked people) | `alert` | `high` | `4` fps | Exempt (box/Kalman) | `0.75` | `300 ms` | Opt-in (`venue_crowd`) | No |
| `extended_dwell` | Extended dwell (owner zones) | `info` | `info` (events list only; never notifies) | `1` fps | Exempt (box/Kalman) | `0.50` | `300 ms` | Off (owner `pattern_dwell` zones) | No |

*\*For `person_down`, bounding-box descent and aspect change are tracked on every inference frame before the pose burst opens; pose keypoints confirm horizontal torso tilt (`>= 50°` from vertical), and post-fall stillness uses a continuous running scalar.*
*\*\*`weapon_near_hand` escalates from `alert` to `critical` only when corroborated by `raised_arm` plus multi-person proximity in the same group within `3.0 s`.*

### Sensitivity Offsets & Documented Logistic Priors
Camera `sensitivity` (`low`, `standard`, `high`) shifts each pattern's `base_threshold` by `+0.10`, `0.00`, or `-0.10` (`SENSITIVITY_OFFSET`). Each feature $x_i$ is standardized against its documented prior mean $\mu_i$ and standard deviation $\sigma_i$ before applying prior weight $w_i$ and pattern intercept $b$:

$$z_{\text{prior}} = b + \sum_{i} w_i \left(\frac{x_i - \mu_i}{\sigma_i}\right), \qquad \text{score} = \frac{1}{1 + e^{-z_{\text{prior}}}}$$

| Pattern Key | Intercept $b$ | Standardized Feature Priors `feature: (weight w, mean μ, std σ)` |
|---|---:|---|
| `rapid_approach` | `-2.0` | `approach_speed: (+1.6, 0.4, 0.5)`, `min_distance: (-1.2, 1.5, 0.8)`, `motion_zscore: (+0.5, 0.0, 1.0)` |
| `contact_impulse` | `-2.5` | `wrist_peak_speed: (+1.2, 2.0, 1.5)`, `wrist_peak_accel: (+0.6, 20.0, 15.0)`, `reaction_impulse: (+1.5, 0.2, 0.4)`, `limb_energy_asymmetry: (+0.8, 0.3, 0.3)`, `overlap_low_velocity_s: (-1.5, 0.3, 0.6)`, `min_distance: (-0.8, 0.8, 0.5)` |
| `multi_person_rapid_movement` | `-3.0` | `alternation_count: (+1.4, 1.0, 1.5)`, `wrist_peak_speed: (+0.9, 2.0, 1.5)`, `reaction_impulse: (+1.0, 0.2, 0.4)`, `group_size: (+0.4, 2.0, 1.0)`, `overlap_low_velocity_s: (-1.5, 0.3, 0.6)`, `motion_zscore: (+0.7, 0.0, 1.0)` |
| `person_down` | `-2.5` | `hip_descent_speed: (+1.5, 0.3, 0.4)`, `post_fall_stillness_s: (+1.2, 1.0, 2.0)`, `aspect_change: (+1.0, 0.2, 0.3)` |
| `weapon_near_hand` | `-1.5` | `object_wrist_distance: (-1.8, 1.0, 0.8)`, `raised_arm: (+0.6, 0.2, 0.4)` |
| `crowd_convergence` | `-2.5` | `track_divergence: (+1.5, 0.0, 0.5)`, `group_size: (+0.6, 6.0, 3.0)`, `motion_zscore: (+0.8, 0.0, 1.0)` |
| `extended_dwell` | `-1.0` | `dwell_s: (+1.0, 300.0, 300.0)` |

Notice the negative prior weight (`-1.5`) on `overlap_low_velocity_s` in both `contact_impulse` and `multi_person_rapid_movement`: sustained low-velocity close contact (such as a hug or embrace) actively suppresses false alerts.

---

## 3. Technical Pipeline Architecture

```text
Capture → YOLO (conf ≥ 0.1) → ByteTrack (Kalman xyah + 2-stage Munkres)
   ├─ [score ≥ confidence_threshold (0.5)] → Existing Rules, Counting, Alerts & Faces
   └─ [confirmed tracks (≥ 2 hits)] → PatternStage
         ├─ InteractionGate (boxes & Kalman velocities, every frame)
         ├─ BurstScheduler (global crops/s budget, camera slots, thermal & loop-p95 shedding)
         ├─ PoseWorker Thread → RTMPose-t SimCC (ONNX Runtime CUDA EP only, batch buckets 1/2/4/8/16)
         ├─ KeypointHistory (One-Euro filter on capture_ts, per-pattern max_gap_s reset)
         ├─ FeatureExtractor (18-key FEATURE_ALLOWLIST, torso-normalized + hourly motion_zscore)
         ├─ PatternScorers & EventGate (standardized LR priors / site calibration + persistence)
         └─ Signed pattern-event-v1 envelope → sentinel:patterns (or 0600 disk spool) → alert_worker
```

### ByteTrack Multi-Object Association (`sentinel/inference/bytetrack.py`)
- YOLO runs with `inference.tracker_low_threshold = 0.1` so partially occluded detections reach ByteTrack's second association stage.
- ByteTrack maintains a constant-velocity Kalman filter in `(x, y, a, h)` coordinates with state transition $\Delta t$ computed from real frame `capture_ts`, associating high-score (`>= confidence_threshold`, default `0.5`) and low-score (`0.1..0.5`) boxes via exact NumPy Munkres assignment per IoU connected component (with deterministic greedy fallback above 64 boxes).
- **Zero drift on existing analytics:** Standard zone rules, people counting, line-crossing, face crop selection, and live perception boxes re-filter detections at `confidence_threshold`, preserving pre-3.0 counting behavior. `inference.tracker: centroid` remains available as an instant configuration rollback switch, alongside the `patterns.enabled: false` kill switch.

### InteractionGate (`sentinel/patterns/gate.py`)
Evaluated on every inference frame using bounding boxes and Kalman velocities only (zero pose GPU cost when idle). Opens when any of four conditions holds:
1. **Proximity / rapid closing:** Any pair of confirmed person tracks whose foot-point distance divided by mean box height is `< 1.2`, or whose closing speed exceeds `1.5` box-heights/s while distance is `< 2.5`. Connected components of the proximity graph form `Group`s.
2. **Object near person (`weapon`):** A person box expanded by `20%` overlaps a validated COCO object from the camera's enabled `weapon_classes` (`knife` on by default; `scissors` and `baseball_bat` off by default), where `WeaponValidator` requires raw detector confidence `>= 0.25` in **`>= 2` of the last `3` frames**.
3. **Fall candidate (`down`):** Box-top/center vertical descent divided by median box height over the prior 1 s exceeds `0.6 h/s`, or box aspect ratio (`w/h`) increases by `> 0.6` within 1 s while neither touching within `2 px` of the frame border nor overlapping another person's box. Once triggered, the gate holds the candidate open for up to `10.0 s` until resolved.
4. **Crowd (`crowd`):** At least `6` person tracks when `venue_crowd = True` on the camera.

### BurstScheduler (`sentinel/patterns/burst.py`)
- Allocates pose inference across cameras within `patterns.pose_budget_per_s` (default `60.0` crops/s token bucket) and `patterns.max_burst_cameras` (default `1` concurrent bursting camera, up to `patterns.burst_max_fps = 15.0` fps per camera), holding a burst for `2.0 s` after the gate closes.
- **Preemption priority (`BURST_PRIORITY`):** When `max_burst_cameras` is saturated, higher-priority candidates preempt lower-priority active cameras in strict order: `person_down (0) > multi_person_rapid_movement / weapon_near_hand (1) > contact_impulse (2) > rapid_approach (3) > crowd_convergence (4) > extended_dwell (5)`.
- **Thermal & main-loop protection:** Polls `sentinel:control:throttle` every 5 s; at `throttle` or `pause` thermal levels, bursts disable (`inactive_reason = "thermal"`). If main-loop p95 latency exceeds `patterns.loop_p95_target_ms` (`120 ms`) for `10 s`, bursts shed (`inactive_reason = "load"`) and restore only after p95 remains below `80%` (`96 ms`) for `30 s`.

### RTMPose-t SimCC on CUDA & Off-Loop Worker (`sentinel/patterns/pose.py`)
- **Preprocessing (`rtmlib`-exact):** Each person box is padded by `1.25×` at fixed `192:256` aspect, warped via 3-point affine transform (`cv2.warpAffine`) to `192×256`, converted to **RGB**, and normalized with ImageNet `mean = [123.675, 116.28, 103.53]` and `std = [58.395, 57.12, 57.375]`.
- **CUDA-only ORT session:** Created via `create_cuda_session` (`session.disable_cpu_ep_fallback=1`, `gpu_mem_limit = 512 MiB`, `arena_extend_strategy = kSameAsRequested`). At load, Sentinel verifies the code-pinned SHA-256 of `rtmpose-t_body7_end2end.onnx` (`a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f`) and probes SimCC output shapes `(N, 17, 384)` and `(N, 17, 512)`. Batch inputs pad to fixed buckets `(1, 2, 4, 8, 16)` (chunked by 16 above 16 crops).
- **SimCC decode:** Coordinate bins decode via `argmax / 2.0` (`simcc_split_ratio = 2.0`), keypoint confidence equals `min(max_x, max_y)`, keypoints with confidence `< 0.3` are masked (`NaN`), and inverse affine maps coordinates back to source frame pixels.
- **Fault isolation:** Pose runs on a single background worker thread (`queue <= 2` frame batches, drop-oldest; results older than `500 ms` discarded). A `CircuitBreaker` opens after `5` runtime errors within `60 s`, backing off exponentially from `30 s` up to `600 s` while YOLO and Face Recognition continue unaffected.

### One-Euro Keypoint Smoothing & Allowlisted Features (`smoothing.py`, `features.py`)
- Before computing velocities or accelerations, keypoint trajectories pass through a vectorized **One-Euro low-pass filter** driven by real `capture_ts` deltas:
  - `min_cutoff = 1.5 Hz` (suppresses `±1–2 px` stationary keypoint jitter),
  - `beta = 0.01` (raises cutoff by `1 Hz` per `100 px/s` so fast wrist movement experiences minimal lag),
  - `d_cutoff = 1.0 Hz` (derivative low-pass cutoff).
- `KeypointHistory` resets immediately whenever an inter-frame gap exceeds `max_gap_s` or ByteTrack flags a Kalman Mahalanobis gate violation, preventing ID-switch artifacts from fabricating velocity spikes.
- **18-feature allowlist (`FEATURE_ALLOWLIST`):** Distances and limb speeds normalize by person **torso length** (shoulder-midpoint to hip-midpoint; fallback `1.6 × shoulder_width`; fallback `0.3 × box_height`), with wrist speeds measured relative to the hip midpoint so normal walking does not register as arm movement:
  `approach_speed`, `min_distance`, `wrist_peak_speed`, `wrist_peak_accel`, `limb_energy_asymmetry`, `reaction_impulse`, `alternation_count`, `overlap_low_velocity_s`, `hip_descent_speed`, `post_fall_stillness_s`, `aspect_change`, `raised_arm`, `object_wrist_distance`, `group_size`, `track_divergence`, `dwell_s`, `motion_zscore`, `facing_valid`.
- Any unknown or non-finite feature key raises `ValueError` in the extractor, envelope validator, and database persister.
- **Zone exclusions & hourly motion baseline:** `pattern_exclusion` polygons (configurable per pattern or all patterns—for example gyms, playgrounds, dance floors, benches, or beds) suppress events inside matching regions. `MotionBaseline` maintains per-camera running mean/variance of group motion energy across hour-of-week bins (`>= 30` samples, falling back to hour-of-day then global, `motion_zscore` clipped to `±5`, alert windows excluded).

---

## 4. Stage-to-Severity Mapping, SOPs, Welfare Framing & Shadow Mode

### Stage Routing, Cooldown & Transactional Persistence (`sentinel/patterns/persist.py`, `notify.py`)
- **Transport:** Fired events publish to dedicated Redis stream `sentinel:patterns` (`MAXLEN ~ 100,000`) signed with `HKDF(device_key, "pattern-event-v1")`. During a Redis outage, unsigned events spool to mode-`0600` `logs/pattern-spool/camera-<id>.jsonl` (`<= 10,000` lines, `<= 15 min` max age) and are signed with a fresh `ts` and the original 32-hex `msg_id` on drain.
- **Single-transaction persistence:** `alert_worker` verifies the HMAC (`max_age = 900 s`), derives `tenant_id` from the `Camera` row, re-verifies `load_camera_policies`, and writes `pattern_events` (`INSERT ... ON CONFLICT (source_msg_id) DO NOTHING`), the `Alert` upsert (`alert_type = "pattern:<key>"`, `bbox = NULL`), and `AlertNotification` outbox rows in **one database transaction** before sending `XACK`. Events persisted `> 30 s` after `capture_ts` record `delayed = True` (suppressing delayed `early_warning` notifications and appending `" (delayed)"` to higher stages).
- **Spatial-temporal deduplication:** Envelope payloads carry only a coarse 4×4 `dedupe_cell` (`0..15`, never persisted). Within `patterns.cooldown_s` (default `30.0 s`), events in the same pattern family (`confrontation`, `weapon`, `welfare`, `crowd`, `dwell`) on the same camera and cell (or its 8 adjacent neighbors) increment `event_count` on the existing `Alert`. **Stage escalation** (e.g., `rapid_approach` → `contact_impulse` → `multi_person_rapid_movement`, or `weapon_near_hand` `alert` → `critical`) **always bypasses cooldown**, upgrades the `Alert` severity, and re-notifies active channels.
- **Notification budget bypass:** `critical` and `welfare` stages bypass per-user hourly notification budgets up to `BUDGET_BYPASS_CAP_PER_CAMERA_HOUR = 10` alerts per camera-hour.

### Editable Site SOPs & Fixed Disclaimer Footer
Each site stores versioned plain-text SOP instructions per stage (`GET/PUT /api/patterns/sites/{site_id}/sop`, `<= 2048` bytes per stage, HTML-escaped, control-character stripped, audited):

| Stage | Built-In Default SOP (`DEFAULT_SOPS`) |
|---|---|
| `early_warning` | `Watch the camera live for 30–60 seconds.` |
| `alert` | `On-site staff observe the area and de-escalate if needed.` |
| `critical` | `After confirming on the live view, follow the site emergency procedure.` |
| `welfare` | `Check on the person. Call for medical help if they need it.` |
| `info` | `Review when convenient. No action is required.` |

Every event records `sop_version` at creation time and appends the immutable `SOP_FOOTER`: *"No action is taken against an individual on this alert alone."*

### Clean Operator Copy Examples
- **Live trace (`stage: "pattern"`):**
  `gate open (2 people, close distance 0.9) -> burst 14.8 fps`
  `Contact impulse (push or strike): event score 0.79 >= 0.75 (uncalibrated) · signals: Other person displaced (high), Fast arm movement (medium)`
- **Outbound notification (`format_pattern_message`):**
  ```text
  Sentinel Early Warning
  Event: Person down — welfare check
  Stage: Welfare check
  Camera: North Atrium
  Time: 2026-12-15 14:22:08 UTC
  Uncalibrated event score; check the live view before acting. No action is taken against an individual on this alert alone.
  ```

### Welfare Check Framing (`person_down`)
`person_down` is strictly an occupational-safety and medical-assistance feature:
- Rendered with distinct non-red welfare styling and iconography.
- Uses dedicated feedback reason codes (`person_ok`, `assistance_given`, `exclusion_zone_missed`); general security reason codes are rejected (`422`) on `person_down` events and vice versa.
- Excluded from security alert totals and per-camera fairness deviation tests (`camera_statistics`).

### Shadow Mode (`shadow = true`)
- Recommended as a **7-day pilot** whenever Early Warning is first configured on a camera (`shadow_pilot_suggested`).
- Scores frames and records `PatternEvent` rows plus `PatternEventClip` clips (capped at `patterns.shadow_events_per_camera_hour = 60` events/camera-hour, purged at `min(30 days, tenant_retention)`), while creating **no `Alert` rows** and sending **no notifications**.
- Visible and reviewable by `owner` and `admin` accounts for site calibration; `viewer` accounts receive `404` on shadow event endpoints and receive pose skeletons (`sk`) without `stage`, `risk`, or `groups` on the live AI Vision `pt` layer.
- Turning `shadow = true` on counts as a privacy/noise **downgrade** (applies immediately and notifies owners).

---

## 5. Site Calibration, Fairness Monitoring & Single-Owner Self-Approval

### Structured Feedback & Precision vs. Recall (`sentinel/patterns/calibration.py`)
- Owners and admins label events via `POST /api/patterns/events/{event_id}/feedback` using fixed enums (`true_escalated`, `true_resolved` = positive; `false_benign` = negative; `unsure` = excluded) and fixed reason codes (`play`, `hug`, `sport`, `staff`, `dance`, `other`, or the three welfare codes—**no free-text field**).
- When multiple reviewers label an event, **`owner` outranks `admin`**; equal-rank positive-vs-negative disagreements resolve to `unsure` and are excluded from fitting.
- **Important statistical boundary:** Feedback collected solely on fired alerts calibrates **precision** (alert confirmation rate), **not recall** (missed events).
- **Opt-in non-alert scalar sampling (`GET/PUT /api/patterns/sites/{site_id}/sampling`):** Sites may opt in (requires an uploaded DPIA in EU/EEA/UK) to sample derived allowlisted scalar feature vectors (`pattern_feature_samples`—zero images, zero keypoints, zero boxes, zero IDs) from random non-alert windows as presumed negatives. Samples expire after **30 days** and are purged immediately when a refit is activated for that `(site, pattern)` or when sampling is switched off. Sampled rows never count toward the minimum labeled-event count `N`.

### Platt Scaling vs. Full Regularized IRLS Refit (`POST /api/patterns/calibration/propose`)
Calibration is proposed per `(site_id, pattern)` by an `owner` or `admin`:
1. **Platt Scaling (`kind = "platt"`):** Requires **`N >= 30` distinct labeled events** with **`>= 10` confirmed positives**. Fits global `scale` and `bias` over the prior logit $p = \sigma(\text{scale} \cdot z_{\text{prior}} + \text{bias})$ via IRLS with mild `0.01` L2 shrinkage toward `(scale=1, bias=0)`.
2. **Full Regularized IRLS (`kind = "full"`):** Unlocked at **`>= 100` confirmed positives** and **`>= 300` negatives** (labeled negatives plus opt-in sampled negatives). Fits standardized feature weights via Newton/IRLS with L2 ridge penalty $\lambda \|w - w_0\|^2$ ($\lambda = 1.0$) pulling toward the documented catalog priors $w_0$.

### Owner Approval & Single-Owner Self-Approval Rule
- Approving, rejecting, or rolling back a calibration (`POST /api/patterns/calibration/{id}/approve|reject|rollback`) enforces strict **`require_tenant_owner`** (`admin` and `is_platform_admin` are rejected with `403`).
- **Two-person rule & single-owner exception:**
  - When a tenant has **`>= 2` active owners**, the approving owner **must be different from `proposed_by`** (`403 Forbidden` otherwise).
  - When a tenant has **exactly `1` active owner**, that owner may approve their own proposal; Sentinel sets **`self_approved = True`** on the `pattern_calibrations` row, records `self_approved: true` in the Merkle audit chain (`patterns.calibration_approved`), and surfaces the `self_approved` flag in `/api/patterns/status` and `/api/patterns/calibration`.
- **Automatic staleness & rollback:** Changing `catalog.MODEL_ID` or `catalog.SCORER_VERSION` automatically transitions active/proposed calibrations to `stale`, reverting cameras to documented uncalibrated priors. Owners can return any calibrated pattern to priors immediately via `/rollback`.
- **Confirmed-rate badge & `early_warning` activation:** Only while a current calibration is active for `(site, pattern)` does an event display `"≈X% of similar alerts were confirmed"` alongside `N` and `activated_at`, and only then does `rapid_approach` (`early_warning`) create `low`-severity `Alert` notifications.

### Camera Fairness & Noisy-Camera Diagnostics (`GET /api/patterns/calibration`)
Over a rolling 7-day window (excluding shadow and `welfare` events):
- **Poisson rate deviation flag:** For sites with `>= 2` cameras having `>= 24` camera-hours of Early Warning exposure, Sentinel runs a two-sided Poisson rate test comparing each camera's alert count against the site-wide rate per camera-hour, flagging cameras with $p < 0.05$ (`fairness.flag = true`, `z`, `p`, `expected`) so operators can inspect camera angle, lighting, or missing exclusion zones.
- **Noisy-camera suggestion:** Flags `noisy_camera_suggestion = true` whenever a camera has `N >= 10` labeled alerts over 7 days with confirmed precision `< 30%`.

---

## 6. Strict Non-Linkage to Face Identity, Re-ID & Search

Early Warning enforces architectural and API barriers so physical-event scores can never be attached to an identified person:
- **Zero identity imports or reads:** `sentinel/patterns/` never imports face gallery/matching modules and never reads `faces:resolved:*` keys in Redis.
- **Zero track IDs or persisted boxes outside memory:**
  - Live AI Vision `pt` packets align skeletons (`sk`, max 4 groups, integer pixel coordinates, confidence quantized `0..9`) and group halos (`groups`) strictly by `[x1, y1, x2, y2]` bounding boxes—**no `track_id` appears in `pt`**.
  - Browser clients render `pt.sk` transiently on canvas and never persist keypoints to `localStorage`, `IndexedDB`, or session storage.
  - `pattern` trace lines carry no `track=` metadata.
  - `PatternEvent` rows store no `bbox` and no `track_id`; pattern `Alert` rows always write `bbox = NULL`.
  - The dashboard never renders face identity names inside pattern halos, on Early Warning cards, or in pattern notifications.
- **Server-side clip exclusion (`sentinel/patterns/exclusions.py`):** Clips belonging to `pattern:*` alerts or `pattern_event_clips` are blocked with **`403 Forbidden`** (`"Early Warning clips are excluded from face search, re-identification and search indexing"`) across:
  - Face search over alert clips,
  - Multi-camera Re-ID ingestion (`POST /api/reid/ingest`), and
  - Natural-language video search indexing (`POST /api/nl-search/index-alert/{alert_id}`).

---

## 7. Jurisdiction Policy Gates

`sentinel/patterns/policy.py` resolves per-camera effective state server-side and fails closed (`enabled = False`) whenever a camera lacks a site, country, US state, settings push, or supported jurisdiction, or when `patterns.enabled = false`.

### United States & Employee-Monitoring Notice Gate (`CT, NY, DE, CA`)
- **Non-office US sites:** Default-on patterns (`rapid_approach`, `contact_impulse`, `multi_person_rapid_movement`, `person_down`, `weapon_near_hand`) start enabled; `site_type == "office"` defaults **off** (an owner or admin may enable).
- **`employee_only` camera gate (`patterns.employee_notice_states`):** When a US camera has `audience == "employee_only"` in a state listed in `patterns.employee_notice_states` (default: **`["CT", "NY", "DE", "CA"]`**), all patterns are **locked off** (`employee_notice_required`, `403` on enable) until a **tenant owner** acknowledges the versioned employee-monitoring notice (`POST /api/patterns/cameras/{camera_id}/notice-ack`, `NOTICE_VERSION = "2026-12-15"`), audited in the Merkle chain.
- **Statutory scope notes (*verify with counsel*):**
  - **Connecticut — Conn. Gen. Stat. § 31-48d:** Employer prior written-notice statute covering electronic monitoring, **explicitly including video surveillance** of employees (*verify with counsel*).
  - **New York — N.Y. Civ. Rights Law § 52-c:** Employer prior written-notice and acknowledgement statute for **electronic monitoring**; statutory text focuses on telephone, email, and internet access/transmissions and is included conservatively in Sentinel's default list (*verify with counsel*).
  - **Delaware — Del. Code tit. 19, § 705:** Employer prior written/electronic-notice statute for **electronic monitoring** (telephone, transmission/electronic mail, or internet access/usage), included conservatively in Sentinel's default list (*verify with counsel*).
  - **California — CCPA / CPRA (Cal. Civ. Code § 1798.100 et seq.):** **Business-wide Notice at Collection duty** covering workforce/employee personal information where CCPA thresholds apply (not a per-camera electronic-monitoring statute, surfaced as a per-camera owner checkpoint in Sentinel; *verify with counsel*).
  - **Federal NLRA Section 7 caution:** Employers must not configure cameras or zones to monitor union organizing or protected concerted employee activity under the National Labor Relations Act (*verify with counsel*).

### EU / EEA / UK Confrontation Lockout & Mandatory DPIA
For any site in the 27 EU Member States, EEA (`IS, LI, NO`), or the United Kingdom (`GB`):
1. **Confrontation-pattern lockout at workplaces, schools & unclassified sites:** When `site_type` is `office`, `k12_school`, `other`, or unset—or when `camera.audience == "employee_only"`—the site is classified `restricted = True`, and the three confrontation patterns (`rapid_approach`, `contact_impulse`, `multi_person_rapid_movement`) are **permanently disabled and non-enableable** (`403 Forbidden`, `eu_uk_restricted_site`).
2. **All remaining patterns default off:** `person_down`, `weapon_near_hand`, `crowd_convergence`, and `extended_dwell` default **off** across all EU/EEA/UK sites.
3. **Mandatory owner PDF DPIA upload (`POST /api/patterns/sites/{site_id}/dpia`):** Enabling **any** permitted pattern on an EU/EEA/UK camera—or turning on 30-day scalar calibration `sampling`—returns `403 Forbidden` (`dpia_required`) until a tenant owner uploads a signed PDF Data Protection Impact Assessment (`%PDF-` magic bytes, `<= 10 MiB`, stored mode `0600` outside static roots, SHA-256 recorded in `pattern_dpia_documents` and the Merkle chain). Use [legal/DPIA_EARLY_WARNING_TEMPLATE.md](legal/DPIA_EARLY_WARNING_TEMPLATE.md) and consult applicable works councils (e.g., German BetrVG § 87(1) Nr. 6) prior to activation.
4. **Art. 50-style transparency notice:** Settings responses for EU/EEA/UK cameras surface `EU_NOTICE_TEXT` for physical signage (see [legal/BIOMETRIC_NOTICE_AND_CONSENT_KIT.md](legal/BIOMETRIC_NOTICE_AND_CONSENT_KIT.md)).

### Role Permissions Summary (`/api/patterns`)

| Endpoint(s) | `viewer` | `admin` | `owner` |
|---|---|---|---|
| `GET /status`, `GET /events`, `GET /events/{id}`, `GET /events/{id}/clip`, `GET /sites/{id}/sop` | Allowed (**non-shadow only**; shadow returns `404`) | Allowed (incl. shadow) | Allowed (incl. shadow) |
| `GET/PUT /cameras/{id}/settings`, `PUT /sites/{id}/sop`, `GET/PUT /sites/{id}/sampling`, `POST /events/{id}/feedback`, `GET /calibration`, `POST /calibration/propose`, `GET /sites/{id}/dpia` | `403 Forbidden` | Allowed (audited; settings changes notify all owners) | Allowed (audited) |
| `POST /cameras/{id}/notice-ack`, `POST /sites/{id}/dpia`, `POST /calibration/{id}/approve\|reject\|rollback` | `403 Forbidden` | **`403 Forbidden`** | **Allowed (strict `require_tenant_owner`)** |

---

## 8. Known Limitations & Evaluation Prerequisites

### Known Technical & Operational Limitations
- **Contact push-downs & multi-person occlusion:** To avoid false `person_down` triggers when people cross frame borders or pass closely in front of one another, `InteractionGate._down_candidate` ignores bounding-box `aspect_change` jumps whenever a person's box touches within `2 px` of the frame edge or overlaps another person's bounding box. As a result, a push-down where two people's boxes remain overlapping relies on vertical `descent_speed > 0.6 h/s` followed by visible horizontal pose confirmation (`torso_angle_deg >= 50°`) and stillness; heavy crowd occlusion hiding the fallen person's shoulders or hips will delay or prevent detection.
- **Overhead and fisheye camera geometry:** Steep overhead or fisheye mounts foreshorten torso length and shoulder span (`facing_valid = False`) and distort horizontal aspect changes. Mount cameras at standard elevated oblique angles (`2.5–4.0 m` height, `15°–35°` downward pitch) and define `pattern_exclusion` zones over seating, beds, gyms, and stairs.
- **Small hand-held object ambiguity:** At CCTV distances, phones, tools, utensils, or folded umbrellas near a wrist can resemble COCO `knife` / `scissors` / `baseball bat` detections at the `0.25` raw threshold; operators must always inspect the live feed before acting.
- **Crowd track churn:** `crowd_convergence` requires `>= 6` tracks aged `>= 1.0 s` with churn `<= 0.5`; severe occlusion causing rapid track fragmentation automatically renders the pattern inactive rather than emitting noisy divergence scores.
- **Worker restart deduplication:** `PatternDedupe` holds recent `(camera, family, dedupe_cell)` entries in worker RAM only (preserving zero persistent spatial tracking); a worker container restart inside an active 30 s cooldown window can allow at most one extra `Alert` row for an ongoing group event.

### Mandatory Prerequisites Before Any Efficacy Claims
Sentinel 3.0 makes **no real-world detection-rate, false-alert-rate, or timing claims** for Early Warning:
- Automated tests on synthetic keypoint trajectories and `rtmlib` SimCC golden tensors validate **mathematical and software pipeline correctness only**.
- Before publishing or communicating any operational efficacy figures, the product owner must clear three hard prerequisites:
  1. **Legal provenance sign-off** on `rtmpose-t-body7` training datasets (or migration to an in-house COCO-only checkpoint) recorded in [legal/MODEL_PROVENANCE.md](legal/MODEL_PROVENANCE.md), clearing `"provenance": "pending_signoff"` on `/api/patterns/status`.
  2. **Staged, consented evaluation dataset** recorded across representative target camera heights, lighting conditions, and benign look-alike activities (hugs, sports, carrying everyday items, sitting/kneeling).
  3. **`>= 100` camera-hour negative soak** on live normal-activity scenes measuring empirical false alerts per camera-day (short smoke-test soaks do not qualify as efficacy evidence).

---

## See Also

- [engineering/ALLSTAR_TOP3_ARCHITECTURE.md](engineering/ALLSTAR_TOP3_ARCHITECTURE.md) — Anytime-valid log-supermartingale e-processes, online Adaptive Conformal Inference, Laplace epistemic variance, ORT-CUDA `ENetSession` (`scripts/train_enet_conformal.py`), Horvitz-Thompson debiased IRLS + Benjamini-Hochberg multi-camera FDR (`sentinel/risk/`, migration `014`), and zero-copy CUDA `grid_sample` -> ORT `IOBinding` execution (`sentinel/gpu_runtime/`).
