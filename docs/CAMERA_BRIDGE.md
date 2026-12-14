# Camera bridge: cameras plugged into another computer

Use the camera bridge when USB cameras are plugged into one computer and Sentinel runs on a different one. A common case is a desktop next to the cameras with Sentinel on a GPU server elsewhere on the network. The bridge publishes each camera as a password-protected RTSP stream, and Sentinel's setup wizard finds and adds those streams.

## Requirements

- Linux with V4L2 cameras (`/dev/video*`) and `ffmpeg` (`sudo apt install ffmpeg`).
- Python 3.10 or newer (standard library only).
- On the first run, the bridge downloads the pinned MediaMTX v1.22.1 server once and verifies its SHA-256 before running it.
- The Sentinel server must reach the bridge computer on TCP 8554 (RTSP) and 9997 (stream list). Use your LAN or a private network such as Tailscale. RTSP is not encrypted on the wire, so do not expose these ports to the internet.

## Setup

1. In Sentinel, open the setup wizard (it opens automatically on first run, or go to `/setup`). Choose **Networked** → **Cameras on another computer**, and download `camera_bridge.py` from the link shown.
2. On the computer with the cameras:
   ```bash
   python3 camera_bridge.py list      # show detected cameras
   python3 camera_bridge.py run       # start sharing (Ctrl+C to stop)
   ```
   `run` prints the addresses, username, and password to enter in the wizard. `python3 camera_bridge.py show` prints them again at any time.
3. Back in the wizard, enter the bridge computer's address, username `sentinel`, and the password, then select **Find cameras**. Pick the cameras to add.
4. To keep the bridge running across reboots and logins:
   ```bash
   python3 camera_bridge.py install   # systemd --user service
   ```

Options for `run` and `install`: `--width` (default 1280), `--height` (default 720), and `--fps` (default 15). Cameras that support MJPEG are captured as MJPEG and encoded once to H.264.

## Security

- Credentials and state live in `~/.config/sentinel-bridge/bridge.json` (mode 600). The password is generated per bridge.
- There are two accounts: `publisher`, used locally by ffmpeg, and `sentinel`, which can only read streams.
- The Sentinel server only accepts bridge addresses that are private (RFC 1918), CGNAT/Tailscale (100.64.0.0/10), or IPv6 unique-local (fc00::/7). It rejects public, loopback, link-local, and multicast addresses.
- Stream addresses are stored encrypted in Sentinel's database like any other camera credential.

## Troubleshooting

| Symptom | Check |
|---|---|
| Wizard says it cannot reach the bridge | The bridge is running (`run` or `install`), and the server can reach TCP 9997 (check your firewall). |
| A camera is listed but not ready | Another program is using the camera. Close it, or unplug and replug the camera. |
| Choppy video | Lower `--fps` or the resolution; check Wi-Fi quality between the two computers. |
| The password was lost | `python3 camera_bridge.py show`. |
