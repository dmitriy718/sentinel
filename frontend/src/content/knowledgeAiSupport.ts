import type { KnowledgeArticle } from './knowledgeBase';

export const aiSupportKnowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'models-and-sizes',
    category: 'ai',
    title: 'AI Models & GPU-Only Runtime',
    description:
      'Understand Sentinel 3.0’s strict NVIDIA CUDA GPU-only policy across YOLO11, ByteTrack, YuNet/SFace, and RTMPose-t.',
    readTime: 12,
    keywords: [
      'model', 'YOLO11', 'nano', 'small', 'medium', 'large', 'extra large', 'gpu only', 'cuda',
      'bytetrack', 'yunet', 'sface', 'rtmpose', 'accuracy',
    ],
    sections: [
      {
        id: 'gpu-only',
        title: 'Strict GPU-only vision stack',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Sentinel 3.0 executes all computer-vision inference exclusively on an NVIDIA CUDA GPU (CUDA 13.0 / driver 580+ on amd64 workstations and servers, or JetPack 6.1 on NVIDIA Jetson Orin appliances). Silent CPU inference fallback is disabled by design: if CUDA is absent, Readiness Center reports gpu_unavailable and Live View continues streaming raw video labeled AI PAUSED – video only.',
          },
          {
            type: 'table',
            columns: ['Pipeline Stage', 'Pinned Model / Algorithm', 'Accelerator Contract'],
            rows: [
              ['General Object Detection', 'YOLO11 (Nano through Extra Large)', 'PyTorch CUDA (FP16 recommended; calibrated TensorRT INT8 or CUDA FP32)'],
              ['Multi-Object Tracking', 'ByteTrack (two-stage Kalman + Hungarian IoU)', 'Preserves track IDs across brief 0.10–0.49 partial occlusions (instant config rollback to centroid available)'],
              ['Front-Line Face Recognition', 'YuNet (160×160) + SFace (112×112, 128-d)', 'ONNX Runtime CUDAExecutionProvider inside dedicated faces service (open-gate cameras only)'],
              ['Early Warning Kinematics', 'RTMPose-t (192×256 SimCC 17-keypoint)', 'ONNX Runtime CUDAExecutionProvider in bounded 512 MiB pose worker when InteractionGate opens'],
            ],
          },
        ],
      },
      {
        id: 'family',
        title: 'The pinned YOLO11 detector family',
        blocks: [
          {
            type: 'table',
            columns: ['Model', 'Parameters', 'Artifact', 'Sentinel 3.0 GPU posture'],
            rows: [
              ['YOLO11 Nano (n)', '2.6 million', 'about 5.4 MiB', 'Jetson Orin Nano with multiple cameras or tight shared-memory/thermal budget'],
              ['YOLO11 Small (s)', '9.4 million', 'about 18.4 MiB', 'Entry NVIDIA GPU or Jetson Orin starting point'],
              ['YOLO11 Medium (m)', '20.1 million', 'about 38.8 MiB', 'Balanced multi-camera discrete GPU tier'],
              ['YOLO11 Large (l)', '25.3 million', 'about 49.0 MiB', 'High-VRAM GPU when camera density and specialist stages leave headroom'],
              ['YOLO11 Extra Large (x)', '56.9 million', 'about 109.3 MiB', 'Maximum catalog detector capacity on a high-end GPU with a small camera count'],
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'General detector size never unlocks specialist modules',
            text:
              'Moving from Nano to Extra Large can improve small or partially occluded general-object detection, but it never supplies license-plate OCR, YuNet/SFace biometrics, RTMPose-t physical-event scoring, smoke/fire validation, or parking logic.',
          },
        ],
      },
      {
        id: 'supply-chain',
        title: 'Verified model supply chain',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Allow list', description: 'Sentinel selects an exact pinned catalog entry and HTTPS release origin.' },
              { title: 'Bounded download', description: 'Streams into a temporary file with strict byte-size and timeout limits.' },
              { title: 'SHA-256 check', description: 'Both expected byte length and pinned SHA-256 digest must match.' },
              { title: 'Provenance', description: 'Writes .sha256 and .provenance.json sidecars verified on every startup.' },
            ],
          },
        ],
      },
    ],
    related: ['precision', 'hardware-recommendation', 'early-warning'],
  },
  {
    id: 'precision',
    category: 'ai',
    title: 'Precision Explained: FP32, FP16, FP8 & INT8',
    description:
      'Understand numeric precision on NVIDIA CUDA GPUs as a throughput, VRAM, compatibility, and calibration choice—not a quality slider.',
    readTime: 14,
    keywords: ['FP32', 'FP16', 'FP8', 'INT8', 'precision', 'quantization', 'TensorRT', 'calibration', 'CUDA'],
    sections: [
      {
        id: 'meaning',
        title: 'What precision changes',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Numeric precision defines how neural-network weights and activations are represented on the GPU. Using fewer bits reduces memory bandwidth and activates faster Tensor Core paths on NVIDIA accelerators, provided the export graph, runtime operators, and calibration contract are validated.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Precision is not camera resolution',
            text:
              'FP16 and INT8 describe arithmetic inside GPU inference. Input Resolution (320, 480, 640) controls resized detector pixels, while camera settings control recorded clip pixels.',
          },
        ],
      },
      {
        id: 'formats',
        title: 'Compare the formats in Sentinel 3.0',
        blocks: [
          {
            type: 'table',
            columns: ['Format', 'Representation', 'Operational character', 'Sentinel 3.0 support'],
            rows: [
              ['FP16', '16-bit floating point with sign, exponent, and fraction', 'Half the memory footprint of FP32 with mature NVIDIA Tensor Core acceleration', 'Supported; recommended default for NVIDIA CUDA GPUs'],
              ['FP32', '32-bit floating point', 'Maximum numeric headroom and highest VRAM/bandwidth cost on GPU (no CPU inference fallback in 3.0)', 'Supported on NVIDIA CUDA GPUs'],
              ['FP8', '8-bit floating point, commonly E4M3 on newer Tensor Cores', 'Smaller dynamic range and mantissa; requires dedicated export, quantization, and accuracy validation', 'Not selectable or runtime-validated in Sentinel 3.0'],
              ['INT8', '8-bit signed integer plus calibrated quantization scales', 'High-throughput low-bit inference when calibrated for the exact target GPU and TensorRT version', 'Supported only through a compatible calibrated TensorRT engine'],
            ],
          },
        ],
      },
      {
        id: 'fp16-fp8',
        title: 'FP16 versus FP8—and why INT8 is different',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'FP16',
                kicker: 'Validated CUDA default',
                description: 'Preserves numeric detail and runs reliably across supported discrete NVIDIA GPUs and Jetson Orin.',
                points: ['Two bytes per value', 'Strong speed and VRAM balance', 'Recommended Sentinel 3.0 production posture'],
              },
              {
                title: 'FP8',
                kicker: 'Hardware capability != app feature',
                description: 'Supported in silicon on Ada and Blackwell GPUs, but deliberately unexposed until full graph quantization and multi-arch parity are certified.',
                points: ['One byte floating point', 'Not active in PyTorch FP16 paths', 'Remains disabled rather than mislabeled'],
              },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Do not relabel INT8 as FP8',
            text:
              'Both use eight bits, but INT8 is scale-calibrated integer quantization while FP8 is floating point. Their operator coverage, calibration artifacts, and accuracy behavior differ; never rename an INT8 TensorRT engine or .pt file to imply FP8.',
          },
        ],
      },
    ],
    related: ['models-and-sizes', 'input-and-resource-mode', 'hardware-recommendation'],
  },
  {
    id: 'input-and-resource-mode',
    category: 'ai',
    title: 'Input Resolution, Confidence & Resource Mode',
    description:
      'Tune resized detector pixels, confidence thresholds, and GPU thermal resource modes while keeping specialist stages healthy.',
    readTime: 11,
    keywords: ['input resolution', '320', '480', '640', 'confidence', 'efficiency', 'balanced', 'detail', 'thermal'],
    sections: [
      {
        id: 'controls',
        title: 'Three distinct controls',
        blocks: [
          {
            type: 'table',
            columns: ['Control', 'Question it answers', 'Primary tradeoff'],
            rows: [
              ['Confidence Threshold', 'How strong must a YOLO11 detection be (default 0.50) before rules, counts, live boxes, and face crops use it?', 'Lower catches fainter objects and more false positives; ByteTrack still uses 0.10–0.49 internally only to hold existing tracks across brief occlusions.'],
              ['Input Resolution', 'How many resized pixels (320, 480, or 640) enter YOLO11?', '640 preserves small/distant detail; 320 lowers GPU latency at the cost of fine detail.'],
              ['Resource Mode', 'How aggressively should Sentinel sample frames under normal GPU temperature?', 'Detail maximizes sampling; Efficiency lowers heat and power draw.'],
            ],
          },
        ],
      },
      {
        id: 'modes',
        title: 'Efficiency, Balanced, Detail, and graceful pose-burst shedding',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Efficiency',
                kicker: 'Lowest heat & power',
                description: 'Conserves shared memory and thermal headroom on compact Jetson enclosures.',
                points: ['Coolest steady-state operation', 'Best under high ambient heat', 'Check Early Warning min_fps requirements'],
              },
              {
                title: 'Balanced',
                kicker: 'Recommended baseline',
                description: 'Delivers responsive multi-camera detection with reserved GPU headroom for face and pose bursts.',
                points: ['Standard commissioning posture', 'Leaves burst room for RTMPose-t and SFace', 'Subject to automatic thermal protection'],
              },
              {
                title: 'Detail',
                kicker: 'High-headroom GPU sampling',
                description: 'Uses available discrete GPU capacity when camera count is modest.',
                points: ['Ideal on well-cooled RTX GPUs with few streams', 'Higher sustained wattage', 'Automatically yields if thermal throttle triggers'],
              },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Thermal protection sheds pose bursts first',
            text:
              'When GPU temperature enters throttle/pause or main-loop p95 latency exceeds 120 ms for 10 seconds, Sentinel sheds Early Warning RTMPose-t bursts first (marking affected patterns inactive_low_fps) so core YOLO11 detection, recording, and live video stay stable.',
          },
        ],
      },
    ],
    related: ['precision', 'early-warning', 'performance-storage-troubleshooting'],
  },
  {
    id: 'hardware-recommendation',
    category: 'ai',
    title: 'Hardware-Aware AI Recommendation',
    description:
      'Understand how Sentinel sizes YOLO11 tiers across CUDA 13 workstations and JetPack 6.1 Jetson Orin appliances as camera count changes.',
    readTime: 11,
    keywords: ['hardware recommendation', 'GPU', 'VRAM', 'Jetson', 'CUDA 13', 'JetPack 6.1', 'camera count', 'install apply'],
    sections: [
      {
        id: 'inputs',
        title: 'What the GPU sizing policy evaluates',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'CUDA GPU & VRAM', description: 'Identifies discrete NVIDIA VRAM or Jetson Orin shared memory.' },
              { title: 'Host RAM & Arch', description: 'Accounts for amd64 CUDA 13 versus ARM64 JetPack 6.1 shared memory.' },
              { title: 'Camera Density', description: 'Reserves decode, ByteTrack, faces (1 GB), and RTMPose (512 MiB) headroom.' },
              { title: 'Pinned Tier', description: 'Recommends a verified YOLO11 model, FP16 precision, 640 input, and resource mode.' },
            ],
          },
        ],
      },
      {
        id: 'examples',
        title: 'Typical NVIDIA GPU baselines',
        blocks: [
          {
            type: 'table',
            columns: ['Host profile', 'Typical starting posture', 'Why'],
            rows: [
              ['High-VRAM RTX GPU, 1–2 cameras', 'YOLO11x or YOLO11l, FP16, Detail/Balanced', 'Discrete VRAM comfortably fits YOLO11 plus SFace and RTMPose-t bursts.'],
              ['Mid-range RTX GPU (e.g. 8 GB), multiple cameras', 'YOLO11m or YOLO11s, FP16, Balanced', 'Leaves deterministic VRAM for ONNX Runtime CUDA face and pose sessions.'],
              ['Jetson Orin Nano 8 GB (JetPack 6.1)', 'YOLO11s (1–2 cams) or YOLO11n as density rises, FP16', 'CPU, video decode, and CUDA share unified memory inside a compact thermal envelope.'],
              ['Host without NVIDIA CUDA GPU', 'gpu_unavailable in Readiness Center', 'Sentinel 3.0 requires an NVIDIA GPU and never falls back to CPU inference.'],
            ],
          },
        ],
      },
      {
        id: 'apply',
        title: 'Install and apply safely',
        blocks: [
          {
            type: 'steps',
            items: [
              'Sign in as a Platform Administrator and open Settings > System.',
              'Review detected NVIDIA GPU, VRAM, enabled camera count, and recommended YOLO11 tier.',
              'Click Install & Apply to download the pinned artifact, verify exact byte count and SHA-256, record provenance, and trigger a clean inference restart.',
              'Re-check Readiness Center and Live View to confirm all cameras, face gates, and Early Warning stages return to running.',
            ],
          },
        ],
      },
    ],
    related: ['models-and-sizes', 'readiness-center', 'model-troubleshooting'],
  },
  {
    id: 'camera-troubleshooting',
    category: 'support',
    title: 'Camera & USB Bridge Troubleshooting',
    description:
      'Diagnose First-Run Wizard, camera_bridge.py, V4L2 Docker device mapping, Windows webcam handoff, and RTSP connectivity issues.',
    readTime: 12,
    keywords: ['camera undetected', 'camera_bridge.py', 'mediamtx', 'tailscale', 'phone camera', 'Windows Hello', 'stream unavailable', 'USB', 'RTSP'],
    sections: [
      {
        id: 'bridge',
        title: 'Sentinel Camera Bridge (camera_bridge.py) cannot be reached',
        blocks: [
          {
            type: 'steps',
            items: [
              'On the Linux machine holding the USB cameras, run python3 camera_bridge.py list to confirm V4L2 capture nodes exist and your user has /dev/video* read/write access (video group).',
              'Confirm ffmpeg is installed (which ffmpeg) and python3 camera_bridge.py run (or systemctl --user status sentinel-camera-bridge) is active.',
              'Run python3 camera_bridge.py show and verify the IP address (LAN or Tailscale 100.64.0.0/10), username (sentinel), and password match what you entered in /setup.',
              'Verify firewall rules allow TCP port 9997 (MediaMTX discovery API) and TCP port 8554 (RTSP stream transport) from the Sentinel host.',
            ],
          },
        ],
      },
      {
        id: 'not-detected',
        title: 'Direct local camera does not appear in Scan',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Expose /dev/video*', description: 'On Docker deployments, include docker-compose.camera.yml for local USB nodes.' },
              { title: 'Release', description: 'Close Teams, Zoom, OBS, Camera, and browser tabs holding the device.' },
              { title: 'Unlink phone/IR', description: 'On Windows, disable linked-phone camera handoff and ignore Windows Hello IR nodes.' },
              { title: 'Rescan', description: 'Use a powered USB port/hub and click Scan again.' },
            ],
          },
        ],
      },
      {
        id: 'stream',
        title: 'Camera is configured but video is unavailable',
        blocks: [
          {
            type: 'table',
            columns: ['Commissioning check', 'Likely boundary', 'Next action'],
            rows: [
              ['Broker not ready', 'Main Redis connectivity', 'Check redis container and /mnt/sentinel-data/redis-secrets/.'],
              ['No capture heartbeat', 'Inference reader thread, RTSP credentials, VLAN, or unplugged USB cable', 'Verify RTSP URL/bridge status and inspect inference logs.'],
              ['Capture ready, Live View unavailable', 'redis-transient or WebSocket /ws/ proxy headers', 'Verify redis-transient is up and reverse proxy forwards Upgrade, Connection, and Host on /ws/.'],
            ],
          },
        ],
      },
    ],
    related: ['camera-wizard-and-bridge', 'camera-commissioning', 'live-view'],
  },
  {
    id: 'model-troubleshooting',
    category: 'support',
    title: 'GPU, Model & Capability Troubleshooting',
    description:
      'Resolve gpu_unavailable, ONNX Runtime CUDA provider errors, checksum mismatches, and compliance-gated modules safely.',
    readTime: 10,
    keywords: ['gpu_unavailable', 'CUDAExecutionProvider', 'model missing', 'checksum', 'provenance', 'module required', 'dpia'],
    sections: [
      {
        id: 'gpu',
        title: 'Readiness reports gpu_unavailable or AI PAUSED – video only',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Sentinel 3.0 is strictly GPU-only; YOLO11, YuNet, SFace, and RTMPose-t refuse to fall back to CPU.',
              'On amd64 Linux, verify nvidia-smi works on the host with driver 580+ (CUDA 13.0) and nvidia-container-toolkit passes GPUs into both inference and faces containers.',
              'On NVIDIA Jetson Orin, confirm JetPack 6.1 and deploy using Dockerfile.jetson + docker-compose.jetson.yml.',
              'During an Install & Apply detector switch, AI PAUSED – video only appears briefly for 15–30 seconds while inference restarts cleanly.',
            ],
          },
        ],
      },
      {
        id: 'not-ready',
        title: 'Model checksum, provenance, or specialist gate blocks activation',
        blocks: [
          {
            type: 'table',
            columns: ['Condition', 'Meaning', 'Correct fix'],
            rows: [
              ['Checksum or provenance mismatch', '.sha256 or .provenance.json does not match model bytes.', 'Re-download via Install & Apply or scripts/download_models.py; never hand-edit a .sha256 file.'],
              ['People camera gate Blocked', 'Site location, policy acknowledgement, audience, or dual-control approval incomplete.', 'Open People (/faces) as an Owner and complete the Next step shown on that camera row.'],
              ['Early Warning disabled by policy', 'Missing site state/country, unacknowledged US employee notice, EU workplace/school restriction, or missing EU PDF DPIA.', 'Check camera Early Warning policy reason; upload PDF DPIA or acknowledge notice as a tenant Owner.'],
              ['Calibration marked stale', 'Pose MODEL_ID or SCORER_VERSION updated since calibration.', 'Normal operation falls back to priors automatically; propose and Owner-approve a fresh calibration when ready.'],
            ],
          },
        ],
      },
    ],
    related: ['models-and-sizes', 'face-recognition', 'early-warning'],
  },
  {
    id: 'performance-storage-troubleshooting',
    category: 'support',
    title: 'Performance, Heat & Storage Troubleshooting',
    description:
      'Diagnose GPU thermal throttling, inactive_low_fps pose shedding, growing queues, and disk pressure without breaking evidence locks.',
    readTime: 11,
    keywords: ['slow', 'GPU', 'memory', 'temperature', 'inactive_low_fps', 'disk full', 'backlog', '0440', 'retention'],
    sections: [
      {
        id: 'resources',
        title: 'Common GPU and host resource patterns',
        blocks: [
          {
            type: 'table',
            columns: ['Symptom', 'Likely cause', 'Safe response'],
            rows: [
              ['Early Warning shows inactive_low_fps', 'GPU thermal throttle/pause, main-loop p95 > 120 ms, or multi-camera burst contention exceeding pose_budget_per_s.', 'Improve GPU cooling, switch Resource Mode to Balanced, or step down one YOLO11 size tier.'],
              ['High CPU with normal GPU', 'Many high-bitrate RTSP decodes or maximum concurrent Live View sockets.', 'Use camera substreams/1280×720 15 fps on Camera Bridge and close idle Live View tabs.'],
              ['High VRAM / unified memory', 'YOLO11x/l paired with many cameras plus optional NL-search module on an 8 GB device.', 'Apply Hardware-Aware AI recommendation and disable unused optional modules.'],
              ['Growing Redis stream or pattern spool', 'alert_worker paused or disk nearing full.', 'Check alert_worker health and free storage headroom; spooled events (< 15 min) drain automatically.'],
            ],
          },
        ],
      },
      {
        id: 'storage',
        title: 'Relieving disk pressure under immutable footage rules',
        blocks: [
          {
            type: 'steps',
            items: [
              'Open Settings > System and compare measured runway against physical free space and tenant quota.',
              'Review noisy zones or overly low detector confidence thresholds that inflate daily clip creation.',
              'If S3 archival is enabled, request Reclaim archived clip storage (>= 7 days old) under Footage Changes.',
              'If shorter local retention is permitted by site policy, submit a retention reduction in Settings > System (remember: requires dual-owner approval on multi-owner sites and waits 7 days before taking effect).',
              'Expand physical storage volume rather than deleting mode-0440 files by hand—manual rm commands break database records and Evidence Receipts.',
            ],
          },
        ],
      },
    ],
    related: ['storage-continuity', 'footage-integrity', 'input-and-resource-mode'],
  },
  {
    id: 'notifications-browser-troubleshooting',
    category: 'support',
    title: 'Live WebSocket, Notification & Login Troubleshooting',
    description:
      'Resolve WebSocket viewer limits and reverse-proxy headers, missing notifications, mandatory password activation, and stale browser caches.',
    readTime: 10,
    keywords: ['websocket', 'viewer limit', 'notification failed', 'login', 'blank page', 'browser cache', 'change-password'],
    sections: [
      {
        id: 'websocket',
        title: 'Live View WebSocket disconnects or hits viewer limits',
        blocks: [
          {
            type: 'table',
            columns: ['Live View message', 'Cause', 'Resolution'],
            rows: [
              ['Viewer limit reached for this camera', 'More than 4 viewers on one camera, 6 live tabs for your user, or 12 per API worker.', 'Close unused Live View tabs; the remaining view reconnects automatically.'],
              ['Live view not permitted / immediate close (4403)', 'Reverse proxy stripped Host or Origin header on /ws/live/{id}.', 'Ensure nginx forwards Upgrade, Connection, and Host $http_host on /ws/ (no WebRTC/UDP ports are used in 3.0).'],
              ['Live view unavailable – retrying (4503)', 'redis-transient container restarting or unreachable.', 'Verify redis-transient health; recording and alerts continue unaffected on main Redis.'],
            ],
          },
        ],
      },
      {
        id: 'notifications',
        title: 'A notification did not arrive',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Shadow / Timeline?', description: 'Shadow events and uncalibrated rapid_approach do not send push notifications.' },
              { title: 'Preferences?', description: 'Confirm both the severity in Settings > Alerts and an active channel in Settings > Channels.' },
              { title: 'Budget / Cooldown?', description: 'Check noncritical hourly budget, 30 s medium delay, 30 s pattern cooldown, and 5 min SMS cooldown.' },
              { title: 'Provider?', description: 'Run Send Test and inspect Continuity pending notifications and outbound firewall rules.' },
            ],
          },
        ],
      },
      {
        id: 'login',
        title: 'Sign-in, mandatory activation, and browser refresh',
        blocks: [
          {
            type: 'bullets',
            items: [
              'First-time bootstrap or admin-created accounts redirect to /change-password until the assigned credential is replaced with a compliant 12+ character private password.',
              'After repeated failed logins, wait 60 seconds for the rate limiter to clear before retrying.',
              'After upgrading to Sentinel 3.0, perform one hard refresh (Ctrl+Shift+R / Cmd+Shift+R) so the browser loads the new AI Vision canvas bundle.',
            ],
          },
        ],
      },
    ],
    related: ['live-view', 'notification-channels', 'account-and-security'],
  },
];
