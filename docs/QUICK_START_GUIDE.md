# Sentinel AI — Quick Start Guide

## What's in the Box

- NVIDIA Jetson Orin Nano 8GB
- Power adapter (USB-C or barrel jack)
- Ethernet cable
- Camera(s) — USB and/or CSI ribbon cable

## Step 1: Physical Setup

1. **Connect camera(s):**
   - **USB camera:** Plug into any USB port on the Jetson
   - **CSI camera:** Connect the ribbon cable to the CSI connector (contacts facing the board)

2. **Connect Ethernet** from the Jetson to your router/switch

3. **Connect power.** The system boots automatically (takes ~30 seconds)

## Step 2: Find Your Device

Once powered on, find the Jetson's IP address:
- Check your router's connected devices list
- Or connect a monitor to see the IP displayed on screen

## Step 3: Open the Dashboard

1. Open a web browser on your phone or computer
2. Go to: **https://YOUR-JETSON-IP:8443**
3. You'll see a security warning (self-signed certificate) — click **Advanced** → **Proceed**
4. Log in with the credentials provided by your installer

## Step 4: Setup Wizard

On first login, you'll be guided through:

1. **Camera Detection** — The system finds connected cameras automatically. Give each camera a name (e.g., "Front Door", "Parking Lot")

2. **Zone Setup** — Draw areas on the camera view that you want monitored:
   - **Restricted Area** — Get alerts when someone enters this zone
   - **Entry Line** — Count people entering and exiting
   - **Parking Spots** — Monitor which spots are occupied

3. **Notification Setup** — Choose how to receive alerts:
   - **Telegram** (recommended) — Instant alerts with photos and video clips
   - **Email** — HTML alerts with thumbnails
   - **SMS** — Text message alerts
   - **WhatsApp** — Alerts with images

## Step 5: Set Up Telegram Notifications (Recommended)

Telegram is the easiest notification channel to set up:

1. Open Telegram and search for **@BotFather**
2. Send `/newbot` and follow the prompts to create a bot
3. Copy the **bot token** (looks like `123456:ABC-DEF...`)
4. Send a message to your new bot, then visit:
   `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates`
5. Find your **chat_id** in the response
6. Enter the bot token and chat ID in Sentinel's Settings page

## Dashboard Pages

### Live View
See live camera feeds with AI detections highlighted:
- **Orange boxes** = People detected
- **Red boxes** = Weapons detected
- **Cyan boxes** = Vehicles detected

### Alerts & Clips
Review all security alerts with video clips:
- Each alert includes 10 seconds before and 20 seconds after the event
- Mark alerts as **Reviewed** or **False Positive**
- Filter by severity: Critical, High, Medium

### Parking
See which parking spots are occupied, available, or unverified:
- **Green** = Available
- **Red** = Occupied (person verified entering business)
- **Yellow** = Unverified (car parked but no one entered)

### Analytics
- **People Counter** — How many people entered/exited today
- **Alert Summary** — Types and frequency of alerts
- **System Health** — CPU, GPU temperature, disk space

### Settings
- Add or remove cameras
- Configure notification channels
- View system information

## Frequently Asked Questions

**Q: The camera feed shows "Stream unavailable"**
The detection pipeline may not be running. Contact your installer or restart the service.

**Q: I'm getting too many false alerts**
Go to Settings → adjust the confidence threshold higher (e.g., from 0.5 to 0.7). This makes the system more selective.

**Q: How long are video clips stored?**
By default, 30 days. Your installer can adjust this based on your storage capacity.

**Q: Can I access the system from outside my network?**
By default, Sentinel is only accessible on your local network. For remote access, ask your installer about VPN or Tailscale setup.

**Q: The system seems slow or cameras are choppy**
Check the Analytics page → System Health. If GPU temperature is above 80°C, the system automatically reduces frame rate to prevent overheating. Ensure adequate ventilation.

**Q: How do I change my password?**
Contact your installer to reset your password.

## Support

For technical support, contact your Sentinel AI installer.

---

*Sentinel AI v0.1.0 — Edge AI Surveillance & Business Analytics*
