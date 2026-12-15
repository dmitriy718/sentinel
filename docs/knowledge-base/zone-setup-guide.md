# Setting Up Camera Detection, Exclusion & Dwell Zones

## Overview
Sentinel lets you draw normalized (`0`–`1`) detection lines and polygons directly over your camera's live preview. In Sentinel 3.0, standard profile zones are complemented by Early Warning **pattern exclusion (`pattern_exclusion`)** and **extended dwell (`pattern_dwell`)** zones that work alongside any active profile template.

## Connecting & Selecting a Profile
1. Onboard your camera through the **First-Run Camera Wizard** (`/setup`) or **Settings > Cameras**, and confirm its **Commissioning** checks pass.
2. Open **Camera Setup** (`/cameras/<id>/setup`) and select a **Ready** profile template:
   - **Foot Traffic** (`entry_line`) — Two-point doorway line counting directional entries and exits with `ByteTrack` occlusion continuity.
   - **Restricted Area** (`restricted`) — Polygon/rectangle alerting when a supported object enters a protected region.
   - **Property Boundary** (`property`) — Perimeter zone for after-hours or boundary monitoring.
   - **Merchandise Watch** (`merchandise`), **Parking** (`parking_spot`), **Anti-Theft** (`checkout` + `exit_zone`), **Weapons Scan** (`weapons_scan`), **Queue Monitor**, **Smoke & Fire**, **License Plate Reader**, **Face Recognition** — Specialist workflows (marked `Module Required` unless their dedicated model and policy gate are active).

## Early Warning Zone Types (`pattern_exclusion` & `pattern_dwell`)
Unlike template-specific zones, Early Warning zones (`POST /api/zones`) can be attached to **any** camera profile template:

| Zone Type | Configuration | Purpose |
|---|---|---|
| **`pattern_exclusion`** | `{"patterns": ["person_down", "contact_impulse", ...]}` | Suppresses selected Early Warning physical-event patterns inside areas where rapid motion or horizontal posture is expected — such as gym mats, dance floors, playgrounds, couches, benches, or beds. |
| **`pattern_dwell`** | `{"dwell_s": 300}` (`10` to `86400` seconds) | Defines an owner-designated region for the opt-in **`Extended dwell (owner zones)`** (`extended_dwell`) informational pattern (`info` stage, events list only — never sends push notifications or escalates). |

If reviewers repeatedly label false Early Warning alerts with the structured reason code `exclusion_zone_missed`, add a `pattern_exclusion` polygon around that bench, play area, or workout zone.

## Drawing Rules & Geometry Limits
1. **Lines (`entry_line`)** — Click two points across the floor threshold with clear approach space on both sides.
2. **Rectangles & Polygons** — Drag a rectangle or enable **Advanced: Polygon mode** to place between `3` and `100` vertices following floor perspective.
3. **80% Maximum Area Guard** — Closed polygons covering more than **80% of the camera frame** are rejected automatically so operators draw intentional boundaries rather than accidentally outlining the entire viewport.
4. **Verify in AI Vision Live View** — Toggle **Zones** in Live View (`/live`). Occupied zones glow and draw a dotted tether to tracked objects inside them.

## Dual-Owner Governance When Narrowing or Deleting Zones
Adding a new zone or re-enabling a disabled zone applies immediately. However, **deleting a zone, shrinking/editing its polygon, disabling it, or replacing a profile's zones** can reduce what Sentinel records as evidence and is therefore protected by `gate_coverage_change`:
- Only active tenant **Owners** can approve coverage-reducing zone changes.
- When a tenant has **two or more active owners**, the edit creates a pending request in **Settings > System > Footage Changes** (`HTTP 202 Accepted`) requiring a second owner's approval before taking effect.

## Troubleshooting
- **Zone save returns `"Awaiting approval"` (`202`)**: Expected on multi-owner sites when deleting, disabling, or modifying existing zone geometry. Have a second Owner approve under **Settings > System > Footage Changes**.
- **`"Zone covers 85% of the frame which is too large"`**: Redraw the polygon around the specific floor area or doorway (must be `<= 80%` of the frame).
- **Zones misaligned after camera maintenance**: Even slight pan/tilt/zoom movement invalidates normalized coordinates. Open Live View, enable **Zones**, and update the geometry.
