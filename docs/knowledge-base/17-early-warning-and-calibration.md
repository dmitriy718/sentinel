# Early Warning: Physical Events, Shadow Mode & Site Calibration

## Overview & Guiding Principles
Sentinel 3.0 **Early Warning** flags **observable physical events** — such as a person dropping rapidly to the floor, a push or strike impulse between close tracks, or a knife-like object near a hand — so a trained human operator can inspect the live feed and follow the site's Standard Operating Procedure (SOP).

Early Warning is built around four strict operational boundaries:
1. **Observable kinematics only:** Sentinel evaluates `ByteTrack` bounding-box trajectories and 17-keypoint `RTMPose-t` body geometry on an NVIDIA CUDA GPU. It never claims to read emotions or motives, and operator copy never uses prohibited interpretive terms.
2. **Uncalibrated priors until site-calibrated:** Shipped logistic-regression weights (`priors-2026-12-15`) are hand-set starting points, not measured site accuracy. Scores are labeled **`event score (uncalibrated)`** and are **never displayed with a `%` sign**.
3. **Complete identity isolation:** The Early Warning engine imports zero biometric modules, emits **no track IDs** in `pt` live overlay packets or `pattern` model trace lines, persists `alerts.bbox = NULL`, and blocks all `pattern:*` clips (`HTTP 403`) from Face Search, multi-camera Re-Identification (ReID), and AI Video Search indexing.
4. **Human review before action:** Every event card and stage SOP playbook carries the permanent, non-editable rule:
   > **"No action is taken against an individual on this alert alone."**

---

## 1. Physical-Event Catalog & Escalation Stages

 Pose estimation runs off the main detector loop only when the zero-cost `InteractionGate` opens (close foot-point proximity, fast closing velocity, rapid vertical drop, corroborated knife-like object near a person box, or 6+ settled tracks on crowd-enabled venue cameras). `BurstScheduler` allocates up to 15 posed FPS per camera within the global GPU pose budget (`60` crops/s default), prioritizing **`person_down`** welfare checks first. If GPU thermal protection or camera load drops posed frame rate below a pattern's `min_fps`, that pattern reports **`inactive_low_fps`** and emits zero events.

| Pattern Key | Operator Display Label | Stage | Notification Severity | Min FPS | Default* & Operational Behavior |
|---|---|---|---|---:|---|
| `rapid_approach` | **Close-proximity rapid approach** | `early_warning` | `low` | `8` | **On\*.** Recorded on the Early Warning timeline only (no push notification) until an Owner approves a site calibration for `rapid_approach`. |
| `contact_impulse` | **Contact impulse (push or strike)** | `alert` | `high` | `12` | **On\*.** Requires fast limb movement with reaction displacement or one-sided movement; slow sustained overlap (such as a hug) suppresses scoring. |
| `multi_person_rapid_movement` | **Multi-person rapid movement** | `critical` | `critical` | `12` | **On\*.** Requires 2+ people, repeated back-and-forth movement, and `1500 ms` persistence. Bypasses the noncritical hourly budget (capped at 10 per camera-hour). |
| `person_down` | **Person down — welfare check** | `welfare` | `high` | `6` | **On\*.** Strictly a **welfare check** (fast vertical drop followed by horizontal stillness). Uses distinct non-red welfare styling, bypasses the hourly budget (10/camera-hour cap), and is excluded from camera alert-rate fairness flags. |
| `weapon_near_hand` | **Knife-like object near hand** | `alert` / `critical` | `high` / `critical` | `6` | **On\*** (`knife` on; `scissors` and `baseball bat` optional per camera). Requires detection in 2 of 3 frames (`0.25` threshold); escalates to `critical` only when corroborated by a raised arm and close hand proximity within 3 seconds. |
| `crowd_convergence` | **Convergence/dispersal (tracked people)** | `alert` | `high` | `4` | **Opt-in** (requires per-camera **Venue crowd** toggle). Measures velocity-field divergence across 6 or more tracks settled for at least 1 second. |
| `extended_dwell` | **Extended dwell (owner zones)** | `info` | `info` | `1` | **Off** until enabled with at least one `pattern_dwell` polygon. Appears in the events list only; never notifies or escalates. |

