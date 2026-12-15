# Outbound Data, Air-Gapped Operation & Support Artifacts

Sentinel 3.0 is engineered for **zero cloud exfiltration** and fully **air-gapped runtime operation**. All video decoding, object detection, ByteTrack tracking, YuNet/SFace face recognition, and RTMPose-t Early Warning physical-event scoring execute locally on the appliance's GPU.

---

## 1. Air-Gapped & Zero-Cloud-Exfiltration Guarantee

- **Zero runtime outbound connections by default:** When no optional webhooks, messaging providers, or remote-management URLs are configured, Sentinel initiates **zero** outbound network connections.
- **No runtime model downloads:** `inference`, `sentinel-faces`, and `PatternStage` verify local model files against code-pinned byte lengths and SHA-256 digests at startup and **never** contact GitHub, OpenMMLab, PyPI, Hugging Face, or Horizon Services to fetch missing weights.
- **Biometrics and live frames never leave the host:**
  - 128-d SFace biometric templates (`known_face_samples`, `face_suppression_templates`) are encrypted at rest with AES-256-GCM (`face-embedding-v1`) and decrypted only in local service RAM.
  - Live AI Vision frames and encrypted head crops (`face-crop-v1`) travel solely over `redis-transient` (`--appendonly no --save ""`) on the host-internal Docker `transient` network (`internal: true`, no default gateway).
  - Early Warning pose keypoints (`17 × (x, y, conf)`) exist only in volatile memory and live WebSocket overlay packets (`pt.sk`), never on disk or in outbound payloads.
- **Live outbound transparency (`GET /api/system/outbound-map`):** Any authenticated tenant user can query `/api/system/outbound-map` (also included in support bundles) to inspect `local_processing: true` alongside every enabled destination hostname and notification channel without exposing secrets.

---

## 2. SHA-256 Pinned Model Provisioning

Model provisioning (`scripts/download_models.py`) is an explicit administrative step run during image build, initial staging, or offline USB transfer before air-gapped deployment. Downloads allow only HTTPS from `github.com` or `download.openmmlab.com`, enforce hard byte-count ceilings during streaming (aborting before disk fill if upstream sends extra bytes), verify 64-character SHA-256 digests with constant-time `hmac.compare_digest`, and atomically `os.replace` verified files into place.

### Ultralytics YOLO11 Detectors (`sentinel/inference/recommendation.py`)
Source: `https://github.com/ultralytics/assets/releases/download/v8.3.0/<filename>` (SPDX: `AGPL-3.0`)

| Model | Filename | Exact Size (Bytes) | Pinned SHA-256 Digest |
|---|---|---:|---|
| `yolo11n` | `yolo11n.pt` | `5,613,764` | `0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1` |
| `yolo11s` | `yolo11s.pt` | `19,313,732` | `85a76fe86dd8afe384648546b56a7a78580c7cb7b404fc595f97969322d502d5` |
| `yolo11m` | `yolo11m.pt` | `40,684,120` | `d5ffc1a674953a08e11a8d21e022781b1b23a19b730afc309290bd9fb5305b95` |
| `yolo11l` | `yolo11l.pt` | `51,387,343` | `9ebd0e09d59811db4b1d61e2bc6730649608b1ac47f8dd01e2da6bca7c20023f` |
| `yolo11x` | `yolo11x.pt` | `114,636,239` | `7bc158aa95c0ebfdd87f70f01653c1131b93e92522dbe15c228bcd742e773a24` |

### OpenCV Zoo Face Models (`sentinel/faces/model_manifest.py`, `--face`)
Source: `https://github.com/opencv/opencv_zoo/raw/48b10fa505aeb51fbd127fc60a5c660040e823b7/models/...`

| Model Key | Filename | Exact Size (Bytes) | Code SPDX | Pinned SHA-256 Digest |
|---|---|---:|---|---|
| `yunet-2026may` | `face_detection_yunet_2026may.onnx` | `229,738` | `MIT` | `ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0` |
| `yunet-2023mar` | `face_detection_yunet_2023mar.onnx` | `232,589` | `MIT` | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` |
| `sface-2021dec` | `face_recognition_sface_2021dec.onnx` | `38,696,353` | `Apache-2.0` | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` |

### OpenMMLab RTMPose-t Pose Model (`sentinel/patterns/manifest.py`, `--pose`)
Source: `https://download.openmmlab.com/mmpose/v1/projects/rtmposev1/onnx_sdk/rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.zip`

