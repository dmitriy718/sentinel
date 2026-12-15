# Live View & AI Vision HUD

## What is Live View?
Live View (`/live`) streams low-latency, source-rate video from your cameras with a frame-synchronized **AI Vision** canvas HUD and an expandable **Live Model Trace** side terminal.

> **Transport architecture (no WebRTC):** Sentinel 3.0 removes the legacy non-functional WebRTC/WHEP stub and burned-in MJPEG detector loop. Each camera runs a dedicated `CaptureReader` thread that publishes raw JPEG frames with a 16-byte `(seq, capture_ts)` header through an isolated, in-memory `redis-transient` broker over `/ws/live/{camera_id}` using a single-use `live` ticket. The browser draws video and matching JSON perception packets on one HTML5 canvas so overlays stay locked to the exact displayed frame. When nobody is watching Live View, live JPEG encoding drops to zero.

## HUD Modes & Clean / Focused Layer Toggles

Operators switch overlay density from the top-left **AI VISION** status bar (saved per user account):

| Mode / Posture | Audience | What appears on screen |
|---|---|---|
| **Clean / Focused Toggles** (`Boxes`, `Trails`, `Faces`, `Zones`, `HUD`) | All users | Toggle individual layers off at any time for an unobstructed **clean** video feed or a **focused** view showing only active zones and alert outlines. |
| **Guard** *(default)* | All users | Calm view for long shifts: target corner reticles (`PERSON #3`), occupied zones, steady red alert outlines, and generic `Known` / `New` face cards without distracting motion. Automatically enforced when OS `prefers-reduced-motion` is active. |
| **Analyst** | Owners & Admins only | Full model telemetry: 3-second fading motion trails, velocity `heading` chevron, track dwell timer (`0:14`), 5-segment `detector score (uncalibrated)` bar, resolved face identity names (with owner daily sighting counts), and Early Warning pose/event overlays. |
| **Cinematic** | All users (wall displays) | Full-motion visual presentation with a soft radial vignette; never displays personal names, track numbers, or people counts. |

## Reading AI Vision Marks

- **Target reticles (`PERSON #3`)** — Solid corner brackets mark confirmed `ByteTrack` objects; dashed brackets indicate a brief predicted position (up to ~300 ms between detector passes). Objects inside a monitored zone display a brightening focus outline and a dotted tether to the glowing zone label.
- **Face lock ring & identity cards** — On compliance-approved face cameras, a head ring shows match progress (`checking face`, `face too small / turned away`, or `uncertain match – not identified`). Recognized cards show qualitative match bands (`strong match`, `possible match`, `weak match` — never percentages), temporal sample agreement (`2/3 agree`), and `auto-enrolled · unverified` for 7-day provisional visitors. Names appear only for **Owners** and **Admins** in **Analyst** mode.
- **Early Warning pattern skeletons & event-score bar (`pt` layer)** — When the physical-event interaction gate opens, AI Vision draws 17-keypoint `RTMPose-t` skeleton glyphs (aligned strictly by bounding box, with **no track IDs or face identities**), stage-colored group halos, and an `event score (uncalibrated)` bar (never shown with `%`). If effective posed frame rate drops below a pattern's minimum FPS, an `inactive` indicator appears instead of noisy alerts. On shadow-mode cameras, `Viewer` accounts see skeletons only (no stage, group halo, or event score).
- **Status bar & Timeline Ribbon** — Reports video FPS, AI FPS, GPU milliseconds per pass with sparkline, tracked object count, and a blinking AI heartbeat dot. If inference restarts or thermally pauses while capture continues, the player displays **`AI PAUSED – video only`**. Beneath expanded views (outside Cinematic mode), a 5-minute **Timeline Ribbon** plots people-in-view density with red alert ticks and pink auto-enrollment ticks.

## Expanded View, Profile Switching & Live Model Trace

Click the expand icon on any tile to open full-camera inspection:
1. **Switch Active Profile** — Use the header dropdown to activate another commissioned profile for that camera and toggle **Zones** to verify floor geometry.
2. **Live Model Trace (`Model trace` button)** — Opens the read-only side terminal (`GET /api/inference/trace/{camera_id}`), streaming live `detect`, `track`, `rule`, `face`, `alert`, `pattern`, and `system` events.
   - The **Now watching** strip displays live cards for currently tracked objects.
   - Hovering a trace line highlights the corresponding reticle on the video canvas, and hovering a reticle highlights its trace lines (`pattern` lines omit track IDs by design to preserve identity isolation).
   - Use stage filter chips or **Pause / Resume** to inspect fast sequences.

## Security & Viewer Limits
- Every `/ws/live/{camera_id}` socket validates browser `Origin`, consumes a single-use Redis ticket, re-verifies session/role state every 60 seconds, and closes immediately on logout, password change, or role change.
- Default viewer caps protect appliance bandwidth: **4 viewers per camera**, **6 concurrent live views per user**, and **12 live sockets per API worker** (adaptive quality steps JPEG quality `72 -> 55 -> 40` before stepping FPS `15 -> 10 -> 5` on slow links).

## Troubleshooting

| Issue | Fix |
|-------|-----|
| `"Live view unavailable – retrying"` | Capture and recording continue on main Redis even if `redis-transient` restarts. If it persists, check **Settings > Cameras > Commissioning** and confirm `redis-transient` is healthy. |
| `"Viewer limit reached for this camera"` | Close extra open Live View tabs (max 4 viewers per camera, 6 per user); the player reconnects automatically. |
| `"AI PAUSED – video only"` | Live video is healthy, but GPU inference is restarting, thermally paused, or missing an NVIDIA CUDA device. Check **Settings > System > Readiness Center**. |
| Analyst mode button is disabled | **Analyst** mode is restricted to **Owner** and **Admin** roles, and is disabled when your OS/browser requests **Reduced Motion**. |
