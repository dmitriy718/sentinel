# Camera Profile System — Internal Support Manual

## Architecture
Camera profiles group detection zones under named configurations. Each camera can have multiple profiles but only one active at a time.

**Data flow:** Camera → CameraProfile → Zone → Alert

## Database Schema
- `camera_profiles` table: id, camera_id (FK CASCADE), name, template, is_active, config (JSON), created_at, updated_at
- `zones.profile_id` (FK CASCADE) links zones to profiles
- Partial unique index ensures max one active profile per camera

## API Endpoints
- `POST /api/cameras/{id}/profiles` — Create from template
- `GET /api/cameras/{id}/profiles` — List profiles
- `PATCH /api/profiles/{id}` — Update name/config
- `POST /api/profiles/{id}/activate` — Switch active profile
- `DELETE /api/profiles/{id}` — Delete (not last one)

## Profile Switch Flow
1. API deactivates current profile, activates new one (single transaction)
2. Publishes to Redis channel `sentinel:zone-reload:{camera_id}`
3. Pipeline's background thread picks up the message
4. Pipeline re-queries zones for active profile, hot-swaps zone list
5. Detection begins using new zones within ~1 second

## Templates
7 built-in: foot_traffic, restricted_area, merchandise_watch, parking, property_boundary, anti_theft, weapons_scan

## Weapons Scan Alert Routing
- Template config includes `extra_recipients: [{channel: "email", address: "support@horizonsvc.com"}]`
- Alert worker reads `profile_config` from Redis alert payload
- Dispatches to extra recipients in addition to tenant users

## Common Support Scenarios
- **Customer can't see zones on live view**: Check profile is activated (is_active=True in DB). Check camera is online.
- **Profile switch not taking effect**: Check Redis is running. Check pipeline process is running for that camera.
- **Migration issues**: Migration at `sentinel/migrations/002_camera_profiles.sql`. Backfills existing zones with a "Default" profile.
- **Max profiles reached**: Limit is 10 per camera. Customer must delete unused profiles.

## Data Privacy
- Privacy export (`GET /api/privacy/export`) includes profiles
- Privacy delete-all removes profiles before zones (respects FK cascade)
