# Complete Feature Index (Sentinel 3.0)

This index maps every customer-visible Sentinel 3.0 dashboard route and workflow
to its canonical in-product Knowledge Base article and printable Markdown guide.

Open any in-product guide directly with:

`/knowledge-base?article=<article-id>`

| Dashboard destination or workflow | Route | In-App Article ID | Printable Guide |
|---|---|---|---|
| Sentinel 3.0 mental model & architecture | `/knowledge-base` | `sentinel-overview` | [README](README.md) |
| Status language & capability availability | `/knowledge-base` | `status-language` | [README](README.md) |
| Navigation, Owner/Admin/Viewer roles & access | `/knowledge-base` | `navigation-and-access` | [10-settings-account.md](10-settings-account.md) |
| Dashboard command center | `/` | `dashboard` | [01-dashboard.md](01-dashboard.md) |
| AI Vision Live View, HUD modes & Live Model Trace | `/live` | `live-view` | [02-live-view.md](02-live-view.md) |
| Daily Digest | `/digest` | `daily-digest` | [README](README.md) |
| Alerts, Early Warning SOPs & evidence receipts | `/alerts` | `alerts-and-evidence` | [03-alerts.md](03-alerts.md) |
| Incident timelines & permanent clip holds | `/incidents` | `incidents` | [18-footage-integrity-and-dual-control.md](18-footage-integrity-and-dual-control.md) |
| Smart Search & `pattern:*` privacy exclusions | `/search` | `smart-search` | [04-smart-search.md](04-smart-search.md) |
| AI Video Search (optional semantic module) | `/ai-search` | `ai-video-search` | [04-smart-search.md](04-smart-search.md) |
| Analytics & System Health | `/analytics` | `analytics` | [05-analytics.md](05-analytics.md) |
| Spatial Heat Map | `/heatmap` | `heat-map` | [05-analytics.md](05-analytics.md) |
| First-Run Camera Wizard & USB Camera Bridge (`camera_bridge.py`) | `/setup` | `camera-wizard-and-bridge` | [07-settings-cameras.md](07-settings-cameras.md) |
| Settings > Cameras, V4L2 scan & commissioning | `/settings` | `camera-commissioning` | [07-settings-cameras.md](07-settings-cameras.md) |
| Camera Setup templates & Profile Manager | `/cameras/:id/setup`, `/cameras/:id/profiles` | `profiles-and-templates` | [zone-setup-guide.md](zone-setup-guide.md) |
| Zone drawing, `pattern_exclusion` & `pattern_dwell` zones | `/cameras/:id/profiles/:profileId/edit` | `zones` | [zone-setup-guide.md](zone-setup-guide.md) |
| Scheduled Profile Changes | `/schedules` | `schedules` | [README](README.md) |
| Hotkey Profiles | `/hotkeys` | `hotkeys` | [README](README.md) |
| Parking Occupancy | `/parking` | `parking` | [06-parking.md](06-parking.md) |
| License Plates & Vehicles of Interest | `/alpr` | `license-plates` | [README](README.md) |
| People: Face Recognition, Releases, Visitors & Sightings | `/faces` | `face-recognition` | [16-people-and-face-recognition.md](16-people-and-face-recognition.md) |
| Early Warning: Physical Events, Shadow Pilot & Site Calibration | `/alerts`, `/live`, `/settings` | `early-warning` | [17-early-warning-and-calibration.md](17-early-warning-and-calibration.md) |
| ROI Calculator | `/roi` | `roi-calculator` | [README](README.md) |
| Settings complete control map & unsaved-form guard | `/settings` | `settings-map` | [09-settings-system.md](09-settings-system.md) |
| Settings > Channels & hourly notification budgets | `/settings` | `notification-channels` | [08-settings-notifications.md](08-settings-notifications.md) |
| Settings > Alerts notification preferences | `/settings` | `notification-preferences` | [12-notification-preferences.md](12-notification-preferences.md) |
| GPU Readiness Center & sanitized support exports | `/settings` | `readiness-center` | [09-settings-system.md](09-settings-system.md) |
| Storage, retention floor, dual Redis & continuity | `/settings` | `storage-continuity` | [09-settings-system.md](09-settings-system.md) |
| Footage Integrity, Dual-Owner Sign-Off & Privacy Export | `/settings` | `footage-integrity` | [18-footage-integrity-and-dual-control.md](18-footage-integrity-and-dual-control.md) |
| Settings > Security, Account & host-bound Device ID | `/settings`, `/change-password` | `account-and-security` | [10-settings-account.md](10-settings-account.md), [11-password-security.md](11-password-security.md) |
| GPU-only runtime & YOLO11 model tiers | `/settings` | `models-and-sizes` | [14-ai-models-and-precision.md](14-ai-models-and-precision.md) |
| Numeric precision: FP32, FP16, FP8 & INT8 | `/settings` | `precision` | [14-ai-models-and-precision.md](14-ai-models-and-precision.md) |
| Input resolution, confidence & thermal resource mode | `/settings` | `input-and-resource-mode` | [14-ai-models-and-precision.md](14-ai-models-and-precision.md) |
| Hardware-aware NVIDIA GPU recommendation | `/settings` | `hardware-recommendation` | [14-ai-models-and-precision.md](14-ai-models-and-precision.md) |
| Camera, USB Bridge & Windows handoff troubleshooting | `/knowledge-base` | `camera-troubleshooting` | [13-troubleshooting.md](13-troubleshooting.md) |
| GPU, model provenance & capability troubleshooting | `/knowledge-base` | `model-troubleshooting` | [13-troubleshooting.md](13-troubleshooting.md) |
| Performance, thermal shedding & storage troubleshooting | `/knowledge-base` | `performance-storage-troubleshooting` | [13-troubleshooting.md](13-troubleshooting.md) |
| WebSocket Live View, notification & login troubleshooting | `/knowledge-base` | `notifications-browser-troubleshooting` | [13-troubleshooting.md](13-troubleshooting.md) |

Unavailable specialist templates remain visible in Camera Setup with
`Upgrade Available`, `Hardware Limited`, or `Module Required` status and an
exact explanation. Knowledge Base guides remain readable at all times so
operators and site owners can review compliance, hardware, and SOP requirements
before enabling a workflow.
