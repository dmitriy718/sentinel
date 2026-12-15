# Sentinel 3.0 Face Recognition & Privacy Guide

Sentinel 3.0 includes an on-premises, offline-ready Face Recognition subsystem designed around **upstream compliance gating**, **purpose-bound AES-256-GCM cryptography**, **asymmetric dual-control friction**, and **role-tiered identity visibility**.

> **Important:** Sentinel enforces technical guardrails mapped to statutory tiers (`sentinel/compliance/jurisdictions.py`), but software configuration is not a substitute for legal advice. Site owners must review applicable biometric, consumer-privacy, and employment laws—and adapt notices and releases in [legal/BIOMETRIC_NOTICE_AND_CONSENT_KIT.md](legal/BIOMETRIC_NOTICE_AND_CONSENT_KIT.md)—with qualified legal counsel prior to enabling live matching.

---

## 1. Default-On Architecture Behind Jurisdiction & Consent Gates

### GPU-Only Execution & Service Isolation
- **Provisioned & air-gapped:** Sentinel ships with code-pinned OpenCV Zoo models (`yunet-2026may` for 5-landmark detection at `160×160` and `sface-2021dec` for 128-d L2-normalized embeddings on `112×112` Umeyama-aligned RGB crops; see [legal/MODEL_PROVENANCE.md](legal/MODEL_PROVENANCE.md)). Runtime loaders never contact the network.
- **CUDA-only policy:** Both YuNet (crop producer in `inference`) and SFace (`sentinel-faces` service, `python -m sentinel.faces.service`) execute strictly on **ONNX Runtime `CUDAExecutionProvider`** (`session.disable_cpu_ep_fallback=1`). If no NVIDIA GPU is available, the face stage reports `not_running` without falling back to CPU and without interrupting core YOLO detection.
- **Isolated `faces` service:** `sentinel-faces` runs in its own container (`mem_limit: 1g`) with read-only SQLite access, publishing an HMAC-signed heartbeat (`face-heartbeat-v1` on `sentinel:faces:heartbeat`, 30 s TTL). The `alert_worker` (`FaceEventPersister`) is the **only** runtime process that persists live sightings and automatic enrollments to SQLite.

### Three-Stage Upstream Gate Enforcement (`evaluate_camera_gate`)
Live biometric capture occurs **only behind an open compliance gate** (`sentinel/compliance/gate.py`, `sentinel/faces/gates.py`):
1. **Upstream in `inference` (every 5 s reconcile):** If a camera's gate is closed, `inference` **extracts zero head crops** and emits zero messages to `redis-transient`.
2. **In `sentinel-faces`:** Re-evaluates `load_camera_context(camera_id)` before embedding or matching (`crops_gate_closed` counter), protecting against in-flight crops if a gate closes mid-stream.
3. **In `alert_worker`:** `FaceEventPersister.persist()` re-verifies the HMAC signature (`face-event-v1`), 30 s freshness, Redis replay key (`SET NX EX 120`), camera ownership, active identity status, and open gate before writing to SQLite.

### Onboarding & Policy Hash Locking (No Silent Default)
There is no silent `us_general` fallback:
- **New installations** start in `onboarding_state = "not_started"`.
- **Upgrades from Sentinel 2.x** enter `onboarding_state = "awaiting_confirmation"` (Migration `012` zeroes legacy plaintext 512-d InsightFace blobs under `PRAGMA secure_delete=ON`, flags unverified rows `legacy_unverified = True` so they never load into the gallery, and schedules an automatic `VACUUM`).
- **Activation steps (~60 s, owner only):**
  1. Set the explicit site location (`country -> region/state -> city -> site_type`) via `PUT /api/faces/onboarding/site`.
  2. Classify camera audiences (`PATCH /api/faces/cameras/{camera_id}`).
  3. Review the notice kit and acknowledge the versioned biometric policy (`POST /api/faces/onboarding/acknowledge`, `BIOMETRIC_POLICY_VERSION = "2026-12-14"`).
