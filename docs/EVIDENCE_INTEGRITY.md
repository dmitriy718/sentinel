# Evidence Integrity, Immutability & Dual Control

Sentinel 3.0 treats camera footage and footage-derived media as tamper-evident operational evidence. Once ingested and finalized, clips become read-only on disk, their SHA-256 digests are anchored in a per-tenant Merkle hash chain, the API process is locked out of footage directories at the OS/container boundary, and any destructive or coverage-reducing change requires tenant-owner dual control.

---

## 1. Read-Only Footage Lock After Ingest

### Atomic Finalization, Mode `0440` & Chain Sealing
1. **Atomic write & bounded hashing:** The recorder writes each clip atomically and computes its lowercase SHA-256 digest in 1 MiB chunks. Crash reconciliation hashes any completed pending artifact before marking `recording_status = "ready"`.
2. **Filesystem read-only lock (`0440`):** Immediately upon committing a ready clip, `_seal_clip` (`sentinel/alert_worker.py`) locks the finalized `.mp4` clip and `.jpg` thumbnail (regular, non-symlink files only) to POSIX mode `0440` (`r--r-----`).
3. **Merkle audit anchor (`footage.sealed`):** `_seal_clip` appends a `footage.sealed` block containing `alert_id`, `clip_id`, `sha256`, `size_bytes`, and the filename to the tenant's append-only Merkle audit chain.
4. **API filesystem lockout:** The FastAPI `api` service mounts `/mnt/sentinel-data/clips` and `/mnt/sentinel-data/timelapses` **read-only** (`read_only: true` volume subpaths in `docker-compose.yml`; `ReadOnlyPaths=/mnt/sentinel-data/clips -/mnt/sentinel-data/timelapses` in `systemd/sentinel-api.service`). Face thumbnails/crops (`/mnt/sentinel-data/faces`) and DPIA documents (`/mnt/sentinel-data/pattern-dpia`) reside in separate sibling directories so the API never needs write access to clip storage.
5. **Read-only pre-roll RAM buffer:** Pre-roll frames (`sentinel/api/preroll.py`) are scoped to `Camera.tenant_id == user.tenant_id` (`404` otherwise) and expose no user write, injection, or clear endpoints.

### Strict Read-Only Receipt Verification & Hardware RoT Signing
- **`GET /api/alerts/{alert_id}/receipt`:** Requires authentication, scopes lookup to `user.tenant_id`, verifies the file path resolves inside `storage.clips_dir`, re-hashes the on-disk file in 1 MiB chunks, and compares `observed_sha256` against `recorded_sha256`. Viewing or verifying a receipt **never mutates the database or backfills a missing digest**: a legacy clip lacking a finalization hash reports `verified: false`.
- **`POST /api/trust/sign/alert/{alert_id}`:** Arbitrary byte-signing endpoints do not exist. Sentinel's Hardware Root of Trust (`HardwareRootOfTrust` Ed25519 key in `sentinel/security/hardware_rot.py`, reporting TPM 2.0 `/dev/tpmrm0` and NVIDIA Tegra secure-boot fuse status) signs an evidence manifest **only** for a stored `ready` clip belonging to the caller's tenant whose current on-disk SHA-256 matches `clip.sha256` (`409 Conflict` if tampered). External verifiers can validate manifests using `GET /api/trust/public-key` or `POST /api/trust/verify` and inspect bitstream SEI NAL watermarks via `POST /api/audit/chain/watermark/verify`.

---

## 2. Owner-Only Mutation & Mandatory Dual Control

### Authority Boundaries
- **Tenant owners only (`require_footage_owner`):** Only active users with `role == "owner"` in the target tenant may request, approve, or reject footage and coverage changes.
- **No admin or platform-admin bypass:** Tenant `admin` accounts are treated as read-only viewers for footage mutations. Platform administrators (`is_platform_admin`) cannot delete or alter tenant footage (`POST /api/admin/toggle/save-clips` can only *enable* clip saving, never disable it), can create only a tenant's initial owner, and cannot deactivate an owner when doing so would leave a multi-owner tenant with a single owner. SSO cannot provision owners or sign into owner/platform-admin accounts.

### Quorum Rules (`sentinel/footage/changes.py`)
Endpoints that alter retention, clip saving, stored evidence, camera coverage, or biometric capture scope record a `FootageChangeRequest` (`footage_change_requests` / `footage_change_approvals`) and return `HTTP 202 Accepted` until quorum is satisfied:

