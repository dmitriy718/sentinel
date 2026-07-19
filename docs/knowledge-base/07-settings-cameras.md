# Settings: Camera Management

## What is Camera Management?
The Cameras tab in Settings is where you add, view, and manage all cameras connected to your Sentinel system. Each camera entry defines how Sentinel accesses the video feed: USB device path, CSI connector, or RTSP network stream.

## What problem does it solve?
Sentinel needs to know which cameras to pull video from and how to connect to them. Without this configuration, the system has no video input and cannot perform any detection, counting, or parking analysis.

## How to use

### Viewing configured cameras
1. Go to **Settings** and select the **Cameras** tab.
2. Each camera is shown as a row with:
   - **Status dot** — Green = online and streaming. Red = offline.
   - **Camera name** — The friendly name you assigned (e.g., "Front Door").
   - **Source info** — Type (USB, CSI, or RTSP), source URI, resolution, and FPS.
   - **Enabled badge** — Green "Enabled" or gray "Disabled".

### Adding a new camera
1. Click the **Add Camera** button in the top-right corner of the Cameras card.
2. Fill in the form:
   - **Name** — A descriptive name (e.g., "Parking Lot", "Rear Entrance"). Required.
   - **Type** — Select the connection type:
     - **USB** — For USB webcams or capture devices. Source URI must start with `/dev/video` (e.g., `/dev/video0`).
     - **CSI** — For MIPI CSI ribbon-cable cameras (common with Jetson). Source URI format varies by camera module.
     - **RTSP** — For IP cameras streaming RTSP. Source URI must start with `rtsp://` (e.g., `rtsp://192.168.1.50:554/stream1`).
   - **Source URI** — The device path, Windows camera index, or network address. Required.
3. Click **Save Camera**.
4. The camera appears in the list. If it is reachable, the status dot turns green.

### Windows laptop demo cameras

1. Confirm the Windows Camera app shows a real image and that any physical or
   electronic privacy shutter is open.
2. In Sentinel, go to **Settings → Cameras → Add Camera**.
3. Select the detected **Windows Camera 0** entry. Sentinel fills in source
   type **USB** and source URI **0** automatically.
4. Save the camera, then open **Live View**.

On Windows, USB source URIs are numeric DirectShow indices such as `0` or `1`.
On Jetson/Linux, they remain V4L2 paths such as `/dev/video0`.

### Default camera settings
New cameras are created with these defaults:
- **Resolution**: 1920x1080
- **FPS**: 30

These can be adjusted through the API if needed.

## Tradeoffs
- There is currently no "Edit Camera" or "Delete Camera" button in the UI. To modify or remove a camera, contact Horizon Services or use the API directly.
- USB cameras must be physically connected before adding them. If you add a USB camera entry but the device is not plugged in, it will show as offline.
- RTSP cameras are accessed over the network. Firewalls, VLANs, or incorrect credentials in the RTSP URL can prevent connection. The system validates that the URI starts with `rtsp://` but does not test connectivity at creation time.
- Adding many cameras increases CPU and GPU load. Monitor system health in Analytics after adding cameras.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Camera shows red "Offline" dot | Check the physical connection (USB cable, network cable). For RTSP cameras, verify the URL is correct and accessible from the Jetson's network. |
| "Add Camera" form rejects my source URI | On Windows, use a non-negative camera index such as `0`. On Linux, use `/dev/videoN`. RTSP URIs must start with `rtsp://`. |
| Windows feed shows a lock icon | Open the laptop's camera privacy shutter and enable **Settings → Privacy & security → Camera → Let desktop apps access your camera**. |
| Camera is online but no feed on the Dashboard | The camera may be disabled. Check that the Enabled badge shows green. If it shows "Disabled", the camera was turned off in configuration. |
| USB camera shows wrong device number | Linux may assign different `/dev/video` numbers after a reboot if multiple cameras are connected. Unplug and replug cameras in a consistent order, or use udev rules for persistent naming. |
| RTSP stream is choppy or delayed | This is usually a network bandwidth issue. Reduce the RTSP stream resolution at the camera itself, or ensure the Jetson is on a wired (not Wi-Fi) connection. |
