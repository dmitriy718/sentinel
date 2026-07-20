# Troubleshooting Guide

## System Won't Load / Blank Screen
1. Clear your browser cache (Ctrl+Shift+Delete)
2. Try a different browser
3. Check if the Sentinel host is powered on and connected to the network
4. Try accessing the dashboard at `https://<jetson-ip>:8443`
5. If still blank, the API may be down. Contact Horizon Services.

## Can't Log In
1. Verify your email and password are correct (check caps lock)
2. If you get "Too many login attempts", wait 60 seconds and try again
3. If you forgot your password, use the approved recovery/support process
4. Clear browser cookies and try again

## Camera Shows "Stream Unavailable"
1. Check that the camera is physically connected (USB cable, network cable)
2. Go to Settings > Cameras and verify the camera shows "Enabled"
3. Check that the camera's source URI is correct (e.g., `/dev/video0` for USB)
4. Restart the system: this often resolves intermittent issues
5. If the camera is RTSP, verify it is reachable from the Sentinel host

Use the camera's **Commissioning** card to localize the failure: Broker,
Capture Heartbeat, and First Live Frame test different parts of the path.

## Laptop Camera Is Missing or Windows Selects a Phone

1. Close Camera, Teams, Zoom, OBS, video-call tabs, and other camera consumers.
2. Enable Windows Camera access, app access, and desktop-app access.
3. Disable the linked-phone/connected-camera feature under Windows mobile
   device and camera settings.
4. Remember that Windows Hello may use a separate infrared sensor that ordinary
   desktop applications cannot use as a color webcam.
5. Restart Windows after a driver/privacy change, then run Sentinel Scan again.

## Not Receiving Notifications
1. Go to Settings > Notifications and check that your channel shows "Active" (green badge)
2. Click "Send Test" to verify the channel works
3. Check your notification preferences — you may have silenced the alert type
4. For email: check your spam/junk folder
5. For Telegram: make sure you've messaged the bot at least once
6. For SMS: check your Twilio account balance

## False Alarms
1. Go to Settings > System and increase the confidence threshold (e.g., from 50% to 70%)
2. When you get a false alarm, open the alert and click "False Positive" — this helps the system learn
3. Shadows, reflections, and TV screens can trigger false alarms. Adjust camera angles if possible.
4. Review the hardware-aware recommendation in Settings > System rather than
   selecting a model by name alone.

## System is Slow / High CPU
1. Check Analytics > System Health for CPU/memory/GPU usage
2. Reduce the number of active cameras if possible
3. Lower camera resolution or FPS in camera settings
4. Return to the hardware-aware recommendation, Balanced/Efficiency mode, or a
   smaller verified YOLO11 tier; lower AI input size only after measuring the
   small-object impact.
5. If disk usage is above 80%, reduce clip retention days in Settings > System

## Dashboard Looks Wrong / Layout Broken
1. Hard refresh: Ctrl+Shift+R (or Cmd+Shift+R on Mac)
2. Clear browser cache completely
3. Try a different browser (Chrome or Firefox recommended)
4. If on mobile, try rotating your device

## Still Need Help?
Contact Horizon Services:
- **Email**: support@horizonsvc.com
- **Support**: use the verified contact shown in **Settings > Account**
- Include your system version (shown in Settings > Account > About) and a description of the issue