- **Automatic re-prompt on policy updates:** `evaluate_camera_gate` compares `acknowledged_policy_hash` against `SHA-256(BIOMETRIC_POLICY_TEXT)`. Any future revision to the policy text changes the digest and automatically closes all camera gates (`policy_changed`) until an owner re-acknowledges the updated terms.
- **Global kill switch:** Setting `faces.enabled: false` (`SENTINEL_FACES__ENABLED=false`) immediately closes every camera gate across the appliance without database edits.

### Non-Persistent Encrypted Crop Transport
Head crops of unresolved person tracks (capped at 1 crop per track per 500 ms and at most 4 people per frame at `faces.live_fps = 2.0`) are encrypted with **AES-256-GCM** under `HKDF(device_key, "face-crop-v1")` (AAD: `camera_id|track_id|capture_ts|msg_id`) and queued to `sentinel:faces:crops` on **`redis-transient`** (`--appendonly no --save ""`). `sentinel-faces` discards crops older than `2.0 s` and issues `XACK` + `XDEL` immediately after processing so crops never touch disk and never linger in RAM.

---

## 2. Site Tiers & Jurisdiction Rules (`RULES_VERSION = "2026-12-14"`)

`resolve_rules(country, region, city, site_type)` (`sentinel/compliance/jurisdictions.py`) combines all matching country, state, city, and site-type rows using **most-restrictive wins** semantics:
- **Tier:** highest-ranked restriction wins (`default_on_ack` < `consented_only` < `blocked_public_1n` < `disabled_1n`).
- **Retention ceilings:** minimum day cap across matching rows wins.
- **Required notices & attestations:** union across matching rows.
- **Allowed enrollment bases (`written_release`, `consent`, `employment`, `incident`):** intersection per category (`employee`, `vip`, `visitor`, `watchlist`).
- **Unknown-face logging:** permitted only if every applicable row allows it.

### Jurisdiction Matrix

