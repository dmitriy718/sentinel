# Settings: System Configuration

## What is System Configuration?
The System tab in Settings controls how Sentinel's AI inference pipeline behaves: what model it uses, how sensitive it is, how long clips are kept, and whether certain pipeline features are active. This is where you tune the balance between detection accuracy, speed, and storage usage.

## What problem does it solve?
Every deployment is different. A busy retail store needs different sensitivity than a quiet warehouse. System settings let you tailor the AI to your environment without touching code or config files.

## How to use

### Pipeline Controls
Two toggle switches at the top of the System tab take effect immediately (no save/restart needed):

- **Save Alert Clips** — When ON, Sentinel records a 30-second video clip each time an alert fires. When OFF, alerts are logged but no video is stored. Turn this off to save disk space if you only need real-time monitoring.
- **Detect All Objects** — When ON, the system alerts on any person or vehicle even if no specific zones are configured. When OFF, only zone-based detections trigger alerts. Turn this off if you have zones defined and want to ignore activity outside them.

### AI Inference settings
These require clicking **Save & Apply** after changes. A pipeline restart is needed for them to take effect.

| Setting | Options | What it does |
|---------|---------|--------------|
| **Confidence Threshold** | Slider from 10% to 95% | Minimum confidence score required for a detection to generate an alert. Higher values reduce false alarms but may miss real events. Start at 50% and adjust based on your false positive rate. |
| **Model** | YOLOv8n (fastest), YOLOv8s (balanced), YOLOv8m (most accurate) | Selects the AI model. Smaller models run faster but are less accurate. YOLOv8s is the recommended default for Jetson Orin Nano. |
| **Precision** | FP16 (recommended), FP32 (higher precision), INT8 (fastest) | Controls the numerical precision of inference. FP16 is the best balance for Jetson hardware. INT8 is fastest but may reduce accuracy. FP32 is slowest but most precise. |
| **Input Resolution** | 320px (fast), 480px (balanced), 640px (default) | The resolution at which frames are fed to the model. Higher resolution detects smaller objects but uses more GPU power. |

### Storage settings
| Setting | Range | What it does |
|---------|-------|--------------|
| **Clip Retention (Days)** | 1 to 365 | How many days to keep recorded alert clips before automatic deletion. Default is 30 days. |
| **Storage Quota** | Read-only | Your total allocated storage, set by your subscription tier. Displayed but not editable. Contact Horizon Services to change. |

### Saving changes
Click the **Save & Apply** button at the top of the tab. The system writes changes to the configuration file on the Jetson. A notification confirms the save, and the response indicates whether a pipeline restart is required.

## Tradeoffs
- Lowering the confidence threshold catches more events but increases false alarms. Raising it reduces noise but may miss legitimate detections.
- Switching from YOLOv8n to YOLOv8m improves accuracy but roughly doubles inference time per frame, which may reduce FPS on busy multi-camera setups.
- INT8 precision gives the best throughput but quantization can degrade detection quality, especially for small or distant objects.
- Reducing input resolution from 640px to 320px nearly halves GPU load but makes it harder to detect objects far from the camera.
- Setting retention to a very high number (e.g., 365 days) may fill your storage quota. Monitor disk usage in Analytics > System Health.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| Changes saved but nothing seems different | AI inference settings require a pipeline restart. The system should restart automatically, but if it does not, contact Horizon Services. |
| "Config file not found on device" error | The configuration file is missing from the expected location on the Jetson. This should not happen in normal operation. Contact Horizon Services. |
| Too many false alarms | Increase the confidence threshold (e.g., from 50% to 70%) and consider switching to YOLOv8s or YOLOv8m for better accuracy. |
| System is slow after changing model | You may have selected a model too heavy for your camera count. Try reducing the input resolution or switching back to a lighter model. Check system health gauges for CPU/GPU overload. |
| Disk space filling up fast | Reduce clip retention days, or toggle off "Save Alert Clips" if you do not need recorded evidence. Also consider lowering camera resolution to reduce clip file sizes. |
| Storage Quota field is grayed out | This is intentional. Storage quota is tied to your subscription and can only be changed by contacting Horizon Services at support@horizonsvc.com or 1-800-HORIZON. |
