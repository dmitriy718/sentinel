# Settings: System

The System tab contains the Readiness Center and controls detection sensitivity,
selected model/precision/input size, edge resource mode, clip retention, and
pipeline toggles.

## Readiness Center

Readiness checks the local database, Redis, model integrity/provenance, tenant
camera heartbeats, and storage headroom. It is stricter than a green API
liveness light. The continuity line reports pending and quarantined work
without showing event payloads. Installers can download a commissioning report
or sanitized support bundle from the same card.

## Safe tuning

- **Confidence threshold**: higher values reduce detections and may miss real
  events; lower values increase sensitivity and false positives.
- **Model**: compact models generally need less memory and compute. Accuracy
  must be evaluated on the site's footage rather than inferred from size alone.
- **Precision**: FP16 requires compatible acceleration. INT8 requires a
  calibrated TensorRT engine. Unsupported combinations fail explicitly.
- **Input size**: larger inputs can help small-object detection while increasing
  latency and memory.
- **Edge resource mode**: Efficiency reduces frame sampling, Balanced is the
  default, and Detail uses available headroom. Thermal protection can always
  reduce sampling further.
- **Retention**: longer retention consumes more storage and must be sized using
  actual clip creation rates.

Model and inference changes require a compatible artifact with verified
checksum and provenance records and may require inference restart. Runtime will
not download one silently.

Change one control at a time. Test both day and night scenes, record resource
use and missed/false events, and retain a rollback value.

## Troubleshooting

| Issue | Action |
|---|---|
| A model is unavailable | Ask an operator to provision and verify the artifact, checksum, and provenance. |
| INT8 is rejected | Supply a calibrated target-specific TensorRT engine. |
| Inference slowed | Restore the prior model/input, then inspect camera resolution, CPU/GPU, RAM, and temperature. |
| Disk is filling | Shorten retention, review clip rate/resolution, and expand approved storage if needed. |
| A field is read-only | It is deployment- or license-managed; use the verified support contact in Account. |