| Rule Key | Jurisdiction / Scope | Effective Tier | Audience & Gate Rules | Allowed Bases & Watchlist (`incident`) | Retention & Special Requirements |
|---|---|---|---|---|---|
| `US` | United States (base rule; states not listed below — FTC Act § 5) | `default_on_ack` | Live 1:N open on `public_facing`, `employee_only`, and `consented_population` after owner onboarding & policy ack. | Employee: release/consent/employment; VIP & Visitor: release/consent; Watchlist: `incident`. | Sightings default 30 d (max 365 d); watchlist default 90 d (max 365 d); unknown logging max 7 d (off by default). Entrance sign + public biometric policy + employee notice. |
| `US-IL` | **Illinois** (BIPA, 740 ILCS 14/15) | `blocked_public_1n` + `consented_population_only` | Public-facing 1:N **hard-blocked**. Open **only** on `consented_population` cameras. | **`written_release` only**. `incident` basis **disallowed** (watchlists off). | Unknown logging hard-disabled. Statutory outer destruction cap: 3 years after purpose satisfied or last interaction. |
| `US-TX` | **Texas** (CUBI, Tex. Bus. & Com. Code § 503.001; TDPSA § 541.101) | `consented_only` | Open **only** on `consented_population` cameras. | **`written_release` only**. `incident` basis **disallowed** (watchlists off). | Unknown logging hard-disabled. Statutory destruction within 1 year (`365` d) of purpose expiring. |
| `US-CO` | **Colorado** (HB24-1130 / C.R.S. § 6-1-1314; CPA) | `consented_only` | Open **only** on `consented_population` cameras. | **`written_release` only**. `incident` basis **disallowed** (watchlists off). | Unknown logging hard-disabled. Requires `co_biometric_policy_wording` (earliest of purpose satisfied / 24 months inactivity / 45 days post-necessity). |
| `US-WA` | **Washington** (RCW 19.375 & WA MHMDA RCW 19.373) | `consented_only` | Open **only** on `consented_population` cameras after owner records `mhmda_attestation`. | `written_release` for employee/VIP/visitor; `incident` allowed under RCW 19.375 security exception **only with `mhmda_attestation`** (*verify with counsel*). | Unknown logging hard-disabled. MHMDA treats biometric data as consumer health data without a general collection security carve-out. |
| `US-CA` | **California** (CCPA / CPRA, Cal. Civ. Code §§ 1798.100, 1798.121, 1798.140(ae)) | `default_on_ack` | Follows US base audiences after onboarding & policy ack. | US base (`written_release`, `consent`, `employment`, `incident`). | Requires Notice at Collection plus `ccpa_limit_spi_contact` (*"Limit the Use of My Sensitive Personal Information"* channel). |
| `US-NY-NYC` | **New York City** (NYC Admin. Code §§ 22-1201–1205; 6 RCNY § 6-61) | `default_on_ack` (city overlay on `US-NY`) | Commercial establishments must post `nyc_dcwp_sign` at every customer entrance; sale/sharing prohibited. | US base. | **Unknown logging hard-disabled** by design. (Applies across NYC, Manhattan, Brooklyn, Queens, Bronx, Staten Island.) |
| `US-NY-K12` | **New York K-12 Schools** (N.Y. State Tech. Law § 106-b; NYSED 2023 Determination) | `disabled_1n` (site-type overlay `k12_school`) | **Hard-blocked across all camera audiences** at NY K-12 sites (*verify with counsel*). | None (`_NO_BASES`). | Live 1:N matching unavailable. |
| `US-OR-PORTLAND` | **Portland, OR** (Portland City Code Ch. 34.10) | `blocked_public_1n` | `public_facing` cameras (places of public accommodation) **hard-blocked**; `employee_only` and `consented_population` follow `US-COMPREHENSIVE`. | Comprehensive-state bases. | Note: San Francisco and Portland, ME municipal ordinances restrict government agencies rather than private entities. |
| `US-MD` & `US-MD-BALTIMORE` | **Maryland** (MODPA, Md. Code Com. Law § 14-4607) & Baltimore monitor row | `default_on_ack` | Requires owner `security_purpose_only` attestation (*strictly necessary* standard; *verify with counsel*). | Consent/release/employment + `incident`. | Baltimore Ord. 21-038 sunset Dec 31, 2022 (`monitor_only=True` row tracked on every rules release). |
| `US-COMPREHENSIVE` | **Other US Comprehensive Privacy States** (`VA, CT, UT, OR, MT, IA, IN, TN, DE, NH, NJ, NE, KY, MN, RI`) | `default_on_ack` | Requires owner `comprehensive_law_opt_in_consent` attestation (threshold not met or opt-in sensitive-data consent obtained; security purpose only; *verify with counsel*). | Consent/release/employment + `incident`. | Sightings default 30 d (max 365 d). |
| `GB` | **United Kingdom** (UK GDPR Art. 9; Data Protection Act 2018 s. 10 & Sch. 1) | `consented_only` | Open **only** on `consented_population` cameras with `dpia_uploaded` and `appropriate_policy_document` attestations (*verify with counsel*). | `written_release`; `incident` allowed only with `substantial_public_interest` (DPA 2018 Sch. 1 Pt. 2 para. 10). | **Max sighting retention 30 days** (`EU_UK_MAX_LOG_RETENTION_DAYS`); unknown logging hard-disabled; requires `uk_privacy_information`. |
| `EU` | **EU / EEA** (All 27 EU Member States + `IS, LI, NO` — GDPR Art. 9; EU AI Act Reg. 2024/1689 Art. 5 & Annex III) | `disabled_1n` | **Live 1:N face matching disabled across all camera audiences.** | None (`_NO_BASES`). | Cooperative 1:1 verification is tracked as a future roadmap item outside Sentinel 3.0. |

