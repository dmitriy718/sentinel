# Internal Escalation Procedure

## Severity

- **S0 Security/Data**: suspected cross-tenant exposure, credential disclosure,
  active compromise, or evidence integrity failure. Contain exposure without
  destroying evidence and escalate immediately.
- **S1 Safety/Outage**: all monitoring unavailable, repeated alert loss,
  corrupted database, or thermal/hardware risk. Preserve evidence and initiate
  recovery.
- **S2 Degraded**: one camera/integration unavailable, growing event lag, or
  severe performance regression.
- **S3 Normal**: configuration, usability, documentation, or isolated
  non-critical defect.

## Handoff

Include the required facts from `02-common-issues.md`, actions already taken,
their exact results, current impact, safe rollback state, and the next decision
needed. Store sensitive artifacts only in the approved restricted channel.

Do not promise an SLA, performance number, certification, legal conclusion, or
root cause that has not been contractually established and technically
verified.
