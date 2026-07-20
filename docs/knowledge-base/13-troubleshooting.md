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
4. Consider switching to a more accurate model (YOLOv8s or YOLOv8m) in Settings > System

## System is Slow / High CPU
1. Check Analytics > System Health for CPU/memory/GPU usage
2. Reduce the number of active cameras if possible
3. Lower camera resolution or FPS in camera settings
4. Switch to a faster model (YOLOv8n) or lower input resolution (320px)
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