*Note:* Any country not present in the rules table, or any US site missing a state/region, fails closed (`jurisdiction_unsupported` / `jurisdiction_incomplete`). Under every jurisdiction and label, **minors require verified parental consent** (`is_minor=True` rejected unless `parental_release=True`).

---

## 3. Camera Audiences & Asymmetric Dual Control

Every camera carries an `audience` classification (`sentinel/compliance/gate.py`):

1. **`public_facing` (default):** Entrances, retail floors, lobbies, or perimeters where members of the general public or unconsented visitors may appear. Blocked in `consented_only`, `blocked_public_1n`, and `disabled_1n` jurisdictions.
2. **`employee_only`:** Back-of-house corridors, stockrooms, or staff-only areas not accessible to the public. Closed in `consented_only` jurisdictions (IL, TX, WA, CO, GB) unless every person appearing on the camera has signed a written biometric release and the camera qualifies as `consented_population`.
3. **`consented_population`:** Controlled areas where **100% of individuals who can appear in frame** have executed a prior written biometric release (and any window, doorway, or public sightline is physically excluded or privacy-masked).
4. **`residential_private`:** Private domestic spaces. Because household guests, delivery workers, and passers-by have not executed biometric releases, **`residential_private` is closed for live 1:N matching in all jurisdictions** (`R_RESIDENTIAL_PRIVATE`). Owners may unlock matching only after obtaining written releases from every enrolled person and reclassifying the camera to `consented_population`.

### Asymmetric Governance Friction (`PATCH /api/faces/cameras/{id}`, `/api/footage/changes`)
- **Privacy-restricting actions apply immediately:** Turning `face_recognition_enabled = false`, changing audience to `public_facing` or `residential_private`, disabling automatic enrollment (`DELETE /api/faces/auto-enroll`), or revoking a signed release (`POST /api/faces/releases/{id}/revoke`) takes effect immediately without waiting for a second approver.
- **Privacy-widening actions require dual control (`privacy_sensitive = True`):**
  - Re-enabling face recognition on a camera (`faces.camera.enable`), reclassifying a camera to `consented_population` or `employee_only` (`faces.camera.audience`), or enabling automatic enrollment (`faces.auto_enroll.enable`) creates an audited change request (`HTTP 202 Accepted`):
    - **Tenants with `>= 2` active owners:** Requires **2 distinct active owners**.
    - **Tenants with `1` active owner:** Requires either **approval from an active tenant `admin`**, OR **re-confirmation by the owner after a 24-hour cooling-off period** (`PRIVACY_COOLING_OFF = 24h`).

---

## 4. Matching Bands, Auto-Enrollment & 7-Day Provisional Visitors

### Similarity Scoring & Temporal Agreement (`sentinel/faces/matching.py`)
- SFace embeddings are 128-dimensional L2-normalized vectors compared via cosine similarity. Scores are **never formatted with a `%` sign** and are always labeled *"similarity, not a probability"*.
- **Operating bands:**
  - **Candidate match:** `top1 >= 0.42` (`RECOGNIZED`; watchlist threshold `0.50`) **and** identity ambiguity margin `top1 - top2 >= 0.05` (`MARGIN`). Display bands: `strong` (`>= 0.55`), `possible` (`0.42–0.55`), `weak` (`< 0.42`).
  - **Temporal agreement:** A track is marked `known` only after **`>= 2` of the last `3` quality-passing frames** on that track agree on the same `identity_id`.
  - **Uncertain zone (`0.30 <= top1 < 0.42` or margin `< 0.05`):** Neither recognized nor auto-enrolled; any in-progress sample collection aborts.
  - **Novel person (`top1 < 0.30`):** Ignored on standard cameras ("unknown person, nothing stored"); triggers sample collection **only** when automatic enrollment is active on the camera.

