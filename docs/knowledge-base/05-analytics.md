# Analytics

## What is the Analytics page?
The Analytics page provides business intelligence and system health data in one view. It includes people counting stats, a weekly traffic heatmap, an alert summary bar chart, and real-time system health gauges for CPU, memory, disk, GPU temperature, and uptime.

## What problem does it solve?
Raw alerts and camera feeds tell you what happened, but not the bigger picture. Analytics turns detection data into actionable insights: how busy is your location, what types of alerts are most common, and is the hardware running within safe limits.

## How to use

### People counting (top row)
Three stat cards are displayed:
- **Currently Inside** — The number of people currently in the monitored area.
- **Entered Today** — Total entries since midnight.
- **Exited Today** — Total exits since midnight.

These values update automatically every 10 seconds.

### Alert Summary chart
A bar chart showing alert counts grouped by type (e.g., "person detected", "restricted zone breach") over the last 7 days. Hover over a bar to see the exact count. This helps you identify patterns — for example, a spike in restricted-zone alerts on weekends might indicate a recurring trespasser.

### Traffic Heatmap
A 7-day-by-24-hour grid showing detection density by day-of-week and hour-of-day. Color intensity ranges from dark (no activity) to bright blue (high activity). The legend at the bottom maps colors to relative activity levels. Use this to understand peak hours and plan staffing or patrols.

### System Health
A panel of 8 gauges:
| Gauge | What it shows | Warning threshold |
|-------|---------------|-------------------|
| CPU | Processor usage percentage | Above 80% (turns red) |
| Memory | RAM usage percentage | Above 80% |
| Disk | Storage usage percentage | Above 80% |
| GPU Temp | GPU temperature in Celsius | Above 80 C |
| CPU Temp | CPU temperature in Celsius | Above 80 C |
| Disk Used | Total disk space consumed in GB | N/A |
| Uptime | How long the system has been running | N/A |
| Mode | Normal or SAFE (throttled) | Turns red if in safe mode |

System health data refreshes every 10 seconds.

## Tradeoffs
- People counting accuracy depends on camera placement and the confidence threshold. Counting works best with cameras mounted above doorways looking downward.
- The traffic heatmap currently uses simulated pattern data. Once the live pipeline is connected, it will reflect real traffic.
- Alert summary only covers the last 7 days. For longer historical analysis, use Smart Search to query specific date ranges.
- System health gauges reflect instantaneous values, not averages. A brief CPU spike may flash red and then return to normal.

## Troubleshooting

| Issue | Fix |
|-------|-----|
| People count shows 0 for everything | The live counting pipeline may not be connected yet, or no entry/exit lines are configured. Check that entry_line zones exist in your camera ROI settings. |
| Alert summary chart is empty | No alerts have been generated in the last 7 days. This can happen if the confidence threshold is very high or no cameras are active. |
| System health panel does not appear | The health API endpoint may be unreachable. Refresh the page. If it persists, the backend service may need a restart — contact Horizon Services. |
| GPU temp shows "N/A" | GPU temperature is read from the Jetson's thermal sensors. If the sensor is unavailable (e.g., running in a VM during development), this is expected. |
| Mode shows "SAFE" | The system has entered thermal throttling mode because the GPU or CPU exceeded safe temperatures. Ensure the Jetson has adequate ventilation and is not in direct sunlight. Performance will be reduced until temperatures drop. |
