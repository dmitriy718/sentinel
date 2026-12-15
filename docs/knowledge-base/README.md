# Sentinel by Horizon — Customer Knowledge Base

Sentinel 3.0 includes a searchable, in-product Knowledge Base inside the
authenticated dashboard. Open **System > Knowledge Base**, directly below
**Settings**. The in-product library is the canonical operator guide because it
ships with the exact interface version it describes.

The library contains 38 in-depth guides across seven learning paths. Every
guide can be deep-linked with:

`/knowledge-base?article=<article-id>`

## Complete in-product coverage

| Learning path | Included subjects |
|---|---|
| Start Here | Sentinel 3.0 mental model, status language, capability availability, navigation, Owner/Admin/Viewer roles |
| Monitor | Dashboard, AI Vision Live View & Live Model Trace, Daily Digest, Alerts & SOP playbooks, evidence integrity, Incidents, Smart Search, AI Video Search |
| Configure | First-Run Camera Wizard & USB Camera Bridge (`camera_bridge.py`), camera scan/commissioning, profiles, templates, zones (`pattern_exclusion` & `pattern_dwell`), schedules, hotkeys |
| Intelligence | Analytics, spatial heat maps, parking, license plates, People & Face Recognition, Early Warning physical events & site calibration, ROI |
| Administration | Every Settings tab, notification channels/preferences, GPU Readiness Center, storage & dual Redis continuity, immutable footage lock & dual-owner control, owner-only privacy export, account & password security |
| AI & Hardware | GPU-only NVIDIA CUDA runtime (YOLO11, ByteTrack, YuNet/SFace, RTMPose-t), model supply chain, FP32/FP16/FP8/INT8, input size, confidence, resource mode, CUDA 13 & JetPack 6.1 sizing |
| Troubleshooting | Camera Wizard, USB Bridge & Windows handoff, GPU/model/capability state, performance/heat/pose-burst shedding/storage, WebSocket live view, notifications/login/browser |

## Visual aids and form protection

The in-product articles use responsive visual components instead of large
bitmap files:

- camera-to-alert and dual-control approval workflows;
- commissioning, compliance-gate, and troubleshooting decision flows;
- model, precision, and HUD mode comparisons;
- status and capability legends;
- retention, Merkle seal, and continuity diagrams;
- control and role-responsibility tables; and
- numbered setup, shadow-pilot, and validation paths.

Every editable Settings subsection also protects unsaved work. When a manual
camera form, channel, alert preference, System value, or password form differs
from its saved state, Sentinel keeps that subsection open and guards other
Settings tabs, dashboard links, and browser unload. Save successfully or choose
the explicit discard action before continuing.

## Printable companion guides

The Markdown files in this directory provide concise companion handoffs for
installers, site owners, and shift operators:

| Guide | Subject |
|---|---|
| [Dashboard](01-dashboard.md) | Summary cards, live previews, recent activity, GPU health |
| [Live View](02-live-view.md) | WebSocket AI Vision HUD modes, reticles, identity cards, pattern skeletons, Live Model Trace |
| [Alerts](03-alerts.md) | Triage, statuses, Early Warning SOPs, welfare checks, sealed clips |
| [Smart Search](04-smart-search.md) | Object, camera, date, confidence filters, and `pattern:*` privacy exclusions |
| [Analytics](05-analytics.md) | Counts, traffic patterns, and resource health |
| [Parking](06-parking.md) | Specialist occupancy workflow |
| [Cameras](07-settings-cameras.md) | First-Run Wizard, USB Camera Bridge (`camera_bridge.py`), scan, and commissioning |
| [Notification Channels](08-settings-notifications.md) | Provider configuration, budgets, and tests |
| [System](09-settings-system.md) | GPU Readiness Center, hardware-aware AI, tuning, dual-owner footage governance |
| [Account](10-settings-account.md) | Protected identity, Owner/Admin/Viewer authority, owner-only privacy export, About panel |
| [Password Security](11-password-security.md) | First-login activation, password policy, and session revocation |
| [Notification Preferences](12-notification-preferences.md) | Severity and operating-event routing |
| [Troubleshooting](13-troubleshooting.md) | First-response procedures for cameras, bridge, GPU readiness, Live View, and storage |
| [Models and Precision](14-ai-models-and-precision.md) | GPU-only CUDA policy, YOLO11/ByteTrack/YuNet/SFace/RTMPose-t, FP16/FP8/INT8 |
| [Feature Index](15-complete-feature-index.md) | Route-to-guide cross-reference for Sentinel 3.0 |
| [People and Face Recognition](16-people-and-face-recognition.md) | Jurisdiction gate, signed release roster, 7-day provisional visitors, merging, suppression, sightings, erasure |
| [Early Warning and Calibration](17-early-warning-and-calibration.md) | Physical-event stages, SOP playbooks, welfare checks, 7-day shadow pilot, structured labeling, site calibration |
| [Footage Integrity and Dual Control](18-footage-integrity-and-dual-control.md) | Mode-`0440` footage lock, single- vs dual-owner sign-off, Merkle audit chain verification |
| [Zone Setup](zone-setup-guide.md) | Lines, rectangles, polygons, `pattern_exclusion` and `pattern_dwell` zones, coverage governance |

## Support boundary

Use the verified support contact displayed under **Settings > Account**. When
escalating, include the Sentinel version and a sanitized support bundle from
**Settings > System**. Do not send passwords, provider tokens, camera
credentials, unapproved footage, biometric records, plate records, or database
files through ordinary email.
