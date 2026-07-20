# Sentinel by Horizon — Customer Knowledge Base

Sentinel 2.3 includes a premium, searchable Knowledge Base inside the
authenticated dashboard. Open **System > Knowledge Base**, directly below
**Settings**. The in-product library is the canonical customer guide because
it ships with the exact interface version it describes.

The library contains 35 in-depth guides across seven learning paths. Every
guide can be deep-linked with:

`/knowledge-base?article=<article-id>`

## Complete in-product coverage

| Learning path | Included subjects |
|---|---|
| Start Here | Sentinel mental model, status language, capability availability, navigation, roles |
| Monitor | Dashboard, Live View, Daily Digest, Alerts, evidence integrity, Incidents, Smart Search, AI Video Search |
| Configure | Camera scan/manual setup/commissioning, profiles, all eleven templates, zones, schedules, hotkeys |
| Intelligence | Analytics, spatial heat maps, parking, license plates, face recognition, ROI |
| Administration | Every Settings tab, notification channels/preferences, readiness, reports, storage, continuity, backup, account and password security |
| AI & Hardware | YOLO11 sizes, model supply chain, FP32/FP16/FP8/INT8, input size, confidence, resource mode, workstation/Jetson/ARM recommendations |
| Troubleshooting | Cameras and phone handoff, model/capability state, performance/heat/storage, notifications/login/browser |

## Visual aids

The in-product articles use responsive visual components instead of large
bitmap files:

- camera-to-alert workflows;
- commissioning and troubleshooting decision flows;
- model and precision comparisons;
- status and capability legends;
- retention and continuity diagrams;
- control and responsibility tables; and
- numbered setup and validation paths.

These aids remain crisp at any display scale, work with text selection and
screen magnification, and add only about 37 KiB compressed to the lazily loaded
Knowledge Base route.

Every editable Settings subsection also protects unsaved work. When a manual
camera form, channel, alert preference, System value, or password form differs
from its saved state, Sentinel keeps that subsection open and guards other
Settings tabs, dashboard links, and browser unload. Save successfully or choose
the explicit discard action before continuing.

## Printable companion guides

The Markdown files in this directory remain useful for controlled print or
offline handoffs:

| Guide | Subject |
|---|---|
| [Dashboard](01-dashboard.md) | Summary cards, camera previews, activity |
| [Live View](02-live-view.md) | Streams, expanded view, profile/zone context |
| [Alerts](03-alerts.md) | Triage, statuses, clips, evidence |
| [Smart Search](04-smart-search.md) | Object, camera, date, and confidence filters |
| [Analytics](05-analytics.md) | Counts, patterns, and health |
| [Parking](06-parking.md) | Specialist occupancy workflow |
| [Cameras](07-settings-cameras.md) | Scan, add, and commission |
| [Notification Channels](08-settings-notifications.md) | Provider configuration and tests |
| [System](09-settings-system.md) | Readiness, hardware-aware AI, tuning, storage |
| [Account](10-settings-account.md) | Protected identity and dynamic About panel |
| [Password Security](11-password-security.md) | Password and session behavior |
| [Notification Preferences](12-notification-preferences.md) | Severity and operating-event routing |
| [Troubleshooting](13-troubleshooting.md) | First-response procedures |
| [Models and Precision](14-ai-models-and-precision.md) | Model sizing and FP16/FP8/INT8 context |
| [Feature Index](15-complete-feature-index.md) | Route-to-guide cross-reference |
| [Zone Setup](zone-setup-guide.md) | Lines, rectangles, polygons, activation |

## Support boundary

Use the verified support contact displayed under **Settings > Account**. When
escalating, include the Sentinel version and a sanitized support bundle from
**Settings > System**. Do not send passwords, provider tokens, camera
credentials, unapproved footage, biometric records, plate records, or database
files through ordinary email.
