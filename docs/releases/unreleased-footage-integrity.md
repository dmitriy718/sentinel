# Footage Integrity and Owner Dual Control — Release Notes (unreleased)

Status: unreleased. Version number to be assigned at release (see "Versioning").

Recorded footage is evidence. This release makes it read-only to every user
once Sentinel has processed it, and limits changes to tenant owners with
two-owner sign-off.

## Rules

| Rule | Behavior |
|---|---|
| Who can change footage | Active users with role `owner` in the tenant |
| Admins, viewers, platform admins | Read-only for footage |
| Approvals | 1 if the tenant has one owner; otherwise any two different owners |
| Requester | Counts as the first approval |
| Request expiry | 72 hours |
| Retention | Minimum 7 days; shortening takes effect 7 days after approval |
| Protected evidence | Incident-linked and escalated clips are never removed by retention |

## API changes (breaking)

| Endpoint | Before | Now |
|---|---|---|
| `DELETE /api/privacy/delete-all` | Immediate wipe, also deleted audit log | `202` change request; audit log kept |
| `DELETE /api/incidents/{id}` | `204`, any writer | `202` change request (owner) |
| `DELETE /api/cameras/purge/deleted` | `200`, any writer | `202` change request (owner) |
| `POST /api/s3-archive/reclaim` | Immediate, `older_than_days ≥ 0` | `202` change request, `≥ 7` |
| `POST /api/settings/toggle/clip-saving?enabled=false` | Immediate | `202` change request (owner) |
| `PUT /api/settings/system` shorter `retention_days` | Immediate, min 1 | `pending_change` returned, min 7 |
| `POST /api/admin/toggle/save-clips?enabled=false` | Platform admin, any tenant | `403` |
| `POST /api/preroll/cameras/{id}/push`, `/clear` | Any user | Removed |
| `POST /api/trust/sign` | Signed arbitrary bytes | Removed; use `POST /api/trust/sign/alert/{id}` |
| `POST /api/audit/chain/record` | Any user appended | Removed |
| `GET /api/alerts/{id}/receipt` | Wrote missing hash | Read-only; `recorded_sha256` may be `null` |

| `POST /api/sso/providers` | Owner or admin; `default_role` could be `owner` | Owners only; `default_role` is `viewer` or `admin` |
| SSO sign-in | Linked any existing account by email | Never signs in to owner or platform-admin accounts |
| `POST /api/admin/users` with `role=owner` | Any tenant, any time | Only when the tenant has no active owner |
| `DELETE /api/admin/users/{id}` on an owner | Allowed | `403` if it would leave exactly one owner |

New: `GET /api/footage/changes`, `POST /api/footage/changes/{id}/approve`,
`POST /api/footage/changes/{id}/reject`.

## Execution safety

Approved changes move to `executing` before any irreversible step. A request
left in `executing` (for example after a crash) is never retried
automatically; it needs operator review. Escalating an alert permanently
protects its footage from retention (`alerts.evidence_protected_at`).

## Operator actions

1. Apply database migration 011 (automatic at API start). It creates the
   change-request tables and, if needed, rebuilds `merkle_audit_blocks` with
   per-tenant sequence numbers and append-only triggers. Existing block hashes
   are preserved.
2. Install the updated `systemd/sentinel-api.service`. It adds
   `ReadOnlyPaths=/mnt/sentinel-data/clips -/mnt/sentinel-data/timelapses`.
   `/mnt/sentinel-data/clips` must exist before the API starts.
3. Create `/mnt/sentinel-data/faces` (owned by the service user). New face
   enrollment images go there; existing ones remain readable in clip storage.
4. Restart the alert worker. It executes approved changes about once a minute.
5. Docker Compose deployments still mount the full data volume read-write in
   the API container. The application-level controls apply, but the
   file-system lockdown is systemd-only in this release.

## Versioning

The API changes above are breaking for integrations that called the removed or
changed endpoints. Choose between a minor (2.4.0) and a major (3.0.0) release
before publishing; `sentinel/version.py` is unchanged in this change set.