*\*Default on only where site jurisdiction policy permits; unconfigured or unsupported jurisdictions fail closed (all patterns off).*

### Contributing Signals (Plain Language)
Each event lists up to three top contributing kinematic signals at coarse levels (`low`, `medium`, `high`), such as `Fast approach`, `Very close distance`, `Fast arm movement`, `Other person displaced`, `Slow sustained contact`, `Fast drop to the ground`, `Not moving after the drop`, `Body went horizontal`, `Arm raised`, `Object close to a hand`, or `Time in zone`.

---

## 2. Jurisdiction, Employee Notice & EU/EEA/UK DPIA Gates

Early Warning resolves compliance policy per camera before scoring and re-verifies policy inside `alert_worker` before persisting:
- **Site location required:** Every camera must belong to a configured site (`country`, plus `region`/state in the US). Unknown locations fail closed.
- **United States (`US`):** Default patterns turn on at retail, venue, residential, and school sites (`office` sites default off, with Owner opt-in). On **`Employees only`** (`employee_only`) cameras in configured employee-monitoring notice states (`CT`, `NY`, `DE`, and `CA` by default — verify statutory notice duties with counsel), Early Warning stays locked off until a tenant **Owner** records an audited employee-monitoring notice acknowledgement (`POST /api/patterns/cameras/{id}/notice-ack`).
- **EU / EEA / UK:** All patterns default **off**. Before enabling any pattern or scalar feature sampling, a tenant **Owner** must upload the site's completed PDF **Data Protection Impact Assessment (DPIA)** (`POST /api/patterns/sites/{id}/dpia`, PDF magic-byte checked, `<= 10 MB`, stored outside static roots with SHA-256 and uploader audited). At workplace (`office` or `employee_only`), education (`k12_school`), or unclassified sites in the EU/EEA/UK, the three confrontation patterns (`rapid_approach`, `contact_impulse`, `multi_person_rapid_movement`) are permanently disabled (`HTTP 403`), leaving safety/welfare patterns such as `Person down — welfare check` and `Knife-like object near hand` available once a DPIA is on file.

---

## 3. SOP Playbooks, Welfare Checks & Exclusion Zones

### Editable Stage SOP Playbooks
Owners and Admins can customize versioned plain-text Standard Operating Procedures (`PUT /api/patterns/sites/{id}/sop`, up to `2048` characters per stage, HTML-escaped and audited; each recorded event stamps the active `sop_version`):

| Stage | Shipped Default SOP |
|---|---|
| `early_warning` | *"Watch the camera live for 30–60 seconds."* |
| `alert` | *"On-site staff observe the area and de-escalate if needed."* |
| `critical` | *"After confirming on the live view, follow the site emergency procedure."* |
| `welfare` | *"Check on the person. Call for medical help if they need it."* |
| `info` | *"Review when convenient. No action is required."* |

Every SOP card permanently appends: **"No action is taken against an individual on this alert alone."**

### Suppressing Expected Motion with `pattern_exclusion` & `pattern_dwell` Zones
Draw **`pattern_exclusion`** polygons (`{"patterns": ["person_down", ...]}`) over beds, couches, benches, gym mats, dance floors, or play areas so expected lying down or exercise does not trigger false events. Draw **`pattern_dwell`** polygons (`{"dwell_s": 300}`) where you want informational `extended_dwell` logging.

---

## 4. Running a 7-Day Shadow Mode Pilot

Before routing live notifications on a newly onboarded camera, Sentinel recommends a **7-day Shadow mode pilot** (`shadow: true` in camera Early Warning settings):
1. **Silent scoring with review clips:** Shadow mode runs full GPU pose scoring and stores `PatternEvent` records (capped at `60` per camera-hour) plus 30-day review clips (`pattern_event_clips`), **without** creating rows in the main Alerts queue or dispatching external notifications.
2. **Role privacy during shadow pilots:** `Viewer` sessions receive `404` on shadow events and see only pose skeletons (no `stage`, `event score (uncalibrated)`, or group halos) on live shadow cameras.
3. **Immediate safety downgrades:** Turning Shadow mode **on**, lowering sensitivity (`high -> standard -> low`), or turning a camera/pattern **off** takes effect immediately, writes an audit entry, and notifies all tenant Owners.

