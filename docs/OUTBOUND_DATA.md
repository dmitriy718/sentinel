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
| **Webhooks** (`/api/webhooks`, max 10/tenant) | HTTPS public IP only in production (`SENTINEL_ENV=production` rejects plaintext `http://`; non-production dev/test permits `http://` for local integration tests) via `PinnedPublicAsyncTransport` (single-lookup pinned-IP connect preserving `Host` & TLS SNI, blocking IPv4-mapped/6to4/Teredo/NAT64 IPv6, ULA, CGNAT `100.64.0.0/10`, link-local, loopback, and RFC1918), `follow_redirects=False` and `reject_redirects=True` (3xx redirects explicitly rejected as `UnsafeURL` / `destination_rejected`), `trust_env=False`, 3 s connect / 10 s total timeout, `X-Sentinel-Signature` HMAC-SHA256, auto-disabled after 10 failures. | `event` (`alert.created`, `alert.updated`, `incident.created`, `incident.closed`), `delivery_id`, `timestamp`, alert/camera/zone IDs, `alert_type`, `severity`, `confidence` / uncalibrated score. Pattern alerts always carry `bbox: null`. | Raw video or JPEG bytes, 128-d face embeddings, encrypted face crops, pose keypoints, ByteTrack `track_id`s, face gallery names (by default). |
| **Email / Slack / Telegram / SMS / WhatsApp** | Per-user encrypted `notification_prefs`, hourly per-channel notification budgets (critical & welfare bypass capped at 10/camera-hour). Slack uses `PinnedPublicAsyncTransport` locked to `https://hooks.slack.com` with `follow_redirects=False` and `reject_redirects=True`; SMTP resolves & validates public IPs once, dials the pinned IP with original-host TLS SNI/cert verification, and re-verifies `sock.getpeername()[0]` before AUTH/DATA. Attachments (`sentinel/notifications/media.py`) must resolve inside `storage.clips_dir` with extension & byte-size caps. | Formatted alert summary: event display label, stage/severity, camera name, UTC timestamp, and mandatory SOP verification note. Optional alert clip/thumbnail from `clips_dir` when channel supports attachments. | Routine `face_recognized` sightings (log-only, never notified), face crops/names from `faces_dir`, DPIA PDFs from `pattern-dpia`, raw biometric vectors, keypoints, `track_id`s, or percentages on uncalibrated scores. |
| **S3 Archive Live Probe** (`/api/s3-archive/test-connection?probe=true`, optional) | Public destination validated via `validate_public_webhook_destination` and probed over `PinnedPublicAsyncTransport` with `follow_redirects=False`, `reject_redirects=True`, `trust_env=False`, and 5 s timeout. | SigV4-signed HTTP `HEAD` probe against configured bucket endpoint (`test-ping.txt`). | Footage, thumbnails, biometrics, identities, database rows, or credentials beyond SigV4 auth headers. |
| **RFC 3161 TSA Anchoring** (`TSABackgroundAnchor`, optional) | HTTPS public destination only via `resolve_and_validate_public_ips_sync` + `PinnedPublicSyncTransport` (`follow_redirects=False`, `reject_redirects=True`, `trust_env=False`, 2.5 s timeout; unsafe destinations return `destination_rejected`). | ASN.1 DER `TimeStampReq` containing only the 32-byte SHA-256 manifest digest and nonce. | Footage, frames, thumbnails, biometrics, camera names, tenant metadata, or credentials. |
| **Remote Heartbeat** (`remote.admin_url`, optional) | HTTPS public destination via `create_safe_public_async_client` (pinned-IP connect, no redirects, no ambient proxy, tight timeout, sanitized errors). | Device ID, Sentinel version, license validity/expiry summary, and allowlisted appliance health counters. | Footage, thumbnails, biometrics, identities, database rows, logs, or credentials. |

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

---

## 6. Host & Container Outbound Egress Policy (Defense-in-Depth)

Application-layer IP pinning (`PinnedPublicAsyncTransport` and pinned SMTP sockets in `sentinel/utils/network.py` and `sentinel/notifications/email.py`) stops DNS rebinding, IPv4-mapped/6to4/Teredo/NAT64 IPv6 bypasses, CGNAT (`100.64.0.0/10`), and redirect-based SSRF in Python. For production appliances with external network access, pair application-layer pinning with host-level firewall egress rules so the `worker` container (which delivers webhooks, Slack, and SMTP) can reach **only**:
1. Internal Docker `backend` peers on the bridge (`redis:6379`, internal Docker DNS `127.0.0.11` / bridge gateway, and local SQLite volume or dedicated DB peer); and
2. Public Internet HTTPS (`443/tcp`) and SMTPS/submission (`465/tcp`, `587/tcp`) endpoints — while **dropping** all forwarded traffic to loopback, RFC1918 private LANs, CGNAT (`100.64.0.0/10`), IPv4/IPv6 link-local, IPv6 ULA (`fc00::/7`), and cloud instance metadata services (`169.254.169.254`, `fd00:ec2::254`).

### 6.1 Concrete `nftables` Policy (Host Forward Hook)

Assign a fixed subnet or static IP to `worker` on the `backend` bridge (for example `WORKER_IP=172.29.0.20`, `BACKEND_BRIDGE=br-sentinel-back`, `REDIS_IP=172.29.0.10`) and load the following table (`/etc/nftables.d/sentinel-worker-egress.nft`):

