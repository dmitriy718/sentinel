# Footage Integrity and Owner Dual Control — Design

Status: approved by product owner 2026-12-13 (rules agreed in conversation).

## Intent

Camera footage is evidence. No user may create, alter, or destroy footage or
footage-derived evidence. Only tenant owners may change footage, and when a
tenant has two or more owners a second, different owner must sign off before
anything changes. Once Sentinel has processed footage and it is visible to a
user it is read-only and verifiable. Sentinel's automatic retention cleanup is
allowed but must be hardened against manipulation.

## Rules (agreed)

| Rule | Value |
|---|---|
| Who may request/approve footage changes | `role == "owner"`, active, same tenant |
| `admin` role | treated as viewer for footage (no request/approve) |
| Platform admin | cannot change a tenant's footage (no bypass) |
| Approvals required | 1 if tenant has ≤1 active owner, else 2 distinct owners (any two) |
| Requester | counts as the first approval |
| Pending request expiry | 72 hours |
| Retention minimum | 7 days (API validation and enforced again at deletion time) |
| Retention decrease | dual control + takes effect 7 days after approval |
| Retention increase | immediate (write access) |
| Incident-linked or escalated clips | never deleted by retention |
| Retention runs | recorded in the hash-chained audit trail |
| Finalized clip | SHA-256 recorded at finalization; viewing never writes it; file made read-only (0440) |

## Approaches considered

1. App-level rules only — simplest; a compromised API can still delete files.
2. **App-level rules + API process locked out of footage files (chosen).** The API
   only records and approves change requests; the alert worker (which already
   owns recording finalization and retention) re-verifies approvals and executes.
   systemd gives the API read-only access to clip and timelapse storage.
3. Option 2 + S3 Object Lock WORM — deferred; Sentinel has no uploader yet.

## Design

### Change requests (new)
- Tables `footage_change_requests` and `footage_change_approvals`
  (migration 011, also created by `create_all`).
- Actions (registry in `sentinel/footage/changes.py`):
  - `retention.decrease` `{retention_days}` — delay 7 days.
  - `recording.disable_clip_saving` `{}`.
  - `tenant.wipe_footage` `{}` — former `DELETE /api/privacy/delete-all`.
  - `incident.delete` `{incident_id}`.
  - `camera.purge_deleted` `{}`.
  - `storage.reclaim_archived` `{older_than_days ≥ 7}`.
- States: `pending → approved → executing → executed | failed`, `pending|approved → rejected`, `pending → expired`. `executing` is never retried automatically.
- Existing endpoints that performed these actions now create a request and
  return **202** `{status: "pending_approval" | "approved", change_request: {...}}`.
- New router `/api/footage/changes`: list (any tenant user, read-only),
  `POST /{id}/approve`, `POST /{id}/reject` (any owner; also stops an approved
  change that has not executed). Only one open `retention.decrease` per tenant.
- Executor `run_due_footage_changes(engine, config)` runs in the alert worker loop.
  At execution it re-counts approvals from users who are *currently* active
  owners of the tenant and requires `max(snapshot, min(2, current_owner_count))`.
  Expired pending requests are marked `expired`.
- Every create/approve/reject/cancel/execute/fail is appended to the Merkle chain.

### Owner identity protections (added after review)
- SSO cannot provision owners (`default_role` ∈ {viewer, admin}) and cannot sign
  in to existing owner or platform-admin accounts. Only owners configure SSO.
- Platform admins may create a tenant's first owner only, and cannot deactivate
  an owner when that would leave exactly one owner.
- Escalation sets `alerts.evidence_protected_at` once; retention honors it even
  if the status changes later.

### Removed user mutation/forgery paths
- `POST /api/preroll/cameras/{id}/push` and `/clear` removed (pre-roll is read-only to users).
- `POST /api/trust/sign` (arbitrary bytes) removed; replaced by
  `POST /api/trust/sign/alert/{alert_id}` which signs only a tenant's stored clip
  after verifying the on-disk hash matches the recorded hash.
- `POST /api/audit/chain/record` removed; the chain is written only by Sentinel.
- `GET /api/alerts/{id}/receipt` no longer writes a missing hash (reports unverified).
- Platform-admin `POST /api/admin/toggle/save-clips` may only enable.
- Wipe no longer deletes the tenant `AuditLog`.

### Audit chain hardening
- Uniqueness becomes `(tenant_id, sequence_number)` (fixes second-tenant failure).
- SQLite triggers reject `UPDATE`/`DELETE` on `merkle_audit_blocks`.
- Verification starts at the genesis hash and requires contiguous sequence numbers from 1.
- `append_block(..., commit=False)` lets callers append inside their transaction.
- Clip finalization appends `footage.sealed` with the clip SHA-256.

### Retention hardening
- Effective retention `max(tenant.retention_days, 7)`.
- Only regular, non-symlink files are considered; the legacy `faces/` subtree is skipped.
- A file is old only if **both** its mtime and its `YYYY-MM-DD` folder date are older than the cutoff.
- Protected set = incident-linked **and** escalated alerts' clip/thumbnail paths.
- Each tenant run appends `retention.run` (effective days, deleted count).

### File-system lockdown
- New `storage.faces_dir` (default `/mnt/sentinel-data/faces`) for face enrollment
  images so the API no longer writes inside clip storage. Legacy paths still served.
- Finalized clips and thumbnails are chmod 0440 by the recorder after hashing.
- `systemd/sentinel-api.service`: `ReadOnlyPaths=/mnt/sentinel-data/clips /mnt/sentinel-data/timelapses`.

### Dashboard
- Settings: retention minimum 7; saving a decrease or disabling clip saving shows
  "awaiting owner approval"; a "Pending footage changes" panel lists requests with
  Approve/Reject for owners.

## Non-goals / follow-ups
- Docker Compose read-only clip mount (needs volume subpath support; operator decision).
- Zone/profile/schedule/detect-all changes that affect *whether* recording triggers.
- S3 Object Lock / offsite WORM.
- Thumbnail hashing in receipts.
