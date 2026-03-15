# Parking

## What is the Parking page?
The Parking page shows the real-time status of every configured parking spot in your lot. Each spot is displayed as a color-coded tile on a visual lot map, and summary cards at the top give you instant totals for occupied, available, and verified spots.

## What problem does it solve?
Without automated parking monitoring, you have no way to know lot occupancy without physically walking outside. Sentinel uses AI to detect vehicles in designated parking zones and verify that a person exits the vehicle and enters the business, distinguishing real customers from people who just park and leave.

## How to use

### Summary cards (top row)
Four stat cards display aggregate counts:
- **Total Spots** — Number of parking zones configured.
- **Occupied** — Spots with a detected vehicle.
- **Available** — Spots with no vehicle.
- **Verified** — Occupied spots where a person was seen exiting the vehicle.

These values update automatically every 5 seconds.

### Parking Lot Map
Below the summary cards is a grid of tiles representing each parking spot by zone ID. Each tile is color-coded:

| Color | Status | Meaning |
|-------|--------|---------|
| Green | Available | No vehicle detected in the spot. |
| Red | Occupied | Vehicle detected AND a person was verified exiting the vehicle. |
| Yellow | Unverified | Vehicle detected but no person was seen exiting within 5 minutes. Could indicate someone parked but did not enter the business. |
| Blue | Just Arrived | Vehicle arrived recently. The system is waiting to verify whether a person exits. |

Hover over any tile to see its status label. The zone ID number is displayed on each tile for cross-referencing with camera views.

### Legend
A color legend is shown below the lot map for quick reference.

## Tradeoffs
- Parking detection requires dedicated parking_spot zones to be drawn on the camera ROI. Without these, the page shows "No parking spots configured."
- Person verification depends on the person being visible on the same camera that sees the parking spot. If the person exits through a blind spot, the spot may stay "Unverified."
- The 5-minute verification timeout is fixed in the pipeline. Spots where people take longer to exit their vehicles may be flagged as unverified prematurely.
- Parking status does not persist across system restarts. After a reboot, all spots reset to "Available" until the next detection cycle.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| "No parking spots configured" message | You need to draw parking_spot zone polygons in the ROI editor. Go to the ROI page, select your parking camera, and draw polygons around each spot. |
| All spots show as Available even though cars are parked | The detection pipeline may not be running, or the camera covering the lot may be offline. Check Settings > Cameras. Also verify that vehicle detection classes (car, truck, bus, motorcycle) are not filtered out by your model config. |
| A spot stays yellow (Unverified) permanently | The person may have exited outside the camera's field of view, or the confidence threshold is too high to detect the person. Try lowering the threshold slightly in Settings > System. |
| Spot counts don't match what I see in the lot | Overlapping vehicles, unusual parking angles, or poor lighting can cause detection errors. Ensure the camera has a clear top-down or angled view of the lot. |
| Summary cards all show 0 | The parking API may not be connected to the live pipeline yet. This is normal during initial setup before the inference pipeline is running. |
