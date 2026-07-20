# Internal Issue Triage

Start with `../TROUBLESHOOTING_RUNBOOK.md`.

## Required ticket facts

- UTC timestamp and Sentinel version
- hardware summary from `/api/system/info`
- deployment profile and service state
- affected tenant/camera IDs without customer credentials
- sanitized reproduction and log window
- model filename and checksum
- recent configuration, camera, OS, or network change

## Prohibited recovery shortcuts

- no password or token in shell arguments
- no copied direct database password reset
- no deletion of the database or secret directory
- no `chmod 777`
- no disabling TLS, authentication, tenant filtering, model checksums, or
  license checks to “test”
- no customer footage in normal email or issue trackers

## Escalate immediately

- cross-tenant data visibility
- unexplained authentication/session bypass
- model checksum mismatch
- secret or camera credential disclosure
- database corruption or failed restore
- repeated thermal shutdown or hardware damage risk
- alert loss after a confirmed durable event write

For recoverable camera, notification, and performance issues, gather evidence,
change one variable, verify the result, and document rollback.
