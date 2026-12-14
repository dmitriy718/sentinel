# Settings: System

The System tab contains the Readiness Center, hardware-aware detector
recommendation, pipeline controls, detection sensitivity, selected
model/precision/input size, edge resource mode, clip retention, tenant
timezone, continuity status, and safe diagnostic exports.

## Readiness Center

Readiness checks the local database, Redis, model integrity/provenance, tenant
camera heartbeats, and storage headroom. It is stricter than a green API
liveness light. The continuity line reports pending and quarantined work
without showing event payloads. Installers can download a commissioning report
or sanitized support bundle from the same card.

## Hardware-Aware AI

Platform administrators see the detected architecture, GPU, accelerator
memory, system memory, current detector, and a recommendation adjusted for the
enabled-camera count. **Install & Apply** downloads only an allow-listed pinned
artifact, checks the exact size and SHA-256 digest, writes provenance, updates
configuration, records an audit event, and requests a clean inference restart.

A larger general detector does not supply specialist ALPR, face, weapon,
smoke/fire, parking, queue, checkout, or loitering modules.

## Safe tuning

- **Confidence threshold**: higher values reduce detections and may miss real
  events; lower values increase sensitivity and false positives.
- **Model**: compact models generally need less memory and compute. Accuracy
  must be evaluated on the site's footage rather than inferred from size alone.
- **Precision**: FP16 is the recommended compatible NVIDIA GPU path. FP32 is
  the portable CPU posture. INT8 requires a calibrated target-specific
  TensorRT engine. FP8 is not selectable in Sentinel 2.3 even when the GPU has
  FP8 hardware; see [Models and Precision](14-ai-models-and-precision.md).
- **Input size**: larger inputs can help small-object detection while increasing
  latency and memory.
- **Edge resource mode**: Efficiency reduces frame sampling, Balanced is the
  default, and Detail uses available headroom. Thermal protection can always
  reduce sampling further.
- **Retention**: longer retention consumes more storage and must be sized using
  actual clip creation rates. The minimum is 7 days. Lengthening retention
  applies immediately; shortening it is a footage change (see below).

## Footage changes need owner sign-off

Recorded footage is evidence and is locked once Sentinel finishes processing
it. Only tenant **owners** can change it; admins and viewers have read-only
access, and platform administrators cannot change a tenant's footage. When a
tenant has two or more owners, a second, different owner must approve each
change. Requests expire after 72 hours if not approved.

These actions create a request in **Settings → System → Footage Changes**
instead of taking effect immediately:

| Action | After approval |
|---|---|
| Shorten retention | Takes effect 7 days after approval |
| Turn off Save Alert Clips | Applied by Sentinel within about a minute |
| Delete all tenant data (privacy) | Footage and data removed; the audit trail is kept |
| Delete an incident | Its clips lose retention protection |
| Purge deleted cameras | Camera records removed |
| Reclaim archived clip storage | Local copies older than at least 7 days removed |

Changes that can reduce what cameras record also need owner approval:
deleting or narrowing zones, profile and schedule changes, removing a camera,
turning off detect-all, and frame-sampling changes. Owners add or remove other
owners from the same card; removing an owner without their consent waits 7
days.

Any owner can stop an approved change before it is applied. Every request,
approval, and execution is recorded in the tamper-evident audit chain.
Incident-linked and escalated clips are never removed by automatic retention.

Model and inference changes require a compatible artifact with verified
checksum and provenance records and require inference restart. The dashboard
reports that requirement. Runtime will not download one silently.

Change one control at a time. Test both day and night scenes, record resource
use and missed/false events, and retain a rollback value.

## Troubleshooting

| Issue | Action |
|---|---|
| A model is unavailable | Ask an operator to provision and verify the artifact, checksum, and provenance. |
| INT8 is rejected | Supply a calibrated target-specific TensorRT engine. |
| Inference slowed | Restore the prior model/input, then inspect camera resolution, CPU/GPU, RAM, and temperature. |
| Disk is filling | Request shorter retention (owner approval), review clip rate/resolution, and expand approved storage if needed. |
| A field is read-only | It is deployment- or license-managed; use the verified support contact in Account. |
