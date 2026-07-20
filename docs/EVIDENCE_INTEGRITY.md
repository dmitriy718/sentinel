# Evidence Integrity Receipts

Sentinel 2.1.0 records and verifies local clip integrity without making a legal
certification claim.

## Creation

The recorder finalizes the clip atomically, then hashes it in 1 MiB chunks. The
clip-finalization event carries the lowercase SHA-256 digest, artifact size,
duration, tenant, camera, and source event identity. The alert worker accepts
the result only when the event maps to the expected tenant/camera path and the
observed size matches.

Crash reconciliation also hashes a completed pending artifact before marking
it ready.

## Verification

`GET /api/alerts/{alert_id}/receipt`:

- requires normal authentication;
- restricts lookup to the caller's tenant;
- accepts only a ready clip beneath the configured clip root;
- re-hashes the local file with bounded memory; and
- returns recorded digest, observed digest, verification result, size, and
  timestamps.

If a legacy ready clip has no digest, the first authorized verification records
the observed digest. Subsequent checks can detect modification.

## Interpretation

`verified: true` means the bytes currently stored match the digest Sentinel
recorded for that clip. It does not independently prove camera identity,
operator conduct, wall-clock accuracy, uninterrupted custody, admissibility,
or compliance with a jurisdiction's evidence rules.

Back up the database and evidence together. Restoring one without the other can
produce a legitimate mismatch or missing receipt.
