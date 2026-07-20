# Internal Architecture Notes

Sentinel is a portable edge application, not a single-hardware appliance.
Refer to `../TECHNICAL_REFERENCE.md` for the authoritative component and data
flow.

## Support invariants

- The API/control plane must run on AMD64 and ARM64.
- One inference process loads one model and owns isolated per-camera state.
- Current frames are disposable; alert work is durable and acknowledged.
- SQLite, clips, models, logs, backups, exports, and secrets use persistent
  site storage.
- Every database/media operation remains role- and tenant-scoped.
- Runtime inference never downloads a model.
- Optional capabilities report unavailable rather than crashing core service.
- No camera, network request, queue, buffer, subprocess, or retry is unbounded.

## Deployment profiles

- Windows native: engineering and local demonstrations, with DirectShow and
  optional workstation CUDA.
- Generic Linux container: AMD64/ARM64 CPU portability.
- Jetson container: ARM64 JetPack 6.1 with NVIDIA CUDA-integrated packages.

Record the real CPU, GPU, RAM, OS, architecture, model, camera mix, and
temperature in every performance investigation. Do not quote a historical
single-camera FPS as a product guarantee.