### Automatic Enrollment Attestation & Multi-Gate Pipeline
Automatic enrollment (`POST /api/faces/auto-enroll`) allows Sentinel to assign a temporary provisional visitor card when an unrecognized person appears at a fully consented US facility. It requires **all** of the following conditions (`auto_enroll_decision` in `sentinel/faces/gates.py`):
1. **US site only** (`site.country == "US"`).
2. **Camera gate is `open`** and **`camera.audience == "consented_population"`**.
3. **Dual-control owner activation** with explicit acceptance of `AUTO_ENROLL_ATTESTATION_VERSION = "2026-12-14"`:
   > *"I attest that: (1) every person who can appear on the cameras set to 'consented population' has signed a written biometric release that discloses automatic enrollment, its purpose, and its retention term; (2) those cameras do not view any public area, window, or door, or that area is privacy-masked; and (3) every minor who can appear has a verified parental release."*
4. **Per-camera daily cap:** Configurable `daily_cap` (`1..500`, default `50`). Reaching the cap pauses auto-enrollment until `00:00 UTC` the next day (`auto_enroll_paused_until`) and emits a trace notice.
5. **Stricter 3-sample quality & consistency gate:** Collects **3 frames** spaced **`>= 1.0 s` apart** on a continuous non-overlapping, non-jumping track, each satisfying `IOD >= 40 px`, `|yaw| <= 15°`, `sharpness >= 60`, `detector score >= 0.90`, and pairwise cosine similarity `>= 0.50`, while not matching any do-not-re-enroll suppression template (`>= 0.42`).
6. **Worker deduplication (`worker_enroll_decision`):** Before inserting, `alert_worker` compares the mean L2-normalized embedding against the current DB gallery:
   - Matches a suppression template (`>= 0.42`) → `suppressed` (dropped).
   - `top1 >= 0.55` (`GROWTH_MIN`) with margin `>= 0.05` → `attach` (adds up to `MAX_SAMPLES_PER_IDENTITY = 5` pose-diverse samples to the existing identity).
   - `0.30 <= top1 < 0.55` → `discard` (ambiguous; prevents duplicate visitor fragmentation).
   - `top1 < 0.30` → `create` provisional visitor.

### 7-Day Provisional Visitor Lifecycle
- Newly auto-enrolled records are created as `Visitor <N>` with `provisional = True`, `source = "auto_consented"`, and **`expires_at = created_at + 7 days`** (`PROVISIONAL_TTL`).
- **Naming restriction:** Provisional identities **cannot be renamed** (`PATCH /api/faces/identities/{id}` returns `409 Conflict` until linked to a signed release) and are badged `"auto-enrolled · unverified"` across the gallery, live HUD, and model trace.
- **Automatic 7-day purge:** If an owner or admin does not link `Visitor <N>` to a signed `FaceRelease` within 7 days, daily retention (`apply_face_retention`) permanently erases the identity, its encrypted samples, its thumbnail, and its sightings.

---

## 5. Release Roster, Link, Merge, Suppress & Erase Lifecycles

### Release Roster & Linking (`sentinel/api/faces.py`)
- **Add signed release (`POST /api/faces/releases`, owner/admin):** Records `signer_name`, `signed_at`, `term_end` (must be `<= 3 years` after `signed_at`), `release_doc_sha256` (64-char hex digest of the executed release document), `covers_auto_enrollment`, `covers_suppression`, `is_minor`, and `parental_release` (`422` if `is_minor` without `parental_release`), anchoring `faces.release_added` in the Merkle chain.
- **Link identity (`POST /api/faces/identities/{face_id}/link`, owner/admin):** Links an identity to a current, unrevoked `FaceRelease` (`covers_auto_enrollment=True`), clears `provisional = False`, assigns the verified name, and sets `expires_at` to the **earliest** of (`linked_expiry` in `sentinel/faces/persist.py`):
  1. `release.term_end`,
  2. `90 days` without being seen (`last_seen_at + 90 days`, refreshed on deduplicated sightings), or
  3. `3 years` after linking (`linked_at + 1095 days`).