| Artifact | Filename / Zip Member | Exact Size (Bytes) | Code SPDX | Pinned SHA-256 Digest |
|---|---|---:|---|---|
| SDK Archive | `rtmpose-t_simcc-body7_pt-body7_420e-256x192-026a1439_20230504.zip` | `12,547,710` | `Apache-2.0` | `937003a70832d9cc34ea16927f504792f3133e92dda1b9c626236bbbe9e805cb` |
| Extracted ONNX | `rtmpose-t_body7_end2end.onnx` (`.../end2end.onnx`) | `13,350,364` | `Apache-2.0` | `a6c2f6a3896a4d51131d14d7a80a3d08b50f559af5a58a45d5b098aef510a70f` |

For air-gapped installations, copy the verified files into `<models_dir>`, `<models_dir>/face`, and `<models_dir>/pose` (default `/mnt/sentinel-data/models/{,face,pose}`); runtime loaders check the code-pinned hashes directly and never consult sidecars or the network. See [legal/MODEL_PROVENANCE.md](legal/MODEL_PROVENANCE.md) for dataset licensing terms.

---

## 3. Optional Outbound Integrations & Payload Minimization

Every outbound channel is opt-in and tenant- or operator-configured:

| Category | Transport Controls | Transmitted Fields | Excluded Data (Never Sent) |
|---|---|---|---|
| **Webhooks** (`/api/webhooks`, max 10/tenant) | HTTPS public IP only (SSRF DNS/IP check), `follow_redirects=False`, `trust_env=False`, 3 s connect / 10 s total timeout, `X-Sentinel-Signature` HMAC-SHA256, auto-disabled after 10 failures. | `event` (`alert.created`, `alert.updated`, `incident.created`, `incident.closed`), `delivery_id`, `timestamp`, alert/camera/zone IDs, `alert_type`, `severity`, `confidence` / uncalibrated score. Pattern alerts always carry `bbox: null`. | Raw video or JPEG bytes, 128-d face embeddings, encrypted face crops, pose keypoints, ByteTrack `track_id`s, face gallery names (by default). |
| **Email / Slack / Telegram / SMS / WhatsApp** | Per-user encrypted `notification_prefs`, hourly per-channel notification budgets (critical & welfare bypass capped at 10/camera-hour). Attachments (`sentinel/notifications/media.py`) must resolve inside `storage.clips_dir` with extension & byte-size caps. | Formatted alert summary: event display label, stage/severity, camera name, UTC timestamp, and mandatory SOP verification note. Optional alert clip/thumbnail from `clips_dir` when channel supports attachments. | Routine `face_recognized` sightings (log-only, never notified), face crops/names from `faces_dir`, DPIA PDFs from `pattern-dpia`, raw biometric vectors, keypoints, `track_id`s, or percentages on uncalibrated scores. |
| **Remote Heartbeat** (`remote.admin_url`, optional) | HTTPS public destination, no redirects, no ambient proxy, tight timeout, sanitized errors. | Device ID, Sentinel version, license validity/expiry summary, and allowlisted appliance health counters. | Footage, thumbnails, biometrics, identities, database rows, logs, or credentials. |

---

## 4. Support Bundle & Commissioning Report Allow-List

`GET /api/system/support-bundle` (`sentinel-support-bundle.zip`) and `GET /api/system/commissioning-report` assemble strictly allowlisted diagnostic JSON documents:
- `readiness.json` — Subsystem readiness checks;
- `continuity.json` — Aggregate continuity and uptime counters;
- `outbound-map.json` — Enabled outbound categories and destination hostnames (no URLs with credentials or secrets);
- `safe-config.json` — `environment`, CPU/GPU `architecture`, `inference` (`model`, `precision`, `input_size`, `resource_mode`), and `storage.retention_days`;
- `hardware.json` — Host CPU, RAM, and GPU model/VRAM summary.

Support archives **never** include application logs, `sentinel.yaml` raw files, RTSP URLs, webhook secrets, notification tokens, JWTs, `secrets/`, SQLite database rows, frames, clips, face images/embeddings, DPIA PDFs, or ALPR plate reads. Operators should still inspect the ZIP prior to external transmission.

---

## 5. Owner-Only Privacy Export

`GET /api/privacy/export` (`sentinel-privacy-export-v2`) streams a tenant-scoped JSON inventory with bounded server memory (`yield_per=100`) to support data-access and portability workflows:
- **Strict owner gate:** Restricted exclusively to active tenant users with `role == "owner"` (`403 Forbidden` for admins, viewers, and platform admins).
- **Credential & ciphertext redaction:** Replaces `password_hash`, `refresh_token_hash`, `secret`, and `s3_config_encrypted` with `"[redacted]"`, summarizes `notification_prefs` as `"[configured]"`, and replaces raw `bytes` columns (including `encrypted_embedding`) with `"[binary:<N> bytes]"` markers so neither reusable credentials nor biometric templates/ciphertexts are exported. Media files remain on-device and are referenced by metadata path only.
