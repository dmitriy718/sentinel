# Smart Search & AI Video Search

## What is Smart Search?
Smart Search (`/search`) queries recorded detection alerts across your cameras using structured filters — object class, camera, date/time window, and minimum detector confidence — and displays matching thumbnails and finalized video clips in a grid.

When the optional semantic search module is provisioned on your GPU appliance, **AI Video Search** (`/ai-search`) complements Smart Search by ranking indexed keyframes against plain-language visual descriptions (such as *"person carrying a yellow box near loading bay"*).

## How to Use Smart Search

### Available Filters
| Filter | Options | Notes |
|--------|---------|-------|
| **Object Type** | All Types, `person`, `vehicle`, `car`, `truck`, `bicycle`, `animal`, `package` | Matches stored detection labels rather than free-form visual concepts. |
| **Camera** | All Cameras, or a specific configured camera | Historical records from removed cameras remain searchable by camera ID. |
| **From / To** | Start and end date pickers | Interpreted using the tenant timezone configured in **Settings > System**. |
| **Min Confidence** | Slider (`0` to `1.0` / `0%`–`100%`, default `50%`) | Filters general object-detector confidence values. Start low when investigating a missed or distant event. |

### Investigation Workflow
1. Open **Smart Search** in the sidebar and start with a camera and realistic time window before adding narrow class or confidence filters.
2. Click **Search** to load up to 100 matching records into the thumbnail grid.
3. Click any card to inspect the finalized MP4 clip (marked read-only `0440` on disk), exact timestamp, camera, and severity in the right-hand detail drawer.

## Early Warning (`pattern:*`) Privacy Exclusions
To enforce strict separation between body-kinematic safety detection and personal identification, Sentinel 3.0 excludes all Early Warning (`pattern:*`) alert clips and 30-day shadow/timeline `pattern_event_clips` from downstream identity and embedding pipelines:
- **Face Search blocked (`HTTP 403`)** — You cannot run face search or biometric enrollment against any `pattern:*` clip.
- **Multi-camera Re-Identification (ReID) blocked (`HTTP 403`)** — `pattern:*` clips and events cannot be ingested into cross-camera ReID tracking.
- **AI Video Search indexing blocked (`HTTP 403`)** — `POST /api/nl-search/index-alert/{alert_id}` refuses to embed keyframes from `pattern:*` alerts, and automatic NL-search indexing skips all Early Warning media.

Review Early Warning clips directly through the **Alerts** queue or the **Early Warning** review workflow alongside their stage SOP card.

## Tradeoffs
- Smart Search queries recorded alert records (up to 100 per query), not continuous 24/7 video.
- AI Video Search similarity scores measure vector closeness in the embedding model, not factual certainty — always open the clip and verify context visually.
- Thumbnails and clips exist only when **Save Alert Clips** was active at capture time and the file remains within tenant retention (or is protected by an Incident or `Escalated` hold).

## Troubleshooting

| Issue | Fix |
|-------|-----|
| `"No detections found"` with broad filters | Clear object and confidence filters, widen the date range, verify the tenant timezone in **Settings > System**, and confirm cameras were online with an active profile. |
| AI Video Search route is hidden | Capability-gated: confirm the optional CLIP/NL-search model and GPU headroom are provisioned in **Settings > System**. |
| Indexing an alert for AI Video Search returns `403` | `pattern:*` Early Warning clips are permanently excluded from semantic search, ReID, and face search by privacy policy. |
