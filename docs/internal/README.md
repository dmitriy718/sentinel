# Horizon Services — Internal Support Manual

**Product:** Sentinel AI (Edge AI Surveillance & Business Analytics)
**Hardware:** NVIDIA Jetson Orin Nano 8GB
**Version:** 1.0.0

This manual is for Horizon Services staff providing technical support to Sentinel customers. All procedures assume SSH access to the customer's Jetson device.

## Quick Reference

| Resource | Location |
|----------|----------|
| SSH hostname | `jetson` (or customer-specific IP) |
| Config file | `/opt/sentinel/config/sentinel.yaml` |
| Python venv | `/opt/sentinel/venv` |
| SQLite database | `/mnt/sentinel-data/analytics/sentinel.db` |
| Video clips | `/mnt/sentinel-data/clips/` |
| Model files | `/mnt/sentinel-data/models/` |
| Logs | `/mnt/sentinel-data/logs/` |
| Backups | `/mnt/sentinel-data/backups/` |
| Web UI | `https://<jetson-ip>:8443` |
| API (direct) | `http://127.0.0.1:8000` |

## Systemd Services

| Service | Purpose | Command |
|---------|---------|---------|
| `sentinel-api` | FastAPI/Uvicorn API server | `sudo systemctl status sentinel-api` |
| `sentinel-inference` | Camera capture + YOLO detection pipeline | `sudo systemctl status sentinel-inference` |
| `sentinel-worker` | Alert persistence + notification dispatch | `sudo systemctl status sentinel-worker` |
| `sentinel-watchdog` | Health monitoring, thermal management, backups | `sudo systemctl status sentinel-watchdog` |
| `nginx` | Reverse proxy, serves React SPA + API | `sudo systemctl status nginx` |
| `redis-server` | Message broker, frame cache, health data | `sudo systemctl status redis-server` |

## Documents

| Document | Contents |
|----------|----------|
| [01 — System Architecture](01-system-architecture.md) | How Sentinel works end-to-end: components, data flow, services, storage |
| [02 — Common Issues](02-common-issues.md) | Detailed troubleshooting for the most frequent support tickets |
| [03 — Deployment Guide](03-deployment-guide.md) | How to push updates, restart services, verify health, and roll back |
| [04 — Customer Config](04-customer-config.md) | Editing config, env var overrides, subscription tiers, password resets |
| [05 — Escalation Procedures](05-escalation-procedures.md) | Severity levels, who handles what, contact chain, SLA targets |

## Support Contact

- **Email:** support@horizonsvc.com
- **Phone:** 1-800-HORIZON
