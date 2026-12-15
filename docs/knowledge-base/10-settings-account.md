# Settings: Account Information, Roles & Privacy Export

## What is the Account tab?
The **Account** tab (`Settings > Account`) displays protected deployment, licensing, and user-role metadata alongside dynamic host hardware telemetry. Protected fields remain read-only in the browser so subscription entitlements, device licensing, and tenant boundaries cannot be altered accidentally.

## Protected Information & Role Boundaries

| Field | Example | Governance & Role Scope |
|-------|---------|-------------------------|
| **Business Name** | `"Acme Hardware"` | Tied to your tenant record and commercial agreement. |
| **Subscription Tier** | `"Basic"`, `"Pro"`, `"Enterprise"` | Governs licensed camera count, specialist modules, and storage quota. |
| **Storage Quota** | `"100 GB"` | Deployment-managed cap paired with physical disk headroom checks. |
| **User Email** | `"owner@acme.com"` | Unique authenticated login identity. |
| **User Role** | `"Owner"`, `"Admin"`, `"Viewer"` | Enforces strict server-side authorization across footage, biometrics, and calibration. |

### What Each Tenant Role Can Do in Sentinel 3.0
- **Owner** — Full tenant governance: requests and approves **Footage Changes** (dual-owner quorum when 2+ owners exist), promotes/removes owners, completes **People** biometric policy & site jurisdiction setup, views **owner-only 30-day face sightings**, acknowledges US employee-monitoring notices, uploads EU/EEA/UK PDF DPIAs, approves or rolls back **Early Warning** site calibrations, and downloads the **owner-only tenant privacy export** (`GET /api/privacy/export`). SSO cannot provision or sign into Owner accounts.
- **Admin** — Operational management: adds cameras, configures zones/profiles (subject to owner approval when reducing existing coverage), views **Analyst** mode in Live View (including resolved face names), manages the **Signed Release Roster** and identity linking/merging/erasure, seconds single-owner biometric expansion requests, labels Early Warning events, edits stage SOP playbooks, and proposes site calibrations. Admins **cannot** delete/shorten footage, view the face Sightings timeline, approve calibrations, or export tenant-wide privacy archives.
- **Viewer** — Read-only shift monitoring: watches Live View in **Guard** or **Cinematic** mode (generic `Known` / `New` face cards only, no names, and no shadow-mode Early Warning scores), reviews non-shadow alerts and incidents, and reads readiness status.

*(Note: **Platform Administrator** authority is separate and covers appliance-level detector installation, without granting rights to delete tenant footage, approve Early Warning calibrations, or bypass biometric gates.)*

## Owner-Only Privacy Export & Data Wipe
- **Export tenant data (`GET /api/privacy/export`)** — Streams a bounded-memory JSON record (`sentinel-privacy-export-v2`) of tenant metadata, users, cameras, zones, alerts, incidents, biometric metadata, and audit entries exclusively to active **Owners**, automatically redacting password hashes, tokens, and encrypted secrets.
- **Delete all tenant data (`DELETE /api/privacy/delete-all`)** — Submits a `tenant.wipe_footage` request into **Settings > System > Footage Changes**. After owner quorum approval, `alert_worker` removes operational records and media while preserving `AuditLog` and `merkle_audit_blocks` so the wipe authorization stays provable.

## Dynamic About & Host-Bound Device ID
At the bottom of the Account tab, **About** reports:
- Running Sentinel 3.0 API version.
- Live hardware summary detected from the appliance (CPU, NVIDIA GPU model and VRAM, system RAM, and Jetson Orin device string where applicable).
- Stable host-bound licensing identity derived from `/host/machine-id` (`SHA-256("sentinel-device:<host_machine_id>")[:16].upper()`), which persists across Docker container upgrades (a 7-day grace window applies when re-issuing legacy 2.x container-bound licenses).

## Troubleshooting

| Issue | Fix |
|-------|-----|
| My role is **Admin**, why can't I export privacy data, view Sightings, or approve a calibration? | By design in Sentinel 3.0, tenant-wide privacy exports, biometric Sightings timelines, footage reductions, and calibration approvals require an active **Owner** account. |
| How do we add a second Owner for dual control? | An existing Owner opens **Settings > System > Footage Changes > Owners** and clicks **Make owner** next to an active tenant user (approved by existing owner quorum). |
| License warning after upgrading from 2.x Docker | Sentinel 3.0 binds Device IDs to `/host/machine-id` so container rebuilds no longer rotate IDs. Send the new Device ID to Horizon support within the 7-day grace period for a re-issued license. |
