# Live View

## What is Live View?
Live View shows real-time video feeds from all your cameras in a grid layout. You can expand any camera to full screen for detailed monitoring.

## What problem does it solve?
Traditional camera systems require separate monitors or clunky software. Live View puts all your cameras in one browser tab, accessible from any device on your network.

## How to use it

### Grid View
- All cameras display in a responsive grid (1 camera = full width, 2 = side by side, 3+ = 2-column grid)
- Each camera shows: live feed, camera name, resolution/fps, and online/offline status
- Hover over a camera to reveal the expand button (top right corner)

### Expanded View
- Click the expand icon or click a camera to go full-screen
- See the feed in maximum resolution with camera details
- Use the camera selector strip at the bottom to switch between cameras without leaving full-screen mode
- Click the X to return to grid view

## Tradeoffs
- MJPEG streaming uses more bandwidth than modern H.264/H.265. This is necessary because the AI inference pipeline processes raw frames.
- More cameras increase decode, CPU/GPU, memory, and storage pressure. Review
  the hardware-aware model and Edge Resource Mode in Settings > System; camera
  source resolution is configured at the camera/source rather than by the AI
  input-size control.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| "Stream unavailable" | Verify the camera is connected (check cable), enabled in Settings, and the pipeline service is running. |
| Feed is choppy/laggy | Reduce the camera FPS or resolution. Also check CPU/GPU usage in Analytics > System Health. |
| Feed has a delay | A 1-3 second delay is normal due to AI processing. If it's longer, check network congestion. |
| Camera shows offline but is connected | Restart the sentinel-api service. If it persists, check the camera source URI in Settings. |
