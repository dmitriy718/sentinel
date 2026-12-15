# Sentinel Camera Bridge: USB Cameras on Another Computer

Use the **Sentinel Camera Bridge** (`scripts/camera_bridge.py`) whenever USB or V4L2 cameras are plugged into one Linux computer—such as a front-desk PC or mini-PC mounted near the doorway—while Sentinel 3.0 runs on a separate NVIDIA GPU server or Jetson Orin elsewhere on your local network or Tailscale mesh.

The bridge discovers valid V4L2 video-capture devices, captures compressed MJPEG streams where supported, encodes H.264 once, and publishes password-protected RTSP-over-TCP streams (`1400`-byte packets) that Sentinel's **First-Run Camera Wizard** (`/setup`, see [`QUICK_START_GUIDE.md`](QUICK_START_GUIDE.md)) discovers and commissions in one step.

> **When you do NOT need the Camera Bridge:**
> - **Networked IP / ONVIF cameras**: Add them directly in `/setup` under **Networked → IP or ONVIF camera**.
> - **USB cameras plugged directly into the Sentinel GPU host**: Pass the host V4L2 device into the containers using `docker-compose.camera.yml` (`SENTINEL_VIDEO_DEVICE=/dev/video0`) and scan locally—see [`QUICK_START_GUIDE.md`](QUICK_START_GUIDE.md).

---

## 1. Requirements

- **USB-camera host**:
  - Linux (`x86_64` or `arm64`) with V4L2 capture nodes (`/dev/video*`) and user membership in the `video` group (`sudo usermod -aG video $USER`).
  - `ffmpeg` with `libx264` (`sudo apt update && sudo apt install -y ffmpeg v4l-utils`).
  - Python `3.10` or newer (uses standard library only—no `pip install` required).
  - One-time HTTPS access to GitHub on first run so the script can download and SHA-256-verify pinned **MediaMTX `v1.22.1`** (`654fefea…31d13` on `amd64`, `8e87db9f…53bf7` on `arm64`), stored at `~/.config/sentinel-bridge/mediamtx-v1.22.1` (`0700`).
- **Network path**:
  - The Sentinel GPU server (`api` and `inference` containers on the `backend` network) must reach the USB-camera host over a **private LAN** or **Tailscale** on **TCP `9997`** (authenticated stream-discovery API) and **TCP `8554`** (RTSP-over-TCP video).
  - RTSP is authenticated but unencrypted on the wire—**never** port-forward or expose TCP `8554` or `9997` to the public internet.

---

## 2. Step-by-step setup with the First-Run Camera Wizard

1. **Download `camera_bridge.py` from Sentinel**:
   - Open the **First-Run Camera Wizard** in Sentinel (launches automatically on first login, or navigate to `/setup` at any time; see [`QUICK_START_GUIDE.md`](QUICK_START_GUIDE.md)).
   - Select **Networked** → **Cameras on another computer**, and download `camera_bridge.py` directly from your appliance (`GET /api/camera-bridge/script`).
2. **Verify and start the bridge on the USB-camera computer**:
   ```bash
   python3 camera_bridge.py list      # list detected V4L2 capture cameras (cam1, cam2, ...)
   python3 camera_bridge.py run       # verify MediaMTX, start streaming, and print credentials
   ```
   `run` prints the bridge computer's private IP address(es), username (`sentinel`), and generated read-only password. You can reprint these at any time without restarting streams:
   ```bash
   python3 camera_bridge.py show
   ```
3. **Discover and add streams in Sentinel's wizard**:
   - Return to `/setup` (**Networked → Cameras on another computer**).
   - Enter the bridge host's LAN or Tailscale IP address, username `sentinel`, and the printed password, then click **Find cameras** (`POST /api/camera-bridge/discover`).
   - Select one or more ready cameras (`cam1`, `cam2`, up to 16 streams), assign descriptive names, and click **Add cameras** (`POST /api/camera-bridge/add`). Sentinel validates your camera license cap, encrypts the credentialed RTSP URLs at rest, and attaches live `CaptureReader` threads automatically.
4. **Install as a persistent background service**:
   - Stop the foreground `run` test (`Ctrl+C`) and install the `systemd --user` unit so the bridge starts automatically across reboots:
     ```bash
     python3 camera_bridge.py install
     sudo loginctl enable-linger "$USER"   # keep user service running before desktop login
     systemctl --user status sentinel-camera-bridge
     ```