| Action Category | Registered Actions | Quorum (`<= 1` Owner) | Quorum (`>= 2` Owners) | Mandatory Execution Delay |
|---|---|---|---|---|
| **Retention reduction** | `retention.decrease` (`7..365` days; 1 open request max) | 1 active owner | **2 distinct active owners** | **7 days** after approval (`RETENTION_DECREASE_DELAY`) |
| **Destructive footage ops** | `recording.disable_clip_saving`, `tenant.wipe_footage`, `incident.delete`, `camera.purge_deleted`, `storage.reclaim_archived` (`>= 7` days) | 1 active owner | **2 distinct active owners** | Immediate upon quorum (executed by `alert_worker`) |
| **Coverage & owner governance** | `owner.promote`, `detect_all.disable`, `zone.update`, `zone.delete`, `profile.*`, `schedule.*`, `camera.delete`, `motion.update_config`, `hotkey.trigger` | 1 active owner | **2 distinct active owners** | Immediate upon quorum (`inline=True`) |
| **Owner removal** | `owner.remove` (target cannot approve against self; 7-day re-file cooldown after rejection) | N/A | Consented by target: remaining quorum; Unconsented: quorum of *other* owners | `0 s` if target consents; **7 days** (`OWNER_REMOVAL_DELAY`) otherwise |
| **Privacy-expanding face gates** | `faces.auto_enroll.enable`, `faces.camera.audience` (`consented_population` / `employee_only`), `faces.camera.enable` | **Owner + active `admin`**, OR **owner re-confirm after 24 h cooling-off** | **2 distinct active owners** | `0 s` after admin seconding; **24 hours** (`PRIVACY_COOLING_OFF`) for solo-owner re-confirmation |

*Note:* Increasing `retention_days` and restricting privacy (disabling face recognition on a camera, disabling auto-enrollment, revoking a release, turning off Early Warning, enabling shadow mode, lowering sensitivity) take effect **immediately** without a change-request delay.

### Request Lifecycle & Worker Re-Verification
- **States:** `pending -> approved -> executing -> executed | failed`, `pending | approved -> rejected`, `pending -> expired` (after **72 hours** `PENDING_REQUEST_TTL`). Any active owner may cancel a `pending` or `approved` (delayed) request via `POST /api/footage/changes/{id}/reject` prior to execution.
- **Execution-time quorum check:** `run_due_footage_changes` (`sentinel/footage/executor.py`) runs in `alert_worker`. Immediately before executing a due `approved` request, it **re-evaluates quorum against currently active owners** (accounting for any owner promoted, demoted, or deactivated during a 7-day delay) and atomically claims `APPROVED -> EXECUTING`. Crashed `executing` file operations are never retried automatically, preventing double-execution of destructive wipes.

---

## 3. Merkle Hash-Chained Audit Log

`sentinel/security/merkle_audit.py` maintains an immutable, per-tenant cryptographic ledger in `merkle_audit_blocks`:
- **Contiguous per-tenant chain:** Uniqueness is enforced on `(tenant_id, sequence_number)` starting at `sequence_number = 1` with `prev_hash = "0" * 64` (`GENESIS_PREV_HASH`).
- **Deterministic block hash:**
  ```text
  payload_hash = SHA-256(canonical_json(payload_json))
  block_hash   = SHA-256("{seq}|{prev_hash}|{timestamp_iso}|{tenant_id}|{actor_id or 0}|{action}|{payload_hash}")
  ```
- **Database immutability & internal-only writes:** SQLite `BEFORE UPDATE` and `BEFORE DELETE` triggers on `merkle_audit_blocks` abort any attempt to edit or delete historical blocks. No user-writable append endpoint exists; only Sentinel's internal engines append blocks (using `commit=False` inside the caller's transaction so state changes and audit blocks commit atomically).
- **Zero PII in chain payloads:** Biometric lifecycle blocks (`face.auto_enrolled`, `faces.identity_linked`, `faces.identity_renamed`, `faces.identities_merged`, `face.erased`) identify records solely via `subject_ref = HMAC-SHA256(HKDF("audit-subject-v1"), "{tenant_id}|{face_id}")[:32]`.
- **Verification & Epoch Sealing:**
  - `GET /api/audit/chain/verify` validates genesis anchoring, contiguous `1..N` sequence numbering (detecting head or mid-chain block deletion as well as tampering), `prev_hash` links, and recomputed SHA-256 block hashes.
  - `POST /api/audit/chain/seal` (owner/admin) builds a binary Merkle tree over `[start_sequence, end_sequence]` and signs the Merkle root with the Hardware RoT Ed25519 key (`merkle_epoch_seals`); `GET /api/audit/chain/proof/{sequence_number}` produces inclusion proof paths.
- **Preserved across tenant wipe:** `tenant.wipe_footage` (`sentinel/footage/wipe.py`) deletes operational tables and media while preserving `AuditLog` and `merkle_audit_blocks` (`audit_log_preserved: True`), ensuring the authorization and execution of a wipe remain provable.

---

## 4. Hardened Automatic Retention Cleanup