```nft
#!/usr/sbin/nft -f

table inet sentinel_egress {
    set blocked_ipv4 {
        type ipv4_addr
        flags interval
        elements = {
            0.0.0.0/8,          # Unspecified / "this network"
            10.0.0.0/8,         # RFC1918
            100.64.0.0/10,      # CGNAT / Shared Address Space (RFC 6598)
            127.0.0.0/8,        # Loopback
            169.254.0.0/16,     # Link-local & AWS/GCP/Azure IMDS (169.254.169.254)
            172.16.0.0/12,      # RFC1918 (other LANs / host bridges)
            192.168.0.0/16,     # RFC1918
            224.0.0.0/4,        # Multicast
            240.0.0.0/4         # Reserved
        }
    }

    set blocked_ipv6 {
        type ipv6_addr
        flags interval
        elements = {
            ::/128,             # Unspecified
            ::1/128,            # Loopback
            ::ffff:0:0/96,      # IPv4-mapped IPv6
            64:ff9b::/96,       # NAT64 well-known prefix
            2001::/32,          # Teredo tunneling
            2002::/16,          # 6to4 tunneling
            fc00::/7,           # ULA (includes AWS IPv6 IMDS fd00:ec2::254)
            fe80::/10,          # Link-local
            ff00::/8            # Multicast
        }
    }

    chain forward {
        # Priority -10 evaluates before Docker's default FORWARD accept rules.
        type filter hook forward priority -10; policy accept;

        # Scope strictly to traffic originating from the Sentinel worker container.
        ip saddr 172.29.0.20 jump worker_egress
    }

    chain worker_egress {
        ct state established,related accept

        # 1. Permit only internal Docker backend dependencies (Redis, DNS, optional DB).
        ip daddr 172.29.0.10 tcp dport 6379 accept
        # Permit internal DNS resolver if forwarding outside embedded 127.0.0.11:
        # ip daddr <INTERNAL_DNS_IP> meta l4proto { udp, tcp } th dport 53 accept

        # 2. Explicitly drop cloud metadata, RFC1918, CGNAT, loopback, link-local, ULA.
        ip daddr @blocked_ipv4 log prefix "sentinel-worker-egress-drop-v4: " drop
        ip6 daddr @blocked_ipv6 log prefix "sentinel-worker-egress-drop-v6: " drop

        # 3. Allowlist only HTTPS webhooks and TLS SMTP submission to public IPs.
        tcp dport { 443, 465, 587 } accept

        # 4. Default-deny all other worker egress.
        log prefix "sentinel-worker-egress-deny: " drop
    }
}
```

Validate syntax without modifying live rules via `sudo nft -c -f /etc/nftables.d/sentinel-worker-egress.nft`, then apply with `sudo nft -f /etc/nftables.d/sentinel-worker-egress.nft`.

### 6.2 Equivalent `iptables` / `ip6tables` (`DOCKER-USER` Chain)

On hosts running Docker with `iptables` (`DOCKER-USER` is evaluated before Docker's own `DOCKER` forwarding rules and survives container restarts):

```bash
WORKER_IP="172.29.0.20"
REDIS_IP="172.29.0.10"

# Create dedicated worker egress chain
iptables -N SENTINEL-WORKER-EGRESS 2>/dev/null || iptables -F SENTINEL-WORKER-EGRESS
iptables -I DOCKER-USER 1 -s "$WORKER_IP" -j SENTINEL-WORKER-EGRESS

# 1. Allow established replies and internal backend Redis
iptables -A SENTINEL-WORKER-EGRESS -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
iptables -A SENTINEL-WORKER-EGRESS -d "$REDIS_IP" -p tcp --dport 6379 -j RETURN

# 2. Drop loopback, RFC1918, CGNAT, link-local/IMDS, multicast, reserved
for cidr in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 172.16.0.0/12 192.168.0.0/16 224.0.0.0/4 240.0.0.0/4; do
  iptables -A SENTINEL-WORKER-EGRESS -d "$cidr" -j DROP
done

# 3. Allow only public HTTPS (443) and SMTP TLS (465, 587); drop everything else
iptables -A SENTINEL-WORKER-EGRESS -p tcp -m multiport --dports 443,465,587 -j RETURN
iptables -A SENTINEL-WORKER-EGRESS -j DROP

# IPv6 equivalent (blocks AWS IPv6 IMDS fd00:ec2::254, ULA, link-local, 6to4, Teredo, v4-mapped)
ip6tables -N SENTINEL-WORKER-EGRESS6 2>/dev/null || ip6tables -F SENTINEL-WORKER-EGRESS6
for cidr6 in ::/128 ::1/128 ::ffff:0:0/96 64:ff9b::/96 2001::/32 2002::/16 fc00::/7 fe80::/10 ff00::/8; do
  ip6tables -A SENTINEL-WORKER-EGRESS6 -d "$cidr6" -j DROP
done
ip6tables -A SENTINEL-WORKER-EGRESS6 -p tcp -m multiport --dports 443,465,587 -j RETURN
ip6tables -A SENTINEL-WORKER-EGRESS6 -j DROP
```

> **Air-gapped deployments:** When no webhooks, Slack, SMTP, or remote heartbeats are enabled, mark the `backend` network `internal: true` in an override Compose file (`docker-compose.airgap.yml`) or drop all non-LAN egress for `worker` entirely.

