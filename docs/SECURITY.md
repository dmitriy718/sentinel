# Sentinel Security Guide

## Deployment boundary

Sentinel is local-first. Bind the native development server to loopback whenever
possible. Expose a production device only through the TLS reverse proxy and a
trusted site network or VPN. Do not port-forward the API directly to the public
Internet.

## Secrets and credentials

- Use a unique administrator email and a strong password.
- Store JWT, camera encryption, provider, and license secrets outside source
  control with service-only permissions.
- Supply bootstrap passwords through a prompt or standard input, never command
  arguments.
- Rotate a credential immediately if it appears in a log or support artifact.
- Back up the secret directory with the database; encrypted camera credentials
  cannot be recovered without the matching key.

## Authentication and authorization

Access tokens are short-lived. Refresh sessions are rotated and revocable.
Logout and password changes invalidate session state. Every data and media route
must apply role and tenant ownership checks. Platform administration is a
separate explicit privilege, not inferred from an ordinary tenant role.

Never publish clips as unprotected static files. Browser streams use short-lived,
purpose-bound tickets.

The AI Vision live view (`/ws/live/{camera_id}`) uses single-use `live`
tickets that are refused while Redis is down, accepts only same-origin or
allowlisted browser Origins, re-validates the user, role, token version,
session and camera tenant every 60 s and immediately after sign-out, password,
role or deactivation changes, enforces per-camera, per-process and per-user
caps, ends at access-token expiry (12 h maximum), and audits connect and
disconnect. Live frames are held only in the non-persistent `redis-transient`
instance. Face packets carry identity ids only; names are added per socket for
owner/admin sessions in Analyst mode.

## Network sources and outbound integrations

Camera URLs and webhook targets are untrusted input. Keep SSRF validation,
redirect rejection, DNS/IP checks, timeouts, response limits, and URL
credential redaction enabled. Configure only required outbound notification
providers.

## Containers

Services run non-root with read-only roots, dropped capabilities,
`no-new-privileges`, bounded tmpfs, and explicit memory ceilings. The one-shot
data initializer receives only the filesystem permissions needed to prepare the
volume. Base images and production Python packages are pinned.

## Models and updates

Inference accepts only explicitly provisioned artifacts with matching
`.sha256` and `.provenance.json` sidecars. Treat models as executable
supply-chain inputs. Verify origin, declared license, acquisition method,
checksum, and target compatibility. Review dependency audits and container
scans before release.

The hardware-aware installer accepts only catalog entries pinned to an HTTPS
Ultralytics GitHub release. Downloads are streamed with a timeout and maximum
size into a temporary file, then rejected unless both the exact expected byte
count and SHA-256 digest match. Replacement and configuration updates are
atomic. Recommendation and apply endpoints require platform-admin privilege,
and successful changes are audit logged. Inference never downloads a missing
model on its own.

Sentinel is distributed under AGPL-3.0-or-later because the default
Ultralytics runtime and model assets use that license. A closed-source
distribution must document compatible commercial rights before release.

## Production introspection and support

Interactive OpenAPI and ReDoc routes are disabled when
`SENTINEL_ENVIRONMENT=production`. Keep the API behind the authenticated
dashboard and TLS proxy.

Support bundles use an explicit allow-list and exclude secrets, logs, database
rows, URLs with credentials, frames, clips, biometrics, plates, and evidence.
Review even a sanitized archive before transmitting it.

## Reporting

Security issues should be reported privately to the Horizon Services support
contact configured for the deployment. Do not include live customer footage,
credentials, database files, or tokens in an unencrypted issue report.

This file documents controls; it is not a claim of certification or an
independent penetration test.
