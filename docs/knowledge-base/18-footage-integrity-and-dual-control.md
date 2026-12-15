# Footage Integrity, Immutability & Dual-Owner Control

## Overview
Sentinel 3.0 treats recorded video clips and evidence metadata as tamper-evident operational records. Once finalized by the recording worker, clips are locked read-only at the filesystem and container boundaries, anchored in an append-only per-tenant Merkle hash chain, and protected by **Owner-only governance** with mandatory **two-owner dual control** whenever a tenant has two or more active Owners.

---

## 1. Immutable Footage Lock After Ingest

1. **Atomic write & chunked SHA-256 digest:** The recording pipeline writes each MP4 clip and JPEG thumbnail atomically and computes its SHA-256 hash in bounded 1 MiB chunks before marking `recording_status = "ready"`.
2. **POSIX `0440` read-only file lock:** Immediately upon finalization, `_seal_clip` locks the regular `.mp4` and `.jpg` files on disk to mode **`0440` (`r--r-----`)** so neither ordinary service processes nor accidental overwrites can mutate finalized bytes.
3. **Merkle audit sealing (`footage.sealed`):** Every finalized clip appends a `footage.sealed` block (`alert_id`, `clip_id`, `sha256`, `size_bytes`, filename) to the tenant's per-tenant Merkle hash chain.
4. **API container read-only mount lockout:** The FastAPI `api` service mounts `/mnt/sentinel-data/clips` and `/mnt/sentinel-data/timelapses` **read-only** (`read_only: true` Docker Engine 26+ volume subpaths; `ReadOnlyPaths=` under `systemd`). Face thumbnails (`/mnt/sentinel-data/faces`) and DPIA PDFs (`/mnt/sentinel-data/pattern-dpia`) live in separate sibling directories so the web API never holds write permissions to clip storage.
5. **Read-only, tenant-isolated pre-roll buffer:** In-memory pre-roll frames are scoped strictly to the authenticated user's tenant (`404` cross-tenant) with all external frame-push and buffer-clear endpoints removed.

