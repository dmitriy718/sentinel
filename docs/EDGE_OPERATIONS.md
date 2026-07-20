# Edge Operations

This guide describes the operational features added in Sentinel 2.1.0 and the
resource rules that keep them suitable for ARM64 edge devices.

## Readiness states

The Readiness Center is the installation source of truth. A generic process
health response means the API is alive; it does not mean the model or cameras
are ready. Resolve these checks in order:

1. database query;
2. Redis connection;
3. model checksum and provenance;
4. camera inference heartbeat and live frame; and
5. writable storage with at least ten percent free.

Readiness is tenant-scoped. It does not display another tenant's camera count,
queue rows, storage use, or destination configuration.

## Camera commissioning

Scan probes a small, bounded set of native camera candidates. Adding a detected
camera preserves the measured source, backend, resolution, and FPS. The
commissioning card then watches runtime-owned Redis metadata; it never grabs
the camera from the browser/API while inference is using it.

On Windows, prefer a source such as `0@dshow` when DirectShow succeeds and MSMF
does not. Windows Hello infrared sensors may remain reserved for biometric
login and are not substitutes for the integrated color webcam.

## Resource modes

| Mode | Sampling intent | Recommended use |
|---|---|---|
| Efficiency | Lowest sampling and power | Orin Nano, passive/limited cooling, multi-camera demos |
| Balanced | Moderate sampling | Default workstation and actively cooled Jetson |
| Detail | Highest allowed sampling | Measured headroom and detail-sensitive scenes |

Thermal control applies an additional frame divisor. The effective divisor is
always the more protective of resource mode and thermal state. Critical event
classes are not disabled by a resource-mode change.

## Continuity ledger

The ledger reports:

- Redis consumer-group pending entries;
- bounded dead-letter entries;
- tenant notification deliveries awaiting their due time;
- tenant webhook deliveries awaiting their due time; and
- terminal webhook failures.

`data_loss_detected` means the dead-letter stream contains quarantined work
that needs operator review. The ledger intentionally excludes payloads.

## Alert budgets

An hourly budget limits repetitive noncritical delivery for each user/channel.
It does not remove the underlying alert or evidence. Critical alerts bypass
the budget. Start with 60 per hour and lower it only after observing the
customer's real event rate.

## Storage runway

When recent clip history exists, runway uses up to a 30-day measured window of
ready tenant clips. Otherwise it labels the result as a configured assumption.
Usable free bytes are the smaller of physical free space and remaining tenant
quota. Retention marks missing/deleted artifacts so the UI does not promise a
clip that no longer exists.

## Edge sizing rules

- One shared compact model per inference process.
- Batch size 1 on 8 GB unified-memory devices unless a soak test proves room.
- Bounded stream, retry, timelapse, export, support-bundle, and spool batches.
- Headless OpenCV for Linux; no GUI packages in the generic inference image.
- No OpenCV or Torch in the small core API/worker image.
- Vendor Torch/CUDA/TensorRT/NumPy/OpenCV remain untouched in the Jetson image.
- Optional face, natural-language, plate, and special-object pipelines remain
  disabled unless their complete capability contract is installed.

The commissioning report is a snapshot, not a capacity guarantee. Validate
the exact camera codecs, resolution, FPS, model, enclosure, and ambient
temperature on the saleable target configuration.
