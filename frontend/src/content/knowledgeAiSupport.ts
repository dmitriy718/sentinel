import type { KnowledgeArticle } from './knowledgeBase';

export const aiSupportKnowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'models-and-sizes',
    category: 'ai',
    title: 'AI Models: Nano through Extra Large',
    description:
      'Choose a detector by measured site workload and understand what a larger YOLO11 model can—and cannot—improve.',
    readTime: 12,
    keywords: ['model', 'YOLO11', 'nano', 'small', 'medium', 'large', 'extra large', 'accuracy'],
    sections: [
      {
        id: 'family',
        title: 'The pinned YOLO11 detector family',
        blocks: [
          {
            type: 'table',
            columns: ['Model', 'Parameters', 'Artifact', 'Sentinel posture'],
            rows: [
              ['YOLO11 Nano (n)', '2.6 million', 'about 5.4 MiB', 'CPU, constrained ARM, or dense low-power edge starting point'],
              ['YOLO11 Small (s)', '9.4 million', 'about 18.4 MiB', 'Lightweight GPU and Jetson starting point'],
              ['YOLO11 Medium (m)', '20.1 million', 'about 38.8 MiB', 'Performance tier with more compute and memory'],
              ['YOLO11 Large (l)', '25.3 million', 'about 49.0 MiB', 'High-memory GPU when camera density leaves headroom'],
              ['YOLO11 Extra Large (x)', '56.9 million', 'about 109.3 MiB', 'Maximum catalog detector accuracy on a high-end GPU with a small camera count'],
            ],
          },
          {
            type: 'paragraph',
            text:
              'Model size influences capacity, latency, memory, and often general detector accuracy, but it is only one dimension. Camera codecs, resolution, scene density, frame sampling, tracking, clip creation, optional modules, system memory, cooling, and storage all share the appliance.',
          },
        ],
      },
      {
        id: 'bigger',
        title: 'Why bigger is not automatically better',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Larger detector',
                kicker: 'More representational capacity',
                description: 'Can improve supported-class detection on capable hardware.',
                points: ['Higher compute', 'More memory', 'Potentially fewer inferences per second'],
              },
              {
                title: 'Smaller detector',
                kicker: 'More operating headroom',
                description: 'Can preserve camera density, thermals, responsiveness, and power efficiency.',
                points: ['Lower latency', 'Lower memory', 'May miss difficult or small supported objects more often'],
              },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'General model, general classes',
            text:
              'The pinned detector is trained for general object detection. Moving from Nano to Extra Large does not install license-plate OCR, face embeddings, weapon validation, fire/smoke validation, queue timing, checkout-loss reasoning, or parking-state logic.',
          },
        ],
      },
      {
        id: 'evaluation',
        title: 'Evaluate on the actual site',
        blocks: [
          {
            type: 'steps',
            items: [
              'Start with Sentinel’s hardware- and camera-aware recommendation.',
              'Build a representative test set including easy, difficult, day, night, crowded, partial, and negative scenes.',
              'Measure missed events, false positives, median and tail latency, memory, temperatures, and clip backlog.',
              'Run all intended cameras and optional modules together for a sustained period.',
              'Choose the smallest configuration that meets the documented operating requirement with headroom.',
            ],
          },
          {
            type: 'paragraph',
            text:
              'The validated RTX 5090 laptop with one camera recommends YOLO11 Extra Large in FP16 Detail mode and measured a median 12.88 ms detector call on one current frame. That isolated measurement is not a guaranteed end-to-end rate or an eight-camera capacity claim.',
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
              { title: 'Allow list', description: 'Sentinel chooses an exact catalog entry and HTTPS release host.' },
              { title: 'Bounded download', description: 'Bytes stream into a temporary file with timeout and maximum size.' },
              { title: 'Exact verification', description: 'Expected byte count and pinned SHA-256 must both match.' },
              { title: 'Provenance', description: 'Artifact, checksum, and origin record remain together for runtime verification.' },
            ],
          },
        ],
      },
    ],
    related: ['precision', 'hardware-recommendation', 'status-language'],
  },
  {
    id: 'precision',
    category: 'ai',
    title: 'Precision Explained: FP32, FP16, FP8 & INT8',
    description:
      'Understand numeric precision as a speed, memory, compatibility, and validation choice—not a quality slider.',
    readTime: 14,
    keywords: ['FP32', 'FP16', 'FP8', 'INT8', 'precision', 'quantization', 'TensorRT', 'calibration'],
    sections: [
      {
        id: 'meaning',
        title: 'What precision changes',
        blocks: [
          {
            type: 'paragraph',
            text:
              'A neural network performs many arithmetic operations on weights and intermediate activations. Precision describes how those values are represented. Fewer bits can reduce memory traffic and unlock faster hardware units, but they also reduce numeric detail or range and require the model, runtime, operators, and target accelerator to support the chosen format.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Precision is not camera resolution',
            text:
              'FP16 and FP8 describe numeric values inside inference. Input Resolution controls the pixel dimensions presented to the model. They affect different parts of the workload and should be evaluated separately.',
          },
        ],
      },
      {
        id: 'formats',
        title: 'Compare the formats',
        blocks: [
          {
            type: 'table',
            columns: ['Format', 'Representation', 'Operational character', 'Sentinel 2.2 support'],
            rows: [
              ['FP32', '32-bit floating point', 'Broad compatibility and numeric headroom; highest memory traffic of these choices', 'Supported; CPU recommendation and fallback posture'],
              ['FP16', '16-bit floating point with sign, exponent, and fraction', 'Roughly half FP32 storage for represented values; strong NVIDIA GPU default when supported', 'Supported; recommended for compatible NVIDIA GPUs'],
              ['FP8', '8-bit floating point, commonly E4M3 for TensorRT data paths', 'Half FP16 storage for represented values, less fraction/range, hardware- and graph-dependent gains', 'Not selectable or runtime-validated in Sentinel 2.2'],
              ['INT8', '8-bit signed integer plus quantization scales', 'Efficient low-precision inference when calibrated and supported; different numeric behavior from FP8', 'Supported only through a compatible calibrated TensorRT engine'],
            ],
          },
        ],
      },
      {
        id: 'fp16-fp8',
        title: 'FP16 versus FP8 in plain language',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'FP16',
                kicker: 'Mature default',
                description: 'Keeps more numeric detail and is widely supported across NVIDIA inference paths.',
                points: ['Two bytes per represented value', 'Good speed/memory balance', 'Current Sentinel GPU recommendation'],
              },
              {
                title: 'FP8',
                kicker: 'Newer low-precision float',
                description: 'Uses one byte and can accelerate suitable graphs on newer NVIDIA architectures.',
                points: ['Less mantissa and range', 'Requires compatible hardware/runtime/graph', 'Must be validated for accuracy and real throughput'],
              },
            ],
          },
          {
            type: 'paragraph',
            text:
              'An RTX 5090 has hardware support for FP8 in current NVIDIA TensorRT-RTX support matrices. That fact does not make Sentinel’s present YOLO PyTorch path an FP8 pipeline. Sentinel 2.2 deliberately offers FP32, FP16, and calibrated INT8 only. FP8 should be added only after an export path, operator coverage, artifact naming/provenance, representative accuracy tests, and AMD64/ARM64/Jetson compatibility rules are implemented.',
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Do not relabel INT8 as FP8',
            text:
              'Both use eight bits, but one is integer quantization and the other is floating point. Their range, scaling, operator support, engine requirements, and accuracy behavior differ. A UI or sales claim must preserve that distinction.',
          },
        ],
      },
      {
        id: 'decision',
        title: 'How Sentinel makes the choice',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'CPU only', description: 'Use FP32 with a compact portable model.' },
              { title: 'Compatible NVIDIA GPU', description: 'Use FP16 as the safe high-performance default.' },
              { title: 'Calibrated target engine', description: 'Consider INT8 only after accuracy and target compatibility validation.' },
              { title: 'FP8 request', description: 'Treat as unsupported in 2.2; do not force a config value or rename an engine.' },
            ],
          },
          {
            type: 'bullets',
            items: [
              'Measure end-to-end performance rather than assuming half the bits means twice the system throughput.',
              'Compare per-class misses and false positives, not just one aggregate score.',
              'Never move a serialized TensorRT engine between unlike GPU/runtime profiles and assume it is valid.',
              'Retain the portable verified model and documented rollback configuration.',
            ],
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
      'Tune the three controls that most directly trade sensitivity, small-object detail, sampling, heat, and alert volume.',
    readTime: 11,
    keywords: ['input resolution', '320', '480', '640', 'confidence', 'efficiency', 'balanced', 'detail'],
    sections: [
      {
        id: 'controls',
        title: 'Three different questions',
        blocks: [
          {
            type: 'table',
            columns: ['Control', 'Question it answers', 'Primary tradeoff'],
            rows: [
              ['Confidence Threshold', 'How strong must a supported-class match be before downstream logic accepts it?', 'Lower finds more candidates and false positives; higher can miss true events.'],
              ['Input Resolution', 'How many resized pixels does the detector analyze?', 'Larger can retain small-object detail but increases compute and memory.'],
              ['Resource Mode', 'How aggressively should Sentinel sample frames under normal conditions?', 'Detail observes more frames; Efficiency protects power and heat.'],
            ],
          },
        ],
      },
      {
        id: 'resolution',
        title: '320, 480, and 640 pixels',
        blocks: [
          {
            type: 'paragraph',
            text:
              'The input value is the model’s inference size, not the camera’s stored resolution. A 4K camera still gets resized for detection. 320 is the fastest option but can erase small distant details. 480 is a middle point. 640 is the standard detail setting for the pinned detector catalog. A larger source still helps framing and evidence, but it also costs decode bandwidth and storage.',
          },
        ],
      },
      {
        id: 'modes',
        title: 'Efficiency, Balanced, and Detail',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Efficiency',
                kicker: 'Coolest / lowest power',
                description: 'Reduces frame sampling for constrained or thermally sensitive edge operation.',
                points: ['Best starting point under pressure', 'May miss brief events between samples', 'Useful for battery/power-conscious sites'],
              },
              {
                title: 'Balanced',
                kicker: 'Recommended baseline',
                description: 'Maintains practical sampling while reserving operating headroom.',
                points: ['Default commissioning posture', 'Suitable for most initial trials', 'Still subject to thermal protection'],
              },
              {
                title: 'Detail',
                kicker: 'Maximum normal sampling',
                description: 'Uses measured headroom to observe more frames.',
                points: ['Best on validated high-end hardware', 'Higher heat and system load', 'Not permission to override safety'],
              },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Thermal protection always wins',
            text:
              'The selected mode is combined with protective throttling. Sentinel can sample less aggressively when the device reports pressure; Detail cannot force an edge computer to ignore thermal safety.',
          },
        ],
      },
      {
        id: 'method',
        title: 'A safe tuning method',
        blocks: [
          {
            type: 'steps',
            items: [
              'Use the recommended model, precision, 640 input, and recommended resource mode as the documented baseline.',
              'Collect controlled true events and challenging negatives across representative conditions.',
              'Adjust confidence one step at a time and record false/missed changes.',
              'Change input size only when object scale or capacity evidence justifies it.',
              'Run a sustained all-camera test after moving to Detail or a larger model.',
              'Keep the prior settings and verified artifact available for rollback.',
            ],
          },
        ],
      },
    ],
    related: ['precision', 'models-and-sizes', 'performance-storage-troubleshooting'],
  },
  {
    id: 'hardware-recommendation',
    category: 'ai',
    title: 'Hardware-Aware AI Recommendation',
    description:
      'Understand how Sentinel chooses a model for a workstation, Jetson, ARM CPU, and changing camera count.',
    readTime: 12,
    keywords: ['hardware recommendation', 'GPU', 'VRAM', 'Jetson', 'ARM', 'camera count', 'install apply'],
    sections: [
      {
        id: 'inputs',
        title: 'What the policy measures',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Architecture', description: 'AMD64 or ARM64 changes portable runtime and edge assumptions.' },
              { title: 'Accelerator', description: 'NVIDIA identity and reported accelerator memory define a capability tier.' },
              { title: 'System memory', description: 'CPU work and shared-memory Jetson operation need host headroom.' },
              { title: 'Camera density', description: 'More enabled streams cause a deliberate model downshift.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'The recommendation is deterministic and inspectable. It does not run an unbounded stress test when the Settings page opens. It chooses a conservative catalog tier, precision, 640-pixel input, and resource mode that should then be commissioned against the exact site.',
          },
        ],
      },
      {
        id: 'examples',
        title: 'How the same product adapts',
        blocks: [
          {
            type: 'table',
            columns: ['Host profile', 'Typical starting posture', 'Why'],
            rows: [
              ['RTX 5090 laptop, one camera', 'YOLO11x, FP16, Detail', 'High discrete VRAM and low camera density leave detector headroom.'],
              ['High-memory GPU, many cameras', 'Large, Medium, or Small depending on count', 'Decode, tracking, recording, and parallel stream scheduling need room.'],
              ['Jetson Orin Nano 8 GB', 'Small for a very small camera count; Nano as density rises', 'CPU and GPU share memory and the thermal/power envelope is compact.'],
              ['Generic ARM CPU', 'Nano, FP32, Efficiency', 'Portable compatibility and responsiveness take priority.'],
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'The recommendation can change',
            text:
              'Adding enabled cameras can legitimately produce a smaller recommendation on the same GPU. That is not Sentinel forgetting the hardware; it is reserving system headroom for the expanded workload.',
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
              'Sign in with platform-administrator authority and open Settings > System.',
              'Review detected GPU, accelerator memory, system memory, current detector, and rationale.',
              'Choose Install & Apply; Sentinel recomputes the recommendation at request time.',
              'Wait while the pinned artifact is downloaded, size/digest verified, and provenance written.',
              'Allow inference to release cameras and restart cleanly.',
              'Refresh readiness and verify every camera heartbeat and live frame.',
              'Run a representative event and sustained workload before declaring the change commissioned.',
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'No silent fallback',
            text:
              'If download, size, digest, provenance, configuration, or model loading fails, Sentinel reports the failure. It does not silently fetch an arbitrary model or claim specialist features became ready.',
          },
        ],
      },
      {
        id: 'edge',
        title: 'Physical Jetson validation still matters',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Portable ARM64 images prove dependency installation and application imports under emulation. They do not prove JetPack CUDA ABI integration, TensorRT, CSI capture, shared-memory pressure, thermal behavior, camera reconnection, or reboot persistence. Complete the on-device 60-minute soak and recovery checklist before certifying a Jetson profile.',
          },
        ],
      },
    ],
    related: ['models-and-sizes', 'precision', 'readiness-center'],
  },
  {
    id: 'camera-troubleshooting',
    category: 'support',
    title: 'Camera Troubleshooting Decision Guide',
    description:
      'Recover an integrated, USB, phone, CSI, or RTSP source without creating camera ownership conflicts.',
    readTime: 12,
    keywords: ['camera undetected', 'phone camera', 'Windows Hello', 'stream unavailable', 'USB', 'RTSP'],
    sections: [
      {
        id: 'not-detected',
        title: 'Local camera does not appear in Scan',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Release', description: 'Close Camera, Teams, Zoom, OBS, calls, and browser tabs using video.' },
              { title: 'Permit', description: 'Enable Windows camera access, app access, and desktop-app access.' },
              { title: 'Correct', description: 'Disable linked-phone camera handoff and select the integrated color camera.' },
              { title: 'Rescan', description: 'Reconnect USB, avoid an unpowered hub, then run one fresh scan.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'Windows Hello often uses a separate infrared sensor that is not exposed as a normal color camera. Hello becoming unavailable and Sentinel not seeing a color webcam can share a driver/privacy cause, but they are not the same device contract. Confirm the camera in Windows Device Manager and the Windows Camera application before diagnosing Sentinel.',
          },
        ],
      },
      {
        id: 'phone',
        title: 'Windows selects a cellphone camera',
        blocks: [
          {
            type: 'steps',
            items: [
              'Open Windows Bluetooth & devices and the mobile-device or camera settings.',
              'Turn off the connected-camera/phone-camera feature for the linked phone.',
              'Close any application that cached the phone device as its default.',
              'Restart the camera-using application or Windows when the device list remains stale.',
              'Run Sentinel Scan again and choose the integrated color camera by its tested resolution/name.',
            ],
          },
        ],
      },
      {
        id: 'stream',
        title: 'Camera is configured but Stream unavailable',
        blocks: [
          {
            type: 'table',
            columns: ['Commissioning result', 'Likely boundary', 'Next action'],
            rows: [
              ['Broker not ready', 'Redis coordination path', 'Start/check Redis and configured connection.'],
              ['No capture heartbeat', 'Inference process, device ownership, driver, or source reachability', 'Close competing consumers; inspect inference and source.'],
              ['Heartbeat ready, no live frame', 'Decode/frame publication/browser stream path', 'Inspect codec, recent inference errors, and stream ticket retry.'],
              ['All ready, browser fails', 'Session/browser/network path', 'Sign in again, hard refresh, test a supported browser, inspect local proxy/TLS.'],
            ],
          },
        ],
      },
      {
        id: 'rtsp',
        title: 'RTSP-specific checks',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Verify the camera stream from the Sentinel host, not only from another workstation.',
              'Confirm the least-privilege streaming account and exact path/profile.',
              'Check site routing, VLAN, VPN, DNS, and the deployment’s private-network source policy.',
              'Prefer a supported H.264 profile when the device offers several streams; test decode cost under the full camera count.',
              'Do not weaken SSRF or private-network policy globally to make one unapproved URL work.',
            ],
          },
        ],
      },
    ],
    related: ['camera-commissioning', 'live-view', 'readiness-center'],
  },
  {
    id: 'model-troubleshooting',
    category: 'support',
    title: 'Model & Capability Troubleshooting',
    description:
      'Resolve provisioning, checksum, provenance, restart, and greyed-template states without bypassing safeguards.',
    readTime: 10,
    keywords: ['model missing', 'checksum', 'provenance', 'module required', 'hardware limited', 'restart'],
    sections: [
      {
        id: 'not-ready',
        title: 'Model readiness fails',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Name', description: 'Confirm the selected detector matches the intended artifact name.' },
              { title: 'Artifact', description: 'Confirm the model file exists in the configured models directory.' },
              { title: 'Sidecars', description: 'Require both matching .sha256 and .provenance.json records.' },
              { title: 'Resolve', description: 'Use the pinned installer or restore the complete approved artifact set.' },
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Do not edit a digest to match unknown bytes',
            text:
              'A checksum mismatch can indicate corruption, incomplete copy, wrong version, or tampering. Re-acquire the approved artifact and verify its source. Changing the sidecar to silence readiness destroys the control.',
          },
        ],
      },
      {
        id: 'template',
        title: 'A camera template is greyed out',
        blocks: [
          {
            type: 'table',
            columns: ['Status', 'Meaning', 'Correct response'],
            rows: [
              ['Upgrade Available', 'A stronger pinned general detector is sufficient for that general workflow.', 'Review and apply the hardware recommendation, then recommission.'],
              ['Hardware Limited', 'Measured accelerator/memory tier is below the workflow requirement.', 'Reduce workload or move to approved stronger hardware; do not force-enable.'],
              ['Module Required', 'Dedicated inference, policy, or license is absent.', 'Install and validate the named specialist capability; a larger YOLO model is not the fix.'],
              ['Ready but setup fails', 'A configuration or authorization validation failed.', 'Read the server message; verify profile geometry, model state, and role.'],
            ],
          },
        ],
      },
      {
        id: 'restart',
        title: 'Recommendation applied but cameras are temporarily offline',
        blocks: [
          {
            type: 'paragraph',
            text:
              'A clean inference restart releases camera handles, loads the verified model once, and re-registers enabled cameras. A short interruption is expected. Refresh readiness after the model loads. If heartbeat and frame do not return, check the inference process, exact model path, CUDA/runtime compatibility, and camera ownership.',
          },
        ],
      },
      {
        id: 'int8',
        title: 'INT8 or FP8 confusion',
        blocks: [
          {
            type: 'bullets',
            items: [
              'INT8 requires a compatible target-specific calibrated TensorRT engine.',
              'FP8 is not a supported Sentinel 2.2 selection even on hardware that advertises FP8.',
              'A portable .pt artifact does not become a calibrated INT8 or FP8 engine by renaming it.',
              'Return to the hardware-recommended FP16 or CPU FP32 path when a low-precision engine is not fully validated.',
            ],
          },
        ],
      },
    ],
    related: ['models-and-sizes', 'precision', 'status-language'],
  },
  {
    id: 'performance-storage-troubleshooting',
    category: 'support',
    title: 'Performance, Heat & Storage Troubleshooting',
    description:
      'Diagnose a slow dashboard, high resource use, thermal protection, growing backlog, or a filling disk in the right order.',
    readTime: 12,
    keywords: ['slow', 'CPU', 'GPU', 'memory', 'temperature', 'disk full', 'backlog', 'safe mode'],
    sections: [
      {
        id: 'method',
        title: 'Separate symptom from bottleneck',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Observe', description: 'Record time, camera count, active model/mode, health gauges, and user-visible symptom.' },
              { title: 'Localize', description: 'Distinguish capture, inference, worker/backlog, storage, API, and browser behavior.' },
              { title: 'Reduce safely', description: 'Return one recent change or move to Balanced/Efficiency without disabling safeguards.' },
              { title: 'Soak', description: 'Run the representative workload long enough to expose heat and backlog behavior.' },
            ],
          },
        ],
      },
      {
        id: 'resources',
        title: 'Common resource patterns',
        blocks: [
          {
            type: 'table',
            columns: ['Pattern', 'Likely contributors', 'Safe response'],
            rows: [
              ['High CPU, modest GPU', 'Video decode, CPU inference, clip conversion, too many high-resolution sources', 'Check codec/resolution, recommendation, and camera count.'],
              ['High GPU memory', 'Large detector, dense batch, optional models, several streams', 'Downshift model/mode or remove unneeded optional modules, then remeasure.'],
              ['High system memory', 'Jetson shared memory, queues, model load, many capture buffers', 'Use Efficiency, smaller model, fewer cameras; verify recovery and leaks.'],
              ['High temperature / safe mode', 'Cooling, dust, power mode, ambient heat, sustained Detail load', 'Preserve protective throttling; improve cooling or reduce workload.'],
              ['Growing continuity backlog', 'Worker/provider/database outage or poison event', 'Restore dependency, inspect retries/dead letters, do not blindly purge.'],
            ],
          },
        ],
      },
      {
        id: 'storage',
        title: 'Disk or quota pressure',
        blocks: [
          {
            type: 'steps',
            items: [
              'Open Settings > System and compare measured runway with physical free space and tenant quota.',
              'Check whether a rule, Detect All Objects, or threshold change caused an alert/clip surge.',
              'Shorten retention only after confirming evidence and legal requirements.',
              'Move approved exports and external backups out of the runtime data root.',
              'Expand durable storage when the steady-state workload legitimately requires it.',
              'Verify database integrity and camera operation after any low-space event.',
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Do not delete runtime directories by hand during operation',
            text:
              'Manual removal can leave database rows, finalized evidence state, checksums, or active writers inconsistent. Use retention and approved maintenance/backup procedures.',
          },
        ],
      },
      {
        id: 'edge',
        title: 'Edge-device reality',
        blocks: [
          {
            type: 'paragraph',
            text:
              'An Orin Nano’s shared memory, compact cooling, and power envelope are fundamentally different from a laptop RTX 5090. Success on the workstation proves product behavior, not edge capacity. Validate the exact JetPack, power mode, cameras, codecs, model, optional modules, ambient temperature, storage, and reboot path on the target.',
          },
        ],
      },
    ],
    related: ['analytics', 'storage-continuity', 'hardware-recommendation'],
  },
  {
    id: 'notifications-browser-troubleshooting',
    category: 'support',
    title: 'Notification, Login & Browser Troubleshooting',
    description:
      'Recover provider delivery, authentication, blank-page, and stale-dashboard issues without exposing secrets.',
    readTime: 10,
    keywords: ['notification failed', 'login', 'blank page', 'browser cache', 'too many attempts', 'test'],
    sections: [
      {
        id: 'notifications',
        title: 'A notification did not arrive',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Recorded?', description: 'Confirm the alert exists and inspect its severity/type.' },
              { title: 'Selected?', description: 'Confirm event preference and an enabled channel.' },
              { title: 'Budgeted?', description: 'Check hourly budget, medium delay, SMS cooldown, and deduplication.' },
              { title: 'Delivered?', description: 'Inspect continuity, provider test, provider logs, egress, and recipient filtering.' },
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Troubleshoot without sharing secrets',
            text:
              'Do not send SMTP passwords, bot tokens, Twilio auth tokens, webhook destinations, or screenshots that reveal them. Use the sanitized support bundle and provider-side request IDs where available.',
          },
        ],
      },
      {
        id: 'login',
        title: 'Cannot sign in',
        blocks: [
          {
            type: 'steps',
            items: [
              'Confirm the full email-format username, keyboard layout, Caps Lock state, and password manager entry.',
              'After repeated failures, stop and wait for the rate limit rather than continuing to retry.',
              'Clear only the Sentinel site session/cookies or try a private window to distinguish stale browser state.',
              'Confirm the local URL and API health from the Sentinel host.',
              'Use the approved recovery process; never ask support to email the password or place it in a command argument.',
            ],
          },
        ],
      },
      {
        id: 'browser',
        title: 'Blank, stale, or broken dashboard',
        blocks: [
          {
            type: 'table',
            columns: ['Symptom', 'First action', 'Then'],
            rows: [
              ['Old controls after upgrade', 'Hard refresh the Sentinel origin.', 'Clear site cache/service data if the version remains stale.'],
              ['Blank content but navigation loads', 'Open another route and refresh once.', 'Check browser console/API health and the packaged frontend build.'],
              ['Layout cramped on mobile', 'Rotate or use current Chrome/Edge/Firefox.', 'Use the responsive Knowledge navigation and report exact viewport/version.'],
              ['Session returns to login', 'Sign in again.', 'If repeated, check clock, session revocation, proxy/TLS, and API logs.'],
            ],
          },
        ],
      },
      {
        id: 'support',
        title: 'Prepare a useful escalation',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Record Sentinel version, browser/version, local time/timezone, affected user role, and exact route.',
              'State the expected result, observed result, and the last known working time.',
              'Include safe readiness/commissioning results and a sanitized support bundle.',
              'Do not attach footage or personal data unless an approved secure process specifically requires it.',
              'Mention recent camera, model, network, provider, operating-system, or browser changes.',
            ],
          },
        ],
      },
    ],
    related: ['notification-channels', 'account-and-security', 'readiness-center'],
  },
];
