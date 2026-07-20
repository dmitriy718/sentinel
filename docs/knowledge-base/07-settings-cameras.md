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

### Adding a laptop or USB camera

1. Click **Scan for cameras**.
2. Wait a few seconds while Sentinel checks the laptop and connected USB
   devices.
3. Review the detected name, connection type, resolution, and frame rate.
4. Click **Add camera** next to the device you want.
5. Leave the commissioning card open until Broker, Capture, and Live View show
   ready, or follow the specific corrective action displayed.

Sentinel fills in the source type, device path or Windows camera index,
resolution, and FPS automatically. A camera already configured in Sentinel is
labeled **Already added** and cannot be added twice. Commissioning reads the
inference heartbeat and published frame; it does not open the camera a second
time.

### Adding a camera manually

Use this fallback for an RTSP camera, CSI camera, or a device path you already
know:

1. Click **Add manually**.
2. Fill in the form:
   - **Name** — A descriptive name (e.g., "Parking Lot", "Rear Entrance"). Required.
   - **Type** — Select the connection type:
     - **USB** — For USB webcams or capture devices. Use a Windows index such
       as `0` or a Linux path such as `/dev/video0`.
     - **CSI** — For MIPI CSI ribbon-cable cameras (common with Jetson). Source URI format varies by camera module.
     - **RTSP** — For IP cameras streaming RTSP. Source URI must start with `rtsp://` (e.g., `rtsp://192.168.1.50:554/stream1`).
   - **Source URI** — The device path, Windows camera index, or network address. Required.
3. Click **Save Camera**.
4. The camera appears in the list. If it is reachable, the status dot turns green.

### Windows laptop demo cameras

1. Confirm the Windows Camera app shows a real image and that any physical or
   electronic privacy shutter is open.
2. In Sentinel, go to **Settings → Cameras → Scan for cameras**.
3. Click **Add camera** beside the laptop camera.
4. Open **Live View**.

On Windows, USB source URIs are numeric DirectShow indices such as `0` or `1`.
On Jetson/Linux, they remain V4L2 paths such as `/dev/video0`.

### Default camera settings
New cameras are created with these defaults:
- **Resolution**: 1920x1080
- **FPS**: 30

These can be adjusted through the API if needed.

## Tradeoffs
- Cameras can be deleted from the list, but connection details cannot currently
  be edited in place. Delete and re-add a camera to change its source.
- USB cameras must be physically connected before adding them. If you add a USB camera entry but the device is not plugged in, it will show as offline.
- RTSP cameras are accessed over the network. Firewalls, VLANs, or incorrect credentials in the RTSP URL can prevent connection. The system validates that the URI starts with `rtsp://` but does not test connectivity at creation time.
- Adding many cameras increases CPU and GPU load. Monitor system health in Analytics after adding cameras.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Scan finds no cameras | Confirm the camera is enabled in BIOS/firmware and Windows privacy settings, close other camera applications, then click **Scan again**. |
| Camera shows red "Offline" dot | Check the physical connection. For RTSP cameras, verify the source is reachable from the Sentinel host without exposing credentials in logs. |
| "Add Camera" form rejects my source URI | On Windows, use a non-negative camera index such as `0`. On Linux, use `/dev/videoN`. RTSP URIs must start with `rtsp://`. |
| Windows feed shows a lock icon | Open the laptop's camera privacy shutter and enable **Settings → Privacy & security → Camera → Let desktop apps access your camera**. |
| Camera is online but no feed on the Dashboard | Open commissioning. If Capture is ready but Live View is waiting, allow a few seconds for the first published frame and inspect inference logs if it never arrives. |
| USB camera shows wrong device number | Linux may assign different `/dev/video` numbers after a reboot if multiple cameras are connected. Unplug and replug cameras in a consistent order, or use udev rules for persistent naming. |
| RTSP stream is choppy or delayed | Check network loss, codec/decode load, camera resolution, and host utilization. Prefer a wired path and test a lower-resolution substream. |