Daily per-tenant maintenance (`enforce_tenant_retention` in `sentinel/maintenance.py` and `cleanup_old_clips` in `sentinel/watchdog/recovery.py`) is hardened against filesystem and configuration manipulation:
- **7-day evidence floor:** Effective retention is clamped at deletion time to `max(tenant.retention_days, 7)` regardless of raw database values.
- **Symlink & directory boundary protection:** Symlinked roots, symlinked files, files beneath any symlinked intermediate directory, non-regular files, and `faces/` subtrees are skipped unconditionally.
- **Dual-timestamp verification (`mtime` + `YYYY-MM-DD` folder date):** A clip file is eligible for deletion **only when both** its filesystem `st_mtime` **and** the full UTC day of its `YYYY-MM-DD` recording-date folder are older than the cutoff. Altering `mtime` (`touch`) alone cannot prematurely age out recent footage.
- **Audited execution:** Every tenant run appends a `retention.run` block (`configured_days`, `effective_days`, `files_deleted`, `protected_files`) to the Merkle audit chain and transitions deleted `AlertClip` records from `ready` to `pruned`.

---

## 5. `alert_clips` vs. `pattern_event_clips` Retention & Legal Holds

Sentinel 3.0 separates Alert-backed operational clips from short-lived Early Warning diagnostic/shadow clips:

| Storage Table & Scope | Associated Events | Retention Schedule | Legal Hold & Evidence Protection |
|---|---|---|---|
| **`alert_clips`** | Standard detection alerts, verified `face_watchlist` alerts, and active Early Warning alerts (`alert`, `critical`, `welfare`, and site-calibrated `early_warning` events where `alert_id IS NOT NULL`). | Standard tenant retention: `max(tenant.retention_days, 7)` (up to `365` days), finalized `0440` and sealed via `footage.sealed`. | **Full permanent evidence protection** (`protected_evidence_paths` in `sentinel/footage/protection.py`): clips and thumbnails are exempt from daily retention and watchdog `emergency_cleanup` whenever the alert is linked to an `Incident` (`incident_alerts`), has `status == "escalated"`, or has `alerts.evidence_protected_at IS NOT NULL` (latched permanently on first escalation even if status later changes). Releasing incident protection requires dual-owner `incident.delete`. |
| **`pattern_event_clips`** | Early Warning **shadow-mode** events (`shadow = true`) and uncalibrated `early_warning` / `info` **timeline-only** events (`alert_id IS NULL`). | Short retention (`sentinel/patterns/retention.py`): deleted together with their `PatternEvent` and `PatternFeedback` rows at **`min(30 days, max(tenant.retention_days, 7))`**. | Pattern events do not define a separate hold table. `apply_pattern_retention` checks `protected_evidence_paths(session, tenant_id)` and preserves any clip/event whose file path is covered by an existing footage hold (`held` count); otherwise no exception applies and the clip unlinks (`chmod 0640` then `unlink`) at the `<= 30`-day cutoff. |
| **`face_recognition_logs`** (encrypted `log:` crops) | Deduplicated face sightings (`<faces_dir>/<tenant_id>/log/*.jpg.enc`, encrypted under `face-media-v1`). | `30 days` (`SIGHTINGS_TTL` in `sentinel/faces/persist.py`), or earlier upon identity erasure / consent withdrawal. | Rows with `legal_hold = True` are skipped by the 30-day purge. If the underlying person is erased (`erase_identity`), non-held logs and crops are deleted while `legal_hold = True` rows retain their evidentiary crop and pseudonymize the record (`known_face_id = NULL`). |

---

## 6. Evidentiary Interpretation & Backups

`verified: true` on an `EvidenceReceipt` or a valid Ed25519 manifest proves that the bytes currently stored on disk match the SHA-256 digest Sentinel recorded when the clip was finalized on that appliance. It does not independently establish camera physical placement, wall-clock synchronization (use authenticated NTP), operator conduct, uninterrupted physical custody, or legal admissibility under a jurisdiction's rules of evidence.

Always back up and restore `/mnt/sentinel-data/analytics/sentinel.db` and `/mnt/sentinel-data/clips` together; restoring one without the other will legitimately surface missing files or receipt mismatches. Note that databases migrated to Sentinel 3.0 (migrations `012` through `014`) cannot be opened by Sentinel 2.4.x — always create a full backup prior to upgrading.

## Lossless Annex-B GOP Provenance, Forward-Secure RoT & Detached Quorum (`sentinel/provenance/`)

Sentinel 3.0 further hardens pre-ingestion and post-compromise custody via lossless IDR-aligned Annex-B GOP ring recording (`ffmpeg -c:v copy`), GOP-chained SEI watermarks, ORT-CUDA 8x8 DCT double-quantization splice forensics (`scripts/train_gop_forensics.py`), capability-probed TPM 2.0 / forward-ratcheted `KeyVault`, detached Ed25519/WebAuthn dual-owner quorum signatures (`DetachedApprovalSignature`), TensorRT `.engine` HKDF-HMAC verification, and O(1) per-tenant HKDF KEK crypto-shredding. See [engineering/ALLSTAR_TOP3_ARCHITECTURE.md](engineering/ALLSTAR_TOP3_ARCHITECTURE.md) for complete mathematical and API specifications.