---

## 3. How media capture & transport work (MJPEG + TCP RTSP `1400`-byte packets)

USB webcams and multi-host networks commonly fail under naive raw-YUV or UDP RTSP defaults. `camera_bridge.py` avoids both bottlenecks automatically:

1. **V4L2 capture-node filtering**: Modern UVC webcams expose two `/dev/video*` device nodes per physical camera (one video capture node and one metadata node). `camera_bridge.py` queries `VIDIOC_QUERYCAP` via `ioctl` and publishes only true `V4L2_CAP_VIDEO_CAPTURE` nodes.
2. **Automatic MJPEG USB capture**: Before building each camera's pipeline, the bridge runs `ffmpeg -f v4l2 -list_formats compressed -i /dev/videoN`. Whenever the camera supports compressed **MJPEG**, the bridge passes `-input_format mjpeg` so multiple `1280×720@15` cameras can share a single USB controller without saturating USB 2.0 bus bandwidth.
3. **Single zero-latency H.264 encode over TCP (`1400`-byte packets)**: Each camera is encoded once (`-c:v libx264 -preset veryfast -tune zerolatency -pix_fmt yuv420p -g <2*fps> -b:v 2500k`) and published to local MediaMTX with:
   ```text
   -f rtsp -rtsp_transport tcp -pkt_size 1400
   ```
   MediaMTX is locked to `rtspTransports: [tcp]` (with `rtmp`, `hls`, `webrtc`, `srt`, and `moq` disabled). Forcing TCP RTSP with **`1400`-byte packets** prevents UDP reorder/drop artifacts on congested Wi-Fi and avoids IP fragmentation over VLANs and Tailscale/WireGuard tunnels (`1280`–`1420` byte MTU).

### Resolution & frame-rate tuning

Both `run` and `install` accept `--width` (default `1280`), `--height` (default `720`), and `--fps` (default `15`):

```bash
python3 camera_bridge.py install --width 1280 --height 720 --fps 15
```

> **Early Warning FPS note:** If the bridged cameras will run Sentinel 3.0 **Early Warning Physical Events**, keep `--fps 15` (default). Confrontation patterns (`contact_impulse`, `multi_person_rapid_movement`) require at least `12` effective posed FPS (`8` FPS for `rapid_approach`, `6` FPS for `person_down` and `weapon_near_hand`); lowering `--fps` below a pattern's minimum causes Sentinel to mark that pattern `inactive_low_fps`.

---

## 4. Network & firewall configuration

### Required ports (inbound on USB-camera host from Sentinel GPU server)

| Port | Protocol | Service | Purpose |
|---|---|---|---|
| `9997` | TCP | MediaMTX HTTP API (`/v3/paths/list`) | Authenticated (`sentinel` user) stream discovery when clicking **Find cameras** in `/setup` |
| `8554` | TCP | MediaMTX RTSP (`rtspTransports: [tcp]`) | Authenticated H.264 RTSP pull by Sentinel's `api` and `inference` containers |

### Recommended host firewall rules (least privilege)

Allow TCP `8554` and `9997` **only** from your Sentinel GPU server's LAN or Tailscale IP (replace `192.168.1.50` below with your Sentinel server's IP):

**Ubuntu / Debian (`ufw`):**

```bash
sudo ufw allow from 192.168.1.50 to any port 8554 proto tcp comment 'Sentinel RTSP pull'
sudo ufw allow from 192.168.1.50 to any port 9997 proto tcp comment 'Sentinel Bridge discovery'
sudo ufw status numbered
```

**RHEL / Fedora / Rocky (`firewalld`):**

```bash
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.1.50/32" port protocol="tcp" port="8554" accept'
sudo firewall-cmd --permanent --add-rich-rule='rule family="ipv4" source address="192.168.1.50/32" port protocol="tcp" port="9997" accept'
sudo firewall-cmd --reload
```

### Private-address security policy (SSRF protection)

To prevent server-side request forgery, `sentinel/api/camera_bridge.py` resolves the bridge hostname/IP and **only** connects to private addresses:

