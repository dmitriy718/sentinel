# Alerts, Evidence Receipts & Early Warning SOPs

## What is the Alerts page?
The Alerts page (`/alerts`) is your central review queue for every security and safety event Sentinel records — including zone detections, specialist watchlist matches, and active **Early Warning** physical-event stages (`alert`, `critical`, `welfare`, and site-calibrated `early_warning`).

## Reviewing and Filtering Alerts
1. Open **Alerts** in the sidebar. Alerts appear newest-first with severity color bars (`critical`, `high`, `medium`, `low` / `info`), camera name, relative timestamp, and disposition status (`New`, `Reviewed`, `False Positive`, `Escalated`).
2. Filter by **Severity** or **Camera** at the top of the queue.
3. Select any alert to inspect its inline MP4 clip, metadata, **Evidence Integrity Receipt**, and (for `pattern:*` Early Warning events) the site's **Standard Operating Procedure (SOP)** playbook.

## Early Warning Physical-Event Alerts & Welfare Checks
Alerts whose type begins with `pattern:` describe observable body-movement or object-proximity geometry — never a person's motives, emotions, or identity:
- **Welfare checks (`pattern:person_down`)** — Displayed as **`Person down — welfare check`** (`welfare` stage, `high` dispatcher priority) with distinct welfare styling so operators prioritize checking whether someone needs medical assistance.
- **Object-near-hand events (`pattern:weapon_near_hand`)** — Always displayed with the observable label **`Knife-like object near hand`** rather than claiming a confirmed weapon classification. Fires at `alert` (`high`) when corroborated across 2 of 3 frames, and escalates to `critical` only when combined with a raised arm and close proximity within 3 seconds.
- **Uncalibrated scores & signals** — Pattern events show up to three plain-language contributing signals (for example, `Fast approach`, `Fast drop to the ground`, `Not moving after the drop`) with coarse levels (`low`, `medium`, `high`) and an **`event score (uncalibrated)`** value. Percentage signs are never displayed for uncalibrated pattern scores.
- **SOP Playbooks & Fixed Disclaimer** — Every Early Warning event displays the site's versioned SOP instructions for that stage directly above the permanent, non-editable rule:
  > *"No action is taken against an individual on this alert alone."*
- **Privacy exclusions on `pattern:*` clips** — Early Warning alerts store no bounding box (`bbox = NULL`) and no identity link. Their clips are blocked server-side (`HTTP 403`) from Face Search, multi-camera Re-Identification (ReID), and AI Video Search indexing.

## Dispositions, Sealed Clips & Evidence Protection
- **Reviewed / False Positive / Escalated** — Record your review outcome at the bottom of the detail panel. For Early Warning events, owners and administrators can also submit structured outcome labels and fixed reason codes (see [Early Warning and Calibration](17-early-warning-and-calibration.md)).
- **Immutable clip lock & SHA-256 receipt** — Finalized clips are locked read-only on disk (mode `0440`), mounted read-only inside the API container, and anchored in the tenant's Merkle audit chain (`footage.sealed`). Use the **Evidence Receipt** action to re-hash the on-disk file and confirm `observed_sha256 == recorded_sha256` without mutating database state.
- **Permanent escalation & incident hold** — Linking an alert to an **Incident** or marking it **Escalated** permanently latches evidence protection (`evidence_protected_at`), exempting its clip and thumbnail from automatic retention cleanup. See [Footage Integrity and Dual Control](18-footage-integrity-and-dual-control.md).

## Troubleshooting

| Issue | Fix |
|-------|-----|
| No alerts appear while cameras stream | Confirm an active profile with zones is enabled on the camera, **Readiness Center** reports the NVIDIA GPU as ready, and Early Warning is not set to **Shadow mode** (shadow events appear only in the Early Warning shadow review list for owners/admins). |
| Alert has no video clip | Verify **Save Alert Clips** is enabled in **Settings > System** (disabling clip saving requires owner approval) and check free disk headroom. |
| Face Search or AI Video Search rejects an alert clip (`403`) | Expected for all `pattern:*` Early Warning clips, which are strictly isolated from biometric search, ReID, and semantic indexing. |
