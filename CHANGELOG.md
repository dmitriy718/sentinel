# Changelog

All notable changes to Sentinel by Horizon are documented here.

Format: [Semantic Versioning](https://semver.org/). Dates in YYYY-MM-DD.

---

## [Unreleased]

### Added

- **Marketing VPS deploy** — `deploy/vps-marketing/` (legacy horizonsvc.com → novabyhorizon.com; new `web/` SPA on horizonsvc.com), `docs/internal/marketing-vps-deploy.md`, `web/.env.production.example`.
- **Live VPS configs** — `live-horizonalerts-static.conf`, `live-novabyhorizon-legacy.conf`, `update_horizon_env.py` for `/root/horizon` Docker stack.

### Changed

- Marketing site OpenGraph URL: `https://horizonsvc.com`.
- **marketing-vps-deploy.md** — Documented production layout on 203.0.113.193 (2026-03-18).
- **Nova dashboard** — `dashboard.novabyhorizon.com` proxy + `nova.horizonsvc.com` HTTP redirect (DNS-dependent HTTPS); configs under `deploy/vps-marketing/`.
- **Marketing site (`web/`)** — Service area copy: Central Florida → Greenville / Spartanburg / Upstate SC; Terms governing law and venue → South Carolina / Greenville County; placeholder phone area code 864.
- **Marketing contact** — Enterprise-style inquiry form (organization, inquiry type, consent, TLS note) and contact page layout aligned with security vendor positioning.
- **Marketing site** — Full dashboard feature coverage: demand-weighted feature cloud, expanded bento + Platform module catalog, Solutions/Compare/Dashboard preview aligned with product (alerts, search, heat maps, ALPR, incidents, digest, etc.).

---

## [1.3.0] — 2026-07-19

### Added

- One-click **Scan for cameras** workflow on the camera management page.
- Discovered camera resolution and frame-rate metadata on Windows and Linux.
- Direct **Add camera** action that supplies the detected source, resolution,
  and FPS without manual device-path entry.
- Dynamic About-panel hardware identity sourced from the current host CPU,
  GPU, memory, operating system, and running API version.
- Backend and frontend coverage for scanned-camera setup.

### Changed

- Manual RTSP, CSI, and device-path entry remains available as a secondary
  **Add manually** action.
- Version bumped to 1.3.0 across the API, dashboard package, and health endpoint.

---

## [1.2.1] — 2026-07-19

### Added

- Native Windows USB camera discovery using DirectShow camera indices.
- Cross-platform capture helpers shared by preview, inference, and batch processing.
- Windows camera-index validation and automated coverage.

### Changed

- Local inference logging now follows the configured Sentinel logs directory.
- Camera setup accepts Windows indices such as `0` as well as Linux paths such as `/dev/video0`.
- Version bumped to 1.2.1 across the API, dashboard package, and health endpoint.

### Fixed

- Missing `fakeredis` backend test dependency.
- Missing Ultralytics and Windows OpenCV runtime dependencies.
- Passlib authentication failures caused by incompatible newer bcrypt releases.
- Stale frontend incident and dashboard test fixtures.
- Authentication interceptor cleanup when a 401 response lacks request metadata.
- Zero-second parking verification timeouts reporting `waiting` instead of `unverified`.

---

## [1.2.0] — 2026-03-15

### Added
- **Scheduled Profiles** — Auto-switch detection profiles by time and day of week (cron-like scheduler)
- **Smart Daily Digest** — Automated summary of alerts, foot traffic, and activity delivered via email/Telegram
- **Heat Map Visualization** — Spatial detection density overlay showing where activity concentrates per camera
- **Queue/Wait Time Detection** — New queue_monitor profile template to alert when checkout lines exceed thresholds
- **Smoke & Fire Detection** — Critical safety alerts for smoke/flame detection via camera (new smoke_fire profile template)
- **After-Hours Timelapse** — Generate compressed timelapses from overnight footage for quick review
- **Incident Timeline / Case Builder** — Group related alerts into investigation incidents with timeline, status tracking, and export
- **License Plate Recognition (ALPR)** — Log plate reads, search by plate number, vehicle-of-interest watch list with instant alerts
- **Natural Language Video Search** — CLIP-based AI search: query video history using plain English (e.g., "person in red jacket at back door")
- New profile templates: Queue Monitor, Smoke & Fire, License Plate Reader
- New zone types: queue_zone, smoke_fire_zone, alpr_zone
- New alert types: smoke_fire, queue_long, plate_read (with severity mappings)
- 6 new frontend pages: Schedules, Digest, Heat Map, Incidents, ALPR, AI Video Search
- 7 new API routers: schedules, digest, heatmap, incidents, alpr, timelapse, nl-search
- Heatmap data accumulation service with Redis-backed grid counters
- Profile scheduler background service (60s polling interval)
- CLIP embedding service for frame indexing and cosine similarity search

### Changed
- Version bumped to 1.2.0 across main.py, package.json, health endpoint
- Sidebar navigation expanded with Intelligence and Operations sections
- Detection pipeline now records person centroids for heatmap and detects smoke/fire classes
- Alert engine severity map expanded with smoke, fire, queue_long, plate_read types
- VALID_ZONE_TYPES expanded with queue_zone, smoke_fire_zone, alpr_zone

---

## [1.1.0] — 2026-03-15

### Added
- Visual camera zone setup wizard with live feed drawing
- Camera profile system for switching between detection modes
- 7 built-in profile templates: Foot Traffic, Restricted Area, Merchandise Watch, Parking, Property Boundary, Anti-Theft, Weapons Scan
- Konva.js canvas with rectangle, polygon, and line drawing tools
- Touch/mobile support for zone drawing (pinch zoom, pan, drag)
- Profile quick-switch from live view
- Unconfigured camera banner prompting zone setup
- Redis pub/sub for real-time zone reload on profile switch
- Extra notification recipients for critical templates (Weapons Scan)
- New zone types: exit_zone, weapons_scan

### Changed
- Zone model now supports profile_id for profile-scoped zones
- Alert FK cascades updated for safe camera/zone deletion
- VALID_ZONE_TYPES moved to shared constants module

---

## [1.0.0] — 2026-03-15

### Summary
First production release of Sentinel by Horizon. Complete premium dashboard redesign, full settings API, smart search, knowledge base, graceful error handling, and automated code review infrastructure.

### Added
- **Sentinel by Horizon branding** — Custom SVG logo (shield with horizon line and surveillance lens), Outfit/DM Sans typography, warm amber accent color scheme, glass morphism cards, noise texture overlays
- **Dashboard home page** — Animated stat cards (people inside, alerts today, cameras online, parking available), 2x2 camera grid with live MJPEG feeds, recent alerts timeline with severity badges
- **Collapsible sidebar navigation** — Sectioned nav (Overview, Intelligence, Operations, System), camera status dots with online count, Horizon Services footer
- **Mobile bottom tab bar** — Responsive navigation for mobile viewports
- **Smart Search page** — Filter past detections by object type, camera, date range, confidence threshold; thumbnail grid with detail panel
- **Enhanced Live View** — Expandable full-screen camera mode, hover-to-expand overlay, camera selector strip, responsive grid layout
- **Enhanced Analytics** — 7x24 traffic heatmap, system health gauges with warning states, people count stat cards
- **Redesigned Alerts** — Severity color bars, camera name resolution, split-panel with video playback, bulk severity/camera filtering
- **Redesigned Parking** — Stat cards with icons, visual lot map with hover animations, status legend
- **Redesigned Login** — Grid background, radial glow, password visibility toggle, loading spinner, Horizon branding
- **Settings API** (`/api/settings/`) — Full CRUD for notification prefs (email SMTP, Telegram, Twilio SMS, WhatsApp), system config (confidence, model, precision, retention), pipeline toggles, read-only account info
- **Settings page (4 tabs)** — Cameras, Notifications (expandable channel cards with test buttons), System (AI inference controls, storage), Account (protected fields with Horizon Services contact)
- **Search API** (`/api/search/`) — Date range, confidence, class, camera, severity filtering with pagination
- **Password change with validation** — Live requirement checklist (12+ chars, uppercase, number, symbol) with red X / green check indicators
- **Granular notification preferences** — Users choose which notification types to receive (security alerts by severity, system events, camera status, account changes)
- **Audit trail notifications** — SMTP emails on any dashboard settings change to customer contact and support@horizonsvc.com
- **Global error handler middleware** — Catches all unhandled exceptions, logs full context, sends error notifications, returns safe 500 response
- **Error notification system** — Critical errors emailed to both customer and Horizon support with full stack traces and context
- **Automated code review cron** — 3x daily (06:00, 14:00, 22:00) agent-driven codebase reviews, output to `CODEREVIEWS/MMDDYY_##.md`
- **Log sweep cron** — Every 15 minutes, checks logs for errors/warnings, reports anomalies
- **CLAUDE.md** — Development standards and housekeeping rules
- **Customer knowledge base** (`docs/knowledge-base/`) — Feature guides, troubleshooting, FAQ
- **Internal support manual** (`docs/internal/`) — Horizon staff troubleshooting runbook
- **Skeleton loading states** — All pages show animated skeletons while data loads
- **Count-up animations** — Stat cards animate values on load and update
- **UI component library** — Card, Badge, StatusDot, Skeleton, StatCard, Logo components
- **Path aliases** — `@/` imports configured in tsconfig and vite

### Changed
- Default route changed from LiveView (`/`) to Dashboard home (`/`)
- LiveView moved to `/live`
- Navigation restructured from top bar to collapsible sidebar
- Color scheme changed from generic blue (#3b82f6) to amber/gold (#f59e0b)
- Font stack changed from system fonts to Outfit (display) + DM Sans (body)
- `system.health()` API client renamed to `systemApi.health()` to avoid naming conflicts
- Settings page completely rewritten from single-section to 4-tab layout

### Fixed
- Camera type name conflict in Search.tsx (renamed import to CameraType)
- Unused import warnings in all page files

---

## [0.1.0] — 2026-03-14

### Summary
Initial functional prototype. Core surveillance pipeline, basic dashboard, authentication, alert system, parking detection, and notification dispatch.

### Added
- FastAPI backend with JWT authentication (device-derived secrets)
- YOLOv8 inference pipeline on TensorRT (FP16)
- MJPEG live streaming via NGINX
- Alert detection, deduplication, and clip recording
- People counting (entry/exit/occupancy)
- Parking spot detection with multi-frame verification
- Zone-based detection with polygon regions
- Notification dispatch (email, SMS, Telegram, WhatsApp) via Celery
- Basic React dashboard (LiveView, Alerts, Analytics, Parking, Settings)
- ROI Calculator page
- Admin API for tenant/user management
- Rate-limited login endpoint
- Privacy zone masking
- System health monitoring (CPU, memory, disk, GPU temp)
- Automated backup and clip retention
- 127 backend tests