- **IPv4 Private (RFC 1918)**: `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`
- **Tailscale / CGNAT**: `100.64.0.0/10`
- **IPv6 Unique-Local**: `fc00::/7`

Public internet addresses, loopback (`127.0.0.1` / `::1`), link-local (`169.254.0.0/16` / `fe80::/10`), and multicast addresses are rejected with `HTTP 400`.

### Credential isolation

- Bridge state lives in `~/.config/sentinel-bridge/` (`0700`, overridable via `SENTINEL_BRIDGE_HOME`), with per-bridge random tokens in `bridge.json` (`0600`) and generated MediaMTX config in `mediamtx.yml` (`0600`).
- Local `ffmpeg` processes authenticate as `publisher` (bound strictly to `127.0.0.1` / `::1` with `publish`-only permission).
- Sentinel authenticates as `sentinel` (`read` and `api` permissions only—it cannot publish or reconfigure MediaMTX), and stores the resulting RTSP URL encrypted via AES-256-GCM in `sentinel.db`.

---

## 5. Multi-camera verification checklist

When sharing 2 or more USB cameras from one bridge computer, run through these checks before completing site commissioning:

1. **Confirm distinct V4L2 nodes & USB bus topology**:
   ```bash
   python3 camera_bridge.py list
   lsusb -t
   ```
   Verify every physical camera appears once (`cam1`, `cam2`, …) and inspect `~/.config/sentinel-bridge/cameras.json` after starting `run` or `install` to confirm path-to-device mappings. If 3+ HD webcams share a single USB 2.0 root hub (`480M`), distribute them across separate USB 3.0 ports/controllers so V4L2 `VIDIOC_STREAMON` never fails with `No space left on device (ENOSPC)`.
2. **Verify every stream reports `ready: true`**:
   - In Sentinel's `/setup` wizard, click **Find cameras** and verify every listed `camN` stream shows **Ready** before adding. If a stream is listed as not ready, check `journalctl --user -u sentinel-camera-bridge -n 50` and ensure no desktop browser or video call app (`fuser -v /dev/video*`) holds the device.
3. **Validate AI Vision Live View smoothness on the GPU server**:
   - Open Sentinel's **Live View** for all bridged cameras simultaneously. Confirm smooth source-rate playback, active **Live Model Trace** updates, and zero reconnect loops over a 10-minute observation window.
4. **Verify reboot persistence**:
   - Reboot the USB-camera computer without logging into a graphical desktop session (`loginctl enable-linger` enabled) and confirm Sentinel reconnects all bridged streams automatically within 30 seconds.

---

## 6. Troubleshooting

For broader appliance diagnostics, see [`TROUBLESHOOTING_RUNBOOK.md`](TROUBLESHOOTING_RUNBOOK.md).

| Symptom | Verification & Fix |
|---|---|
| Wizard reports `"Bridges must be on your local network or a private network such as Tailscale"` | Do not enter `localhost`, `127.0.0.1`, or a public WAN IP. Use the bridge host's LAN IP (`192.168.x.x` / `10.x.x.x`) or Tailscale IP (`100.x.y.z`) printed by `python3 camera_bridge.py show`. |
| Wizard reports `"Could not reach the camera bridge at that address"` | Confirm `sentinel-camera-bridge` is active (`systemctl --user status sentinel-camera-bridge`) and TCP `9997` + `8554` are open on the bridge host firewall to the Sentinel server IP. |
| Wizard reports `"The bridge rejected the username or password"` | Username must be `sentinel`. Re-check the password via `python3 camera_bridge.py show`. |
| Camera appears in `list` but shows not ready (`ready: false`) | Another local application holds `/dev/videoN` (`fuser -v /dev/video*`), or two high-bandwidth cameras saturated one USB 2.0 hub. Close competing apps, move one camera to a separate USB controller, or lower `--width`/`--height`/`--fps` and re-run `install`. |
| Choppy video or frame drops across rooms | Switch the bridge computer from congested Wi-Fi to wired Ethernet, or reduce `--fps 10` (for non-Early-Warning cameras) / `--width 960 --height 540`. |
| Newly plugged-in USB camera does not appear in wizard | Re-run `python3 camera_bridge.py list` and `systemctl --user restart sentinel-camera-bridge` so `mediamtx.yml` regenerates its `camN` paths, then click **Find cameras** in `/setup`. |
