# Internal Escalation Procedures (Sentinel 3.0)

## 1. Severity classification

| Severity | Trigger Criteria | Mandatory Immediate Action |
|---|---|---|
| **S0 — Security, Biometric Compliance & Evidence Integrity** | Suspected cross-tenant visibility; unconsented face crop/embedding capture on a closed-gate or `public_facing` camera; Merkle audit chain tamper error; `encryption.key` or credential disclosure; model SHA-256 mismatch (`ModelManager`, `FaceModelError`, `PoseModelError`) on unmodified storage; or contested dual-owner lockout / suspected insider evidence destruction. | Contain exposure **without** deleting logs, SQLite files, or Merkle blocks. Capture sanitized diagnostics and page Security + Engineering On-Call immediately. |
| **S1 — Safety, Welfare & Full Outage** | All camera monitoring down; persistent `gpu_unavailable` on certified hardware; repeated durable alert/pattern loss; `person_down` welfare alerts failing to dispatch on an enabled camera; corrupted `sentinel.db` or stuck `executing` footage wipe; or repeated thermal shutdown / hardware damage risk. | Preserve logs and database state, notify customer incident contact, and initiate rehearsed recovery or hardware swap with Engineering On-Call. |
| **S2 — Degraded Service** | Single camera or Camera Bridge offline; `redis-transient` down (Live View / Face service degraded while core YOLO alerting works); `PoseEngine` circuit breaker repeatedly opening; deferred `vacuum_after_012` blocked by low disk space; or growing Redis stream consumer lag. | Gather subsystem status (`/api/system/info`, `/api/faces/status`, `/api/patterns/status`), isolate the single failing variable, and escalate to L2/L3 Engineering if unresolved within the support window. |
| **S3 — Standard / Advisory** | Routine camera profile/zone setup, shadow-mode review, Platt/IRLS calibration questions, license renewal before expiry, or minor UI/documentation defects. | Handle through standard ticket queue with documented change log. |

---

## 2. Dual-owner change request & governance escalations

Sentinel 3.0 treats camera footage and coverage rules as tamper-evident evidence governed by **two-owner dual control** (`sentinel/footage/`). Support staff will encounter requests from users asking Horizon to "push through" or "unlock" a `202 pending_approval` change. Follow these rules strictly:

1. **Never bypass dual control in SQLite or on disk**:
   - Support engineers are **strictly prohibited** from editing `footage_change_requests`, `footage_change_approvals`, `tenants.retention_days`, or `users.role` via `sqlite3`, and from manually deleting clips in `/mnt/sentinel-data/clips`.
   - Note that even `platform_admin` accounts cannot collapse two-owner quorums by design.
2. **Routine impatient requests (e.g., skipping the 7-day `retention.decrease` wait or 24-hour single-owner biometric cooling-off period)**:
   - Decline politely and explain the product safeguard: retention reductions enforce a mandatory 7-day post-approval delay (and 7-day minimum retention floor) to protect incident evidence, and single-owner biometric scope expansions (`faces.auto_enroll.enable`, `faces.camera.audience`, `faces.camera.enable`) require either an active `admin` second approver or owner re-confirmation after 24 hours.
3. **Compromised owner account or hostile `owner.remove` / `tenant.wipe_footage` attempt**:
   - Guide any remaining legitimate `owner` to immediately call `POST /api/footage/changes/{request_id}/reject` (or click **Reject / Stop** in the dashboard). Any single active owner can veto an `approved` request still inside its 7-day execution delay, and rejecting an `owner.remove` blocks re-filing that removal for 7 days.
   - Rotate credentials / revoke sessions for the suspected compromised account and escalate as **S0**.
4. **Genuine co-owner unavailability / legal succession deadlock (e.g., departed or incapacitated second owner leaving only one active owner unable to reach 2-owner quorum)**:
   - Escalate to **Horizon Security & Legal Governance** (never handle ad-hoc in L1/L2 support).
   - Legal/Security must verify corporate authority in writing against the customer contract before authorizing any break-glass account succession procedure on the customer's on-premises appliance.

## 3. Biometric erasure & legal-hold escalations

- Verified subject erasure requests (`DELETE /api/faces/identities/{face_id}`) queue for 7-day execution so a single actor cannot silently purge audit trails, while allowing an owner veto **only** under a recorded statutory exception (`legal_hold`, `statutory_retention`, or `unverifiable_identity`).
- If a customer reports incomplete erasure or needs guidance on legal-hold pseudonymization, escalate to **Privacy & Engineering On-Call (S1/S0)**—never manually edit `known_faces` or `/mnt/sentinel-data/faces` files outside the audited erasure pipeline.

## 4. Handoff requirements & communication guardrails

Every escalation handoff must include:

- all required facts from [`02-common-issues.md`](02-common-issues.md)
- sanitized support bundle + `GET /api/system/info`, `GET /api/faces/status`, and `GET /api/patterns/status` JSON outputs (stored only in the restricted incident channel)
- exact chronological commands/actions already taken and their verbatim outputs
- current customer impact, active runtime mitigations (e.g., `faces.enabled: false`, `patterns.enabled: false`, `inference.tracker: centroid`), and verified backup/rollback readiness
- the specific engineering or governance decision required next

**Communication guardrails:** Never promise an uncontracted SLA, universal FPS/latency/accuracy percentage, Early Warning lead-time guarantee, demographic-parity certification, or legal/regulatory conclusion that has not been formally verified and approved in writing.