- **Consent withdrawal (`POST /api/faces/releases/{release_id}/revoke`, owner/admin):** Immediately marks `revoked_at`, erases every linked `KnownFace`, sample, image, sighting, and suppression template, appends `faces.release_revoked` and `face.erased` (`subject_ref` only) to the Merkle chain, and increments `gallery_version`.

### Merging Duplicate Identities (`POST /api/faces/identities/merge`)
When an owner or admin merges `merge_id` into `keep_id`:
1. Up to `MAX_SAMPLES_PER_IDENTITY` (`5`) total samples are retained; moved sample embeddings are decrypted under `(tenant_id, merge_id, sample_id, model)` and **re-encrypted with updated AES-GCM AAD** `(tenant_id, keep_id, sample_id, model)`. Excess samples are deleted.
2. All `FaceRecognitionLog` sightings re-point to `keep_id` and `sighting_count` sums.
3. `merge_id`'s encrypted `enroll:` thumbnail is unlinked from disk, `faces.identities_merged` (`keep_ref`, `merged_ref`) is appended to the Merkle chain, `merge_id` is deleted, and `gallery_version` increments.

### Suppress ("Do-Not-Re-Enroll") Templates (`DELETE /api/faces/identities/{face_id}?suppress_release_id=...`)
At a site with automatic enrollment, an individual who opts out can request that Sentinel neither recognize them nor re-create a provisional `Visitor <N>` card when they walk past consented cameras:
- **Consent prerequisite:** Requires a current, unrevoked `FaceRelease` with **`covers_suppression = True`** (`409 Conflict` otherwise).
- **Nameless encrypted vector:** Before erasing the identity, Sentinel computes the L2-normalized mean of the identity's sample vectors and stores a nameless `FaceSuppressionTemplate` encrypted under `face-embedding-v1` (AAD: `tenant_id|suppression|template_id|model`) with `retain_until = min(release.term_end, now + 3 years)`.
- **Runtime suppression:** `sentinel-faces` checks novel faces against active suppression templates (`cosine >= 0.42`); matching tracks emit `"matches a do-not-re-enroll request -> not stored"` in the live trace and discard the crop immediately. Expired templates (or templates whose release is revoked) are deleted automatically.

### Identity Erasure & Legal-Hold Pseudonymization (`erase_identity`)
Erasing an identity (`DELETE /api/faces/identities/{face_id}`, release revocation, or automatic expiry):
1. Deletes all `KnownFaceSample` rows and encrypted `enroll:` thumbnails (`<faces_dir>/<tenant_id>/enroll/*.jpg.enc`).
2. Deletes all non-held `FaceRecognitionLog` rows and their encrypted `log:` crops (`<faces_dir>/<tenant_id>/log/*.jpg.enc`). Sightings expire automatically at **30 days** (`SIGHTINGS_TTL`).
3. **Legal-hold boundary:** Any `FaceRecognitionLog` row under active evidentiary hold (`legal_hold = True`) preserves its crop for the incident while severing the biometric link (`known_face_id = NULL`).
4. Appends `face.erased` to the Merkle chain using only the pseudonymous `subject_ref = HMAC-SHA256(HKDF("audit-subject-v1"), "{tenant_id}|{face_id}")[:32]` (zero PII in the chain).
5. Increments `FaceSettings.gallery_version` in SQLite and mirrors it to `sentinel:faces:gallery_version:<tenant_id>` in Redis; `sentinel-faces` polls the version every `<= 5 s` and drops the identity from GPU/service memory.

---

## 6. Role-Based Visibility: `seen_today`, Sightings & Analyst HUD Gating

Sentinel separates **who is enrolled** from **where and how often someone moves through a site**, preventing routine workforce or visitor tracking by non-owners (`sentinel/services/live_identity.py`, `sentinel/services/live_relay.py`, `sentinel/api/faces.py`):