### Retention Tiers & Permanent Legal Holds
- **7-day minimum retention floor & dual-timestamp check:** Daily retention cleanup clamps effective retention to **`max(tenant.retention_days, 7)`**, skips symlinks unconditionally, and deletes an aged clip **only when both** its filesystem modification time (`st_mtime`) **and** its `YYYY-MM-DD` recording-date directory are older than the cutoff. Every cleanup run writes an audited `retention.run` Merkle block.
- **Permanent Incident & Escalation hold (`alert_clips`):** Standard alert clips and alert-backed Early Warning clips (`alert`, `critical`, `welfare`, and calibrated `early_warning`) are **permanently exempt** from daily retention and emergency disk cleanup whenever linked to an **Incident** or marked **`Escalated`** (`evidence_protected_at` latches permanently on first escalation). Releasing an Incident hold requires dual-owner `incident.delete` approval.
- **Short-lived diagnostic clips (`pattern_event_clips`) & face sightings:** Early Warning **shadow-mode** and uncalibrated **timeline-only** clips expire with their `PatternEvent` rows at **`min(30 days, max(tenant.retention_days, 7))`** unless covered by an existing footage hold. Owner-only face sighting logs expire at **30 days** unless marked `legal_hold = True` (which preserves the encrypted crop in pseudonymized form even if the subject's identity is erased).

---

## 2. Single-Owner vs. Dual-Owner Sign-Off Workflow

### Strict Owner-Only Authority
- Only active tenant **Owners** (`role == "owner"`) can request, approve, or reject footage and coverage reductions under **Settings > System > Footage Changes** (`/api/footage/changes`).
- **No Admin, Platform-Admin, or SSO bypass:** Tenant `Admin` and `Viewer` users have read-only status for footage mutations. Appliance-level `Platform Administrators` cannot delete tenant clips, shorten tenant retention, or turn off clip saving (`POST /api/admin/toggle/save-clips` can only *enable* saving), and cannot deactivate an Owner if that would collapse a multi-owner tenant down to a single Owner. Single Sign-On (SSO) cannot provision or sign into Owner accounts.

### Quorum & Waiting-Period Matrix

Protective changes — **lengthening** retention, turning **Save Alert Clips** on, adding a new detection zone, turning face recognition or auto-enrollment **off**, revoking a biometric release, or turning Early Warning **off / into Shadow mode** — apply **immediately** without delay.

Actions that delete data, shorten retention, reduce camera coverage, change Owner membership, or expand biometric capture create a tracked `FootageChangeRequest` (`HTTP 202 Accepted`, expiring after **72 hours** if unapproved):

| Change Category | Examples | Single-Owner Tenant (`1` Owner) | Multi-Owner Tenant (`2+` Owners) | Post-Approval Waiting Period |
|---|---|---|---|---|
| **Shorten clip retention** | Lowering `Clip Retention Days` (minimum `7` days) | 1 Owner request/sign-off | **2 distinct active Owners** | **7 days** after approval before shorter retention runs |
| **Destructive footage & data ops** | Turn off `Save Alert Clips`, delete an Incident, purge deleted cameras, reclaim S3-archived local clips (`>= 7` days old), full tenant privacy wipe | 1 Owner sign-off | **2 distinct active Owners** | Executed by `alert_worker` (~1 min) once quorum passes |
| **Coverage-reducing camera/zone edits** | Delete/narrow/disable a zone, replace/delete/switch profiles, edit/delete schedules, delete a camera, turn off `Detect All`, lower motion sampling | 1 Owner sign-off | **2 distinct active Owners** | Immediate upon quorum |
| **Promote an Owner** | `Make owner` on an active non-platform-admin user | 1 Owner sign-off | **2 distinct active Owners** | Immediate upon quorum (revokes target sessions to refresh role) |
| **Remove an Owner** | `Remove owner` (at least 1 Owner must remain; demotes user to `Viewer`) | Blocked (cannot remove sole Owner) | Target consents: remaining quorum; Unconsented: quorum of *other* Owners | Immediate if target consents; **7-day delay** if unconsented (target can **Stop** it) |
| **Expand biometric face capture** | Enable camera face recognition, set audience to `Employees only` / `Consented people only`, enable US auto-enrollment | **Owner + active Admin** approval, OR **Owner Re-confirm after 24 hours** | **2 distinct active Owners** | Immediate after 2nd person approves; **24-hour cooling-off** for solo-owner re-confirm |

### Approving, Stopping, and Worker Quorum Re-Verification
1. Open **Settings > System > Footage Changes** (a notification banner also alerts active Owners whenever pending requests exist).
2. A second Owner clicks **Approve** to satisfy quorum, or any active Owner clicks **Reject** (while `pending`) or **Stop** (during a 7-day post-approval waiting window) to cancel the change.
3. Immediately before executing any due request, `alert_worker` **re-verifies quorum against currently active Owners** (accounting for any Owner added or deactivated during a 7-day wait) and transitions `approved -> executing` atomically without auto-retrying partial destructive wipes.
4. **Owner-only Privacy Export (`GET /api/privacy/export`)** streams the tenant's redacted JSON metadata record strictly to active Owners (`403` for Admins/Viewers). Even after a dual-owner `tenant.wipe_footage` execution, Sentinel preserves `AuditLog` and `merkle_audit_blocks` so the wipe authorization itself remains verifiable.

---

## 3. Verifying Evidence Receipts & the Merkle Audit Chain

### Step 1: Verify an Individual Clip (`Evidence Receipt`)
- In **Alerts**, open the alert and run **Evidence Receipt** (`GET /api/alerts/{alert_id}/receipt`).
- Sentinel re-reads the on-disk `.mp4` file inside `storage.clips_dir` in 1 MiB chunks and compares `observed_sha256` against `recorded_sha256`. Receipt verification is strictly read-only and never backfills missing hashes (`verified: false` if a legacy file lacked a finalization hash or if bytes differ).

### Step 2: Verify the Per-Tenant Merkle Hash Chain
- Every sensitive state change, clip seal, retention run, footage request/approval, biometric lifecycle event (using pseudonymous `HMAC-SHA256` `subject_ref` tokens with zero PII), and Early Warning write appends an atomic block to `merkle_audit_blocks` (`sequence_number = 1..N`, anchored to `prev_hash = "0" * 64`). SQLite `BEFORE UPDATE` and `BEFORE DELETE` triggers block in-place edits or row deletions.
- Call **`GET /api/audit/chain/verify`** to validate genesis anchoring, contiguous `1..N` sequence numbering (detecting deleted blocks as well as altered payloads), `prev_hash` links, and recomputed canonical SHA-256 block digests.

### Step 3: Hardware Root of Trust Signatures & Epoch Seals
- **Signed Clip Manifests (`POST /api/trust/sign/alert/{alert_id}`):** Sentinel's `HardwareRootOfTrust` Ed25519 key (reporting TPM 2.0 `/dev/tpmrm0` and NVIDIA Tegra secure-boot fuse posture) signs an evidence manifest **only** when the clip belongs to your tenant, is `ready`, and currently matches its recorded on-disk SHA-256 (`409 Conflict` if altered). External reviewers verify manifests with `GET /api/trust/public-key` or `POST /api/trust/verify`, and can inspect H.264 SEI NAL bitstream watermarks via `POST /api/audit/chain/watermark/verify`.
- **Merkle Epoch Seals (`POST /api/audit/chain/seal` & `GET /api/audit/chain/proof/{seq}`):** Owners and Admins can seal a sequence range into an Ed25519-signed binary Merkle root and export cryptographic inclusion proofs for individual audit blocks.

> **Evidentiary & backup discipline:** Cryptographic digest and signature verification proves byte integrity against what Sentinel recorded at finalization on the appliance; pair it with authenticated NTP time sync and documented site chain-of-custody procedures. Always back up and restore `sentinel.db` and `/mnt/sentinel-data/clips` **together** (and take a mandatory pre-upgrade backup before Sentinel 3.0 migrations `011`–`013`, which cannot be opened by 2.x binaries).