---

## 5. Structured Event Labeling (Zero Free Text)

During and after your 7-day shadow pilot, **Owners** and **Admins** review event clips and record structured feedback (`POST /api/patterns/events/{id}/feedback`). To prevent subjective personal notes from entering training records, free-text comments are prohibited; reviewers select one fixed outcome and one fixed reason code:

- **Outcome labels (`FEEDBACK_LABELS`):**
  - `true_escalated` — Real physical event that required active intervention or emergency/medical response.
  - `true_resolved` — Real physical event that resolved calmly or after staff check-in.
  - `false_benign` — Everyday benign movement that should not have triggered the pattern.
  - `unsure` — Scene is occluded or ambiguous (excluded from calibration math).
- **Structured reason codes (`REASON_CODES`):**
  - *General movement codes:* `play`, `hug`, `sport`, `staff`, `dance`, `other`.
  - *Welfare-check codes (`person_down`):* `person_ok`, `assistance_given`, `exclusion_zone_missed`.
- **Conflict resolution:** If multiple reviewers label the same event, an **Owner** label overrides an **Admin** label; same-role disagreements resolve conservatively to `unsure`.

---

## 6. Site Calibration, Fairness Checks & Instant Rollback

Once your site accumulates labeled events (`GET /api/patterns/calibration`), Owners and Admins can fit pattern thresholds and weights to your cameras' mounting angles and activity baseline:

| Calibration Kind | Minimum Distinct Labeled Events | What Changes |
|---|---|---|
| **Platt scaling (`platt`)** | **`>= 30` distinct events** for that pattern at the site, including **`>= 10` confirmed positives** (`true_escalated` / `true_resolved`) | Fits global `scale` and `bias` on the pattern's prior log-odds. *(Note: labeling triggered events calibrates precision on scored windows, not missed-event recall.)* |
| **Full IRLS refit (`full`)** | **`>= 100` positives** and **`>= 300` negatives** (including optional 30-day scalar-only `pattern_feature_samples` when sampling opt-in is active) | Runs L2-regularized logistic regression (`numpy` IRLS) shrunk toward catalog priors across the 18 allowlisted kinematic scalars. Stored feature samples contain numbers only (no images or IDs) and are purged automatically when the refit activates. |

### Strict Owner Approval, Stale Protection & Rollback
1. **Propose (`POST /api/patterns/calibration/propose`)** — An Owner or Admin proposes a calibration for one `(site, pattern)` pair.
2. **Approve (`POST /api/patterns/calibration/{id}/approve`)** — **Strict Owner-only gate** (`Admin` and `Platform Admin` accounts are rejected). When a tenant has **2 or more active Owners**, the approving Owner **must be a different person** from the proposer (`proposer != approver`). On a single-owner tenant, self-approval is permitted, flagged `self_approved: true` in the UI and `/api/patterns/status`, and audited.
3. **What activation unlocks:** Once a pattern has an active, current calibration for the site, `rapid_approach` (`early_warning` stage) transitions from timeline-only to `low`-severity alert notifications, and calibrated status is recorded on subsequent events.
4. **Fairness & noisy-camera diagnostics:** After at least **24 camera-hours** of exposure, the calibration summary flags any camera whose non-welfare alert rate deviates significantly from the site mean (Poisson rate check) and highlights **noisy cameras** whose 7-day confirmed precision is below `0.30` across `>= 10` labeled events so you can add a `pattern_exclusion` zone or lower camera sensitivity.
5. **Automatic stale invalidation & instant Owner rollback:** Any update to the pose model (`MODEL_ID`) or scorer (`SCORER_VERSION`) automatically marks older calibrations **stale** and reverts cleanly to uncalibrated priors. At any time, any tenant **Owner** can click **Rollback** (`POST /api/patterns/calibration/{id}/rollback`) to restore uncalibrated priors immediately without restarting cameras.