| Capability / Surface | `viewer` | `admin` | `owner` | `is_platform_admin` (non-tenant) |
|---|---|---|---|---|
| **AI Vision HUD modes allowed** (`/api/live/preferences`) | `guard`, `cinematic` (`analyst` returns `403`) | `guard`, `cinematic`, `analyst` | `guard`, `cinematic`, `analyst` | None (tenant-scoped) |
| **Live HUD & trace in `guard` / `cinematic` mode** | Generic `"Known"` / `"New"` only (`identity_id` & `seen_today` stripped) | Generic `"Known"` / `"New"` only | Generic `"Known"` / `"New"` only | N/A |
| **Live HUD & trace in `analyst` mode** | Not permitted (`403`) | Resolved `name` + `identity_id` (**no `seen_today`**) | Resolved `name` + `identity_id` + **`seen_today`** (10-min deduped count since 00:00 UTC) | N/A |
| **Gallery & releases** (`GET /api/faces/identities`, `/thumbnail`, `/releases`) | `403 Forbidden` | Allowed (audited); **`last_seen_at` and `sighting_count` returned as `null`** | Allowed (audited); includes `last_seen_at` and `sighting_count` | `403` / tenant-isolated |
| **Sighting history & sighting crops** (`GET /api/faces/sightings`, `/sightings/{id}/thumbnail`) | `403 Forbidden` | **`403 Forbidden`** | **Allowed (strictly owner-only, every read audited)** | `403` / tenant-isolated |
| **Widen camera gate / enable auto-enroll** | `403 Forbidden` | Can second a single-owner privacy request (`approve`) | Request & approve (dual-owner if `>= 2` owners; admin seconding or 24 h re-confirm if `1` owner) | `403 Forbidden` |
| **Disable camera / disable auto-enroll / revoke release / merge / erase** | `403 Forbidden` | Immediate (audited) | Immediate (audited) | `403 Forbidden` |

---

## 7. Owner-Only Privacy Export & Tenant Wipe Guarantees

- **Owner-only streaming export (`GET /api/privacy/export`):** Restricted strictly to active tenant owners (`403` for admins and viewers). Streams `sentinel-privacy-export-v2` JSON across all tenant operational and biometric metadata tables (`known_faces`, `known_face_samples`, `face_releases`, `face_suppression_templates`, `face_logs`, `face_settings`, `sites`, `audit_log`) with bounded memory, redacting secrets and replacing binary columns (`encrypted_embedding`) with `"[binary:<N> bytes]"` markers so raw biometric templates are never exported.
- **Dual-owner tenant wipe (`DELETE /api/privacy/delete-all` -> `tenant.wipe_footage`):** Executed asynchronously by `alert_worker` (`sentinel/footage/wipe.py`) after dual-owner quorum:
  1. Atomically stages `/mnt/sentinel-data/{clips,timelapses,false_positives,faces}/<tenant_id>` to `.sentinel-deleting-<tenant_id>-<uuid>` directories (rolling back if the DB transaction fails).
  2. Deletes all tenant `FaceRecognitionLog`, `KnownFaceSample`, `FaceSuppressionTemplate`, `KnownFace`, `Alert`, `Incident`, `FrameEmbedding`, `HeatmapData`, `PlateRead`, `Webhook`, `Zone`, `CameraProfile`, `Camera`, and `AuthSession` rows, clears `User.notification_prefs`, and increments `User.token_version`.
  3. Purges `sentinel:tenant:<id>:*` and queued tenant alert entries in main Redis, clears live camera keys in `redis-transient`, destroys staged media directories, and sweeps for any late capture writes.
  4. Preserves `AuditLog` and `merkle_audit_blocks` (`audit_log_preserved: True`) so the wipe authorization and completion remain cryptographically verifiable.
