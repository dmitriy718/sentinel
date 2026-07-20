# Horizon Services Sentinel Support Manual

Applies to Sentinel 2.2.0 on Windows, generic Linux AMD64/ARM64, and JetPack
6.1 Jetson deployments.

## Canonical references

| Need | Document |
|---|---|
| Product startup and camera scan | `../QUICK_START_GUIDE.md` |
| Runtime/data architecture | `../TECHNICAL_REFERENCE.md` |
| Windows and Linux diagnosis | `../TROUBLESHOOTING_RUNBOOK.md` |
| Jetson ARM64 procedure | `../ARM64_JETSON_DEPLOYMENT.md` |
| Security boundary | `../SECURITY.md` |
| Release gate | `../RELEASE_CHECKLIST.md` |
| Feature availability | `../CAPABILITY_MATRIX.md` |

The files in this directory add staff workflow and escalation rules. They do not
authorize bypassing authentication, directly rewriting password hashes,
disabling tenant checks, or copying customer video into tickets.

Always identify the actual host using `/api/system/info`; never assume a device
is a Jetson from its customer name or installation history.
