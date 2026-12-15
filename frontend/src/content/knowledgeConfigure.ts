import type { KnowledgeArticle } from './knowledgeBase';

export const configureKnowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'camera-wizard-and-bridge',
    category: 'configure',
    title: 'First-Run Camera Wizard & USB Camera Bridge',
    description:
      'Onboard IP streams, local V4L2 USB/CSI devices, or remote USB webcams across your LAN or Tailscale network using camera_bridge.py.',
    readTime: 11,
    keywords: [
      'setup wizard', 'first run', 'camera bridge', 'camera_bridge.py', 'mediamtx', 'tailscale', 'usb', 'rtsp', 'ffmpeg', 'gpu status',
    ],
    sections: [
      {
        id: 'wizard',
        title: 'Guided first-run onboarding (/setup)',
        blocks: [
          {
            type: 'paragraph',
            text:
              'When a new Sentinel 3.0 deployment has no configured cameras—or anytime an owner or administrator opens /setup—the First-Run Camera Wizard walks through GPU verification, connection selection, discovery, naming, and live preview verification in a single guided flow.',
          },
          {
            type: 'flow',
            title: 'Wizard path',
            items: [
              { title: '1. GPU check', description: 'Reads Readiness Center upfront to confirm NVIDIA CUDA GPU availability.' },
              { title: '2. Connection', description: 'Choose Networked (Camera Bridge or RTSP URL) or Plugged into this Sentinel device.' },
              { title: '3. Discover & name', description: 'Select detected bridge streams, V4L2 devices, or enter an RTSP address.' },
              { title: '4. Verify video', description: 'Polls authenticated preview tickets until Receiving video appears, then opens Live View.' },
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Add cameras even while finishing GPU setup',
            text:
              'Sentinel 3.0 runs AI inference exclusively on an NVIDIA GPU and never falls back to CPU. If the GPU driver or container toolkit is not ready yet, the wizard still lets you add and verify camera streams; detection begins automatically once the GPU check turns green.',
          },
        ],
      },
      {
        id: 'bridge',
        title: 'Share USB webcams from another computer (camera_bridge.py)',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Often a headless GPU server sits in a closet or rack while USB webcams are plugged into a Linux desktop or mini-PC near the entrance. Sentinel’s standalone Camera Bridge script (scripts/camera_bridge.py, downloadable straight from the wizard via GET /api/camera-bridge/script) turns those USB V4L2 cameras into authenticated RTSP-over-TCP streams using only Python 3 standard library and ffmpeg.',
          },
          {
            type: 'steps',
            items: [
              'On the Linux machine with the USB cameras attached, ensure ffmpeg is installed (for example, sudo apt install ffmpeg) and download camera_bridge.py from the Sentinel wizard.',
              'Run python3 camera_bridge.py list to verify detected V4L2 video capture nodes (UVC metadata-only nodes are skipped automatically).',
              'Run python3 camera_bridge.py run (optional flags: --width 1280 --height 720 --fps 15). On first launch it downloads pinned MediaMTX v1.22.1 over HTTPS, verifies its exact SHA-256 digest, generates mode-0600 credentials in ~/.config/sentinel-bridge/bridge.json, and prefers V4L2 MJPEG input so multiple webcams share one USB controller cleanly.',
              'In Sentinel’s wizard, choose Networked > Cameras on another computer and enter the printed Address (LAN IP or Tailscale 100.64.0.0/10 address), Username (sentinel), and generated Password, then click Find cameras.',
              'Assign location names to the discovered cam1, cam2… streams and click Add cameras.',
              'To start the bridge automatically at login on the remote Linux host, run python3 camera_bridge.py install (creates and enables a systemd --user service; reprint credentials anytime with python3 camera_bridge.py show).',
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Run Camera Bridge on a trusted LAN or Tailscale',
            text:
              'Camera Bridge protects stream discovery (:9997) and RTSP playback (:8554, TCP with 1400-byte packets) with generated random passwords, and Sentinel encrypts stored RTSP credentials at rest. Because RTSP media itself is not TLS-encrypted on the wire, run the bridge only over a private LAN segment or an encrypted mesh such as Tailscale.',
          },
        ],
      },
      {
        id: 'local-and-rtsp',
        title: 'Direct RTSP URLs and locally plugged V4L2 cameras',
        blocks: [
          {
            type: 'table',
            columns: ['Option', 'When to choose it', 'Deployment requirement'],
            rows: [
              ['IP camera stream address', 'Dedicated PoE/Wi-Fi IP cameras with native RTSP streams.', 'Use a least-privilege read-only camera account (rtsp://user:pass@host:554/stream).'],
              ['Plugged into this Sentinel device', 'USB webcams or Jetson CSI cameras attached directly to the Sentinel host.', 'On Docker deployments, include docker-compose.camera.yml so /dev/video* nodes map into inference.'],
            ],
          },
        ],
      },
    ],
    related: ['camera-commissioning', 'live-view', 'camera-troubleshooting'],
  },
  {
    id: 'camera-commissioning',
    category: 'configure',
    title: 'Cameras: Scan, Add & Commission',
    description:
      'Connect laptop, USB, Camera Bridge, CSI, or approved RTSP cameras in Settings > Cameras and prove that the complete capture path is ready.',
    readTime: 12,
    keywords: ['camera', 'scan', 'USB', 'webcam', 'RTSP', 'CSI', 'commissioning', 'heartbeat', 'bridge'],
    sections: [
      {
        id: 'scan',
        title: 'Scan for a local camera',
        blocks: [
          {
            type: 'steps',
            items: [
              'Close Camera, Teams, Zoom, OBS, browser calls, and other applications that may hold an exclusive lock on the webcam.',
              'For Docker hosts with direct USB cameras, confirm the stack was started with docker-compose.camera.yml (or use camera_bridge.py from /setup for remote USB hosts).',
              'Open Settings > Cameras and choose Scan for cameras.',
              'Review the reported camera name, V4L2 path or Windows DirectShow index, resolution, and frame rate.',
              'Choose Add on the intended color camera; do not assume a Windows Hello infrared sensor is a normal color webcam.',
              'Keep the commissioning card open until every required check reports ready.',
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Why scanning is deliberate',
            text:
              'Operating systems often expose multiple logical nodes for one physical device—a color capture node, a metadata node, an infrared sensor, or a linked phone camera. Sentinel probes capture capabilities and skips already-owned devices so active streams are never interrupted.',
          },
        ],
      },
      {
        id: 'manual',
        title: 'Add a source manually',
        blocks: [
          {
            type: 'table',
            columns: ['Type', 'Source example', 'Use it for'],
            rows: [
              ['USB', '/dev/video0 or 0', 'Attached local color V4L2 or DirectShow cameras.'],
              ['CSI', 'Deployment-approved Jetson pipeline', 'MIPI CSI ribbon cameras on NVIDIA Jetson Orin appliances.'],
              ['RTSP', 'rtsp://camera-host:554/stream1', 'Network IP cameras and Sentinel Camera Bridge streams (:8554).'],
            ],
          },
          {
            type: 'paragraph',
            text:
              'Assign a durable, location-based name such as “North Entrance — Interior.” RTSP credentials are encrypted at rest and redacted in API responses, while destination policy validates private-network and Tailscale (100.64.0.0/10) addresses against SSRF abuse.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Do not reuse camera administrator credentials',
            text:
              'Create a dedicated read-only streaming user on each IP camera, isolate camera management interfaces on an approved VLAN, and never expose RTSP or Sentinel ports directly to the public Internet.',
          },
        ],
      },
      {
        id: 'commissioning',
        title: 'Commissioning proves the whole path',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Configured', description: 'The stored source is valid and safely redacted for display.' },
              { title: 'Broker', description: 'The API can reach the Redis coordination layer.' },
              { title: 'Capture', description: 'Inference CaptureReader owns the camera and publishes a current heartbeat.' },
              { title: 'Live frame', description: 'A recent frame reached the transient browser preview/live path.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'The API never reopens a commissioned camera handle just to test it. Inference remains the single owner of the capture device, eliminating V4L2 and DirectShow contention.',
          },
        ],
      },
      {
        id: 'lifecycle',
        title: 'Lifecycle and dual-owner removal governance',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Commission video capture first, then configure detection profiles and floor zones.',
              'Use Manage Profiles to maintain separate business-hours and after-hours rules.',
              'Because removing a camera or purging soft-deleted camera records reduces recorded coverage, camera deletion and purge actions require tenant-owner approval (and two distinct owners on multi-owner sites) under Settings > System > Footage Changes.',
              'After replacing physical camera hardware, re-verify commissioning and zone alignment in Live View.',
            ],
          },
        ],
      },
    ],
    related: ['camera-wizard-and-bridge', 'camera-troubleshooting', 'footage-integrity'],
  },
  {
    id: 'profiles-and-templates',
    category: 'configure',
    title: 'Detection Profiles & Template Catalog',
    description:
      'Choose what a camera should watch for, understand all eleven profile templates, and see how specialist 3.0 modules layer cleanly.',
    readTime: 11,
    keywords: ['profile', 'template', 'foot traffic', 'restricted area', 'boundary', 'module required'],
    sections: [
      {
        id: 'profile',
        title: 'A profile is the camera’s operating assignment',
        blocks: [
          {
            type: 'paragraph',
            text:
              'A profile pairs a clear business purpose with the line or polygon zone types needed for that workflow. A camera can store multiple profiles, with one active at a time—while compliance-gated Front-Line Face Recognition and Early Warning physical-event scoring operate alongside the active profile according to their per-camera policy settings.',
          },
        ],
      },
      {
        id: 'catalog',
        title: 'The complete template catalog',
        blocks: [
          {
            type: 'table',
            columns: ['Template', 'Business purpose', 'Current dependency class'],
            rows: [
              ['Foot Traffic', 'Count directional crossings at an entrance or passage.', 'CUDA YOLO11 person detector, ByteTrack, and line logic'],
              ['Restricted Area', 'Alert when a supported object enters a protected region.', 'CUDA YOLO11 detector and polygon zone logic'],
              ['Property Boundary', 'Monitor a perimeter or defined exterior edge.', 'CUDA YOLO11 person/vehicle detector and zone logic'],
              ['Merchandise Watch', 'Measure dwell or loiter activity around high-value displays.', 'Specialist temporal module'],
              ['Parking', 'Track individual bay occupancy and verification state.', 'Specialist parking workflow'],
              ['Anti-Theft', 'Correlate checkout and exit zone paths.', 'Specialist checkout-loss workflow'],
              ['Weapons Scan', 'Monitor designated scan zones under specialist model policy.', 'Dedicated validated specialist model'],
              ['Queue Monitor', 'Estimate queue length and wait behavior.', 'Specialist queue analytics'],
              ['Smoke & Fire', 'Detect validated smoke or flame conditions.', 'Dedicated fire/smoke model'],
              ['License Plate Reader', 'Locate, read, normalize, and match vehicle plates.', 'ALPR OCR pipeline and policy'],
              ['Face Recognition', 'Match faces against a release-backed gallery on approved cameras.', 'YuNet + SFace CUDA service and People compliance gate'],
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Visible is not the same as enabled',
            text:
              'Sentinel shows unavailable templates in a subdued state with an exact explanation and enforces the same check in the API. Upgrading YOLO11 size never substitutes for a specialist model or compliance gate.',
          },
        ],
      },
      {
        id: 'selection',
        title: 'Choose the narrowest profile that solves the problem',
        blocks: [
          {
            type: 'steps',
            items: [
              'Define the operational question in one sentence: what observable movement should trigger what staff action?',
              'Confirm the template shows Ready rather than Module Required or Hardware Limited.',
              'Draw tight floor lines or polygons (plus any pattern_exclusion zones for Early Warning) and give them real location names.',
              'Activate the profile, inspect the Zones overlay in Live View, and test both positive and negative walk-throughs.',
              'Note that deleting, disabling, or switching profiles in ways that reduce coverage enters owner approval on multi-owner sites.',
            ],
          },
        ],
      },
    ],
    related: ['zones', 'early-warning', 'face-recognition'],
  },
  {
    id: 'zones',
    category: 'configure',
    title: 'Lines, Polygons, Exclusion & Dwell Zones',
    description:
      'Draw accurate floor geometry, add Early Warning pattern_exclusion and pattern_dwell zones, and understand dual-owner coverage protection.',
    readTime: 11,
    keywords: [
      'zone', 'line', 'rectangle', 'polygon', 'drawing', 'geometry', 'overlay',
      'pattern_exclusion', 'pattern_dwell', 'dwell', 'exclusion', 'dual control',
    ],
    sections: [
      {
        id: 'tools',
        title: 'Choose geometry by question',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Line (entry_line)',
                kicker: 'Directional crossing',
                description: 'Two points across a doorway, gate, or corridor threshold.',
                points: ['Entry and exit counting', 'Leave visible approach space on both sides', 'Exempt from polygon area limit'],
              },
              {
                title: 'Rectangle & Polygon',
                kicker: 'Monitored floor region',
                description: 'Closed 3-to-100-point shape outlining a restricted, perimeter, or parking area.',
                points: ['Use Polygon mode to match floor perspective', 'Must cover at most 80% of the camera frame', 'Glows with a tether in AI Vision when occupied'],
              },
            ],
          },
        ],
      },
      {
        id: 'early-warning-zones',
        title: 'Early Warning exclusion (pattern_exclusion) and dwell (pattern_dwell) zones',
        blocks: [
          {
            type: 'paragraph',
            text:
              'In Sentinel 3.0, two Early Warning zone types can be attached to any active camera profile regardless of which template the profile uses:',
          },
          {
            type: 'table',
            columns: ['Zone Type', 'Configuration', 'Operational effect'],
            rows: [
              ['pattern_exclusion', '{"patterns": ["person_down", "contact_impulse", ...]}', 'Suppresses the listed Early Warning patterns inside regions where rapid motion or horizontal posture is normal—such as gym mats, playgrounds, dance floors, couches, benches, or beds.'],
              ['pattern_dwell', '{"dwell_s": 300} (10 to 86400 seconds)', 'Defines an owner-configured polygon for the opt-in Extended dwell (owner zones) pattern, logging informational dwell events without sending push notifications or escalating.'],
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Turn exclusion_zone_missed feedback into cleaner geometry',
            text:
              'When reviewers label a false Early Warning welfare check with the reason code exclusion_zone_missed (for example, someone resting on a lobby sofa), draw a pattern_exclusion polygon around that sofa for person_down.',
          },
        ],
      },
      {
        id: 'placement',
        title: 'Placement principles and the 80% frame guard',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Outline the floor plane where feet or vehicle tires travel—not the full height of a person standing in one sample still.',
              'Sentinel automatically rejects polygons covering more than 80% of the camera viewport so operators target specific areas rather than the entire frame.',
              'Exclude swaying foliage, glass reflections, video monitors, and public sidewalks outside your boundary.',
              'Use durable names such as “Loading Bay Interior” or “Gym Mat Exclusion.”',
            ],
          },
        ],
      },
      {
        id: 'coverage-governance',
        title: 'Dual-owner sign-off when deleting or narrowing zones',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Creating a new zone, renaming a zone, or enabling a disabled zone applies immediately. Deleting a zone, shrinking or editing its polygon coordinates, disabling it, or replacing a profile’s zone set can reduce recorded evidence and is governed by gate_coverage_change: only tenant owners can authorize it, and multi-owner tenants require a second owner’s approval in Settings > System > Footage Changes.',
          },
        ],
      },
    ],
    related: ['early-warning', 'footage-integrity', 'live-view'],
  },
  {
    id: 'schedules',
    category: 'configure',
    title: 'Scheduled Profile Changes',
    description:
      'Activate the right camera behavior by local day and time without creating coverage gaps.',
    readTime: 8,
    keywords: ['schedule', 'profile', 'timezone', 'days', 'start time', 'end time'],
    sections: [
      {
        id: 'rule',
        title: 'What a schedule rule controls',
        blocks: [
          {
            type: 'paragraph',
            text:
              'A schedule binds a commissioned camera profile to selected days and local start/end times using the tenant IANA timezone configured in Settings > System (never an individual browser clock).',
          },
          {
            type: 'flow',
            items: [
              { title: 'Camera', description: 'Select the camera whose active assignment changes by time of day.' },
              { title: 'Profile', description: 'Select an already commissioned profile on that camera.' },
              { title: 'Window', description: 'Choose local start/end times and days of the week.' },
              { title: 'Approve & verify', description: 'Satisfy owner coverage sign-off if required and confirm the transition in Live View.' },
            ],
          },
        ],
      },
      {
        id: 'design',
        title: 'Design predictable coverage',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Name profiles for their operating purpose, such as “Lobby — Business Hours” and “Lobby — After Hours.”',
              'Verify site timezone and daylight-saving transitions before relying on automated switches.',
              'Avoid ambiguous overlapping windows on the same camera and test overnight rules that cross midnight.',
              'Schedule creations, edits, or deletions that reduce active camera coverage enter Settings > System > Footage Changes for owner sign-off.',
            ],
          },
        ],
      },
    ],
    related: ['profiles-and-templates', 'footage-integrity', 'hotkeys'],
  },
  {
    id: 'hotkeys',
    category: 'configure',
    title: 'Hotkey Profiles',
    description:
      'Bind a deliberate keyboard shortcut to a camera profile for staffed operating transitions.',
    readTime: 7,
    keywords: ['hotkey', 'keyboard', 'key combo', 'profile activation'],
    sections: [
      {
        id: 'purpose',
        title: 'Where hotkeys help',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Hotkeys let an authorized operator switch a camera’s active profile from the keyboard during repeatable workflows—such as transitioning a receiving bay camera during scheduled deliveries. On multi-owner sites, triggering a profile change that narrows coverage follows owner footage-governance rules.',
          },
        ],
      },
      {
        id: 'create',
        title: 'Create and test a binding',
        blocks: [
          {
            type: 'steps',
            items: [
              'Choose New Hotkey and enter a descriptive state name.',
              'Record a key combination that does not conflict with browser, OS, or accessibility shortcuts.',
              'Select the target camera and one of its commissioned profiles.',
              'Save and test while watching the active profile badge in Live View.',
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Hotkeys are convenience shortcuts, not emergency controls',
            text:
              'Browser focus, keyboard layout, and role permissions affect shortcut execution. Never rely on a keyboard shortcut as the sole trigger for life-safety actions.',
          },
        ],
      },
    ],
    related: ['profiles-and-templates', 'schedules', 'live-view'],
  },
  {
    id: 'parking',
    category: 'intelligence',
    title: 'Parking Occupancy',
    description:
      'Read per-space occupancy and verification state when the specialist parking workflow is active.',
    readTime: 8,
    keywords: ['parking', 'spots', 'occupied', 'available', 'verified'],
    availability: 'Specialist module',
    sections: [
      {
        id: 'map',
        title: 'Understand the parking map',
        blocks: [
          {
            type: 'table',
            columns: ['Metric', 'Meaning', 'Caution'],
            rows: [
              ['Total Spots', 'Configured bays in the active parking layout.', 'Repainting or layout changes require polygon updates.'],
              ['Occupied', 'Spaces currently classified as holding a vehicle.', 'Tall trucks or occlusion can overlap neighboring bays.'],
              ['Available', 'Configured spaces not classified as occupied.', 'Does not confirm physical obstructions or permit rules.'],
              ['Verified', 'Spaces passing the module’s temporal verification check.', 'Keep unverified spaces uncertain rather than guessing.'],
            ],
          },
        ],
      },
      {
        id: 'setup',
        title: 'A reliable parking setup',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Mount cameras high enough to see pavement markings between bays clearly.',
              'Trace pavement bay lines rather than the silhouette of a parked car.',
              'Validate across day, night, rain, glare, snow, and oversized vehicles.',
            ],
          },
        ],
      },
    ],
    related: ['profiles-and-templates', 'zones', 'analytics'],
  },
  {
    id: 'license-plates',
    category: 'intelligence',
    title: 'License Plates & Vehicles of Interest',
    description:
      'Search recent reads, manage a vehicle-of-interest list, and verify plate images visually before acting.',
    readTime: 9,
    keywords: ['ALPR', 'license plate', 'vehicle of interest', 'VOI', 'plate read'],
    availability: 'Specialist module and policy',
    sections: [
      {
        id: 'pipeline',
        title: 'ALPR is a dedicated OCR pipeline',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Locate', description: 'Detect the license plate region under scene angle and illumination.' },
              { title: 'Read', description: 'Extract characters with a specialist OCR model.' },
              { title: 'Normalize', description: 'Apply formatting rules for comparison.' },
              { title: 'Verify', description: 'Compare the cropped plate image visually before taking action.' },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'General vehicle detection does not read plates',
            text:
              'YOLO11 detects vehicles, not plate text. License Plate Reader remains Module Required until the dedicated ALPR pipeline and site policy are provisioned.',
          },
        ],
      },
      {
        id: 'privacy',
        title: 'Governance and visual confirmation',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Always compare the captured plate image with the OCR string—dirt, glare, frames, and look-alike characters (0/O, 8/B, 5/S) can cause misreads.',
              'Record concise, factual business labels on Vehicles of Interest and remove entries once their purpose ends.',
            ],
          },
        ],
      },
    ],
    related: ['status-language', 'alerts-and-evidence', 'footage-integrity'],
  },
  {
    id: 'face-recognition',
    category: 'intelligence',
    title: 'People: Face Recognition, Releases & Identities',
    description:
      'Configure site jurisdiction and camera audiences, manage browser-hashed signed releases, handle 7-day provisional visitors, merge duplicates, use do-not-re-enroll suppression templates, and audit owner-only sightings.',
    readTime: 14,
    keywords: [
      'face recognition', 'people', 'biometric', 'release', 'roster', 'provisional', 'identities',
      'sightings', 'auto-enroll', 'merge', 'suppression', 'do-not-re-enroll', 'erasure', 'yunet', 'sface',
    ],
    availability: 'CUDA YuNet + SFace module and fail-closed policy gate',
    sections: [
      {
        id: 'architecture',
        title: 'Security-only boundary and GPU cryptographic pipeline',
        blocks: [
          {
            type: 'callout',
            tone: 'security',
            title: 'Site security only—never attendance or productivity',
            text:
              'Front-Line Face Recognition is strictly for site security—never for employee productivity, time-and-attendance, or behavior scoring. It is also completely isolated from Early Warning physical-event detection: pattern:* clips never carry face metadata and reject face search with HTTP 403.',
          },
          {
            type: 'flow',
            items: [
              { title: 'Compliance gate', description: 'Closed-gate and public-facing cameras generate zero head crops in inference.' },
              { title: 'YuNet + SFace (CUDA)', description: '2 Hz head detection (160×160) and 128-d ArcFace-aligned embeddings (112×112) run on NVIDIA GPU.' },
              { title: 'HKDF AES-256-GCM', description: 'Transient crops, stored embeddings, and on-disk face media use separate derived keys; names never transit Redis.' },
              { title: '2-of-3 match bands', description: 'Matches require cosine floor, 0.05 identity margin, and 2-of-3 frame agreement, shown as Strong, Possible, or Weak.' },
            ],
          },
        ],
      },
      {
        id: 'onboarding',
        title: '1. Site jurisdiction, policy acknowledgement, and camera audiences',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Upgrades and fresh installations start fail-closed. On the People page (/faces), a tenant Owner completes three onboarding steps before any camera processes faces:',
          },
          {
            type: 'steps',
            items: [
              'Save Site location: enter site name, 2-letter ISO country code (such as US), state or region code (such as IL or NY), optional city, and Site type (Retail, Office, K-12 school, Residential, Venue, or Other).',
              'Acknowledge Biometric policy: review the versioned policy text and click I acknowledge (records an audited SHA-256 policy digest and timestamp).',
              'Classify each camera’s audience (Who it sees): Public-facing (customers, visitors) is permanently blocked from face capture; Employees only, Consented people only, and Private residence follow jurisdiction rules.',
              'Toggle Face recognition per camera: turning recognition Off or narrowing an audience applies immediately. Turning recognition On or widening an audience to Employees only or Consented people only requires dual-control approval—a second Owner on multi-owner sites, or on a single-owner site either an active Admin approval or the Owner’s Re-confirm after a 24-hour cooling-off period.',
            ],
          },
        ],
      },
      {
        id: 'releases-and-manual',
        title: '2. Signed Release Roster and manual verification with written release',
        blocks: [
          {
            type: 'paragraph',
            text:
              'No identity in Sentinel 3.0 can hold a person’s name or long-term retention without an active written release on the Release roster. Legacy raw photo upload endpoints were removed so unverified external files cannot bypass live quality and consent checks.',
          },
          {
            type: 'bullets',
            items: [
              'Zero document upload: when you pick a signed release file on the Release roster, your browser computes its SHA-256 fingerprint locally and sends only that 64-character digest (release_doc_sha256) with the signer name, signed date, and end date. Keep the original signed document in your own records.',
              'Release scopes & minors: select whether the release covers Automatic enrollment and recognition and/or Keeping a do-not-re-enroll template after erasure. If The signer is a minor is checked, a verified parent/guardian signature checkbox is mandatory.',
              'Manual identity linking & naming: add the person’s signed release first, have them appear briefly at an approved camera (or select their provisional card under Identities), click Link, choose their release, and confirm Name to show. Linked identities expire at the earliest of release end date, revocation, 90 days unseen, or 3 years.',
              'Immediate revocation cascade: clicking Revoke on a release withdraws consent at once and permanently erases every identity, face sample, image, and suppression template linked to it.',
            ],
          },
        ],
      },
      {
        id: 'auto-enroll',
        title: '3. Consented auto-enrollment and 7-day provisional visitors',
        blocks: [
          {
            type: 'paragraph',
            text:
              'At US sites only, an Owner can request Automatic enrollment for cameras classified as Consented people only by checking the site attestation, setting a Daily cap (1 to 500 new people per day, default 50), and completing dual-control approval (turning it Off is immediate).',
          },
          {
            type: 'bullets',
            items: [
              'Strict 3-sample quality gate: novel faces enroll only after 3 frontal samples (inter-ocular distance >= 40 px, |yaw| <= 15 degrees) captured at least 1 second apart with pairwise consistency.',
              '7-day provisional lifecycle: enrolled visitors appear as unnamed cards badged auto-enrolled · unverified, cannot be renamed, pause enrollment for the day if the daily cap is hit, and automatically erase after 7 days unless linked to a signed release.',
            ],
          },
        ],
      },
      {
        id: 'merge-erase-sightings',
        title: '4. Merging duplicates, suppression list, subject erasure, and owner-only sightings',
        blocks: [
          {
            type: 'table',
            columns: ['Workflow', 'Who can perform it', 'Exact system behavior'],
            rows: [
              ['Merge duplicate visitor cards', 'Owners and Admins', 'Click Merge on the card to keep and select the duplicate. Moves up to 5 total encrypted face samples (re-binding AES-256-GCM AAD), transfers sighting logs, deletes the duplicate, and records a pseudonymous Merkle block.'],
              ['Subject erasure', 'Owners and Admins', 'Click Erase on the identity card. Immediately deletes the identity row, encrypted embeddings, enroll: thumbnails, and non-held sightings (any legal_hold sighting keeps its evidentiary crop with known_face_id set to NULL). Verified subject erasure requests execute within 7 days unless a legal-hold exception is recorded.'],
              ['Suppression list (do-not-re-enroll template)', 'Owners and Admins (with covering release)', 'During Erase, check Keep a do-not-re-enroll template and pick an active release with covers_suppression. Stores one nameless, image-free encrypted average vector so auto-enrollment skips that person until the release ends or is revoked. Without a template, a 30-day banner warns they could reappear as a new provisional visitor.'],
              ['Sightings timeline', 'Owners ONLY (audited)', 'Shows 30-day history of where and when people were seen (de-duplicated into 10-minute visits) with qualitative match bands (never percentages). Every list load and crop view is written to the audit log; Admins and Viewers cannot access Sightings.'],
            ],
          },
        ],
      },
    ],
    related: ['footage-integrity', 'live-view', 'navigation-and-access'],
  },
  {
    id: 'early-warning',
    category: 'intelligence',
    title: 'Early Warning: Physical Events & Site Calibration',
    description:
      'Understand GPU-only body-kinematic patterns, welfare checks, stage SOP playbooks, strict identity isolation, 7-day shadow pilots, structured labeling, and owner-approved site calibration.',
    readTime: 15,
    keywords: [
      'early warning', 'physical events', 'rtmpose', 'bytetrack', 'pose', 'skeleton', 'welfare check',
      'person down', 'knife-like object near hand', 'event score', 'uncalibrated', 'sop', 'shadow mode',
      'calibration', 'platt', 'irls', 'dpia', 'pattern_exclusion', 'pattern_dwell',
    ],
    availability: 'CUDA ByteTrack + RTMPose-t with jurisdiction & DPIA gate',
    sections: [
      {
        id: 'principles',
        title: 'Observable physical events, never motives or identity',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Sentinel 3.0 Early Warning evaluates multi-object ByteTrack trajectories and 17-keypoint RTMPose-t body kinematics on an NVIDIA CUDA GPU to flag observable physical events—such as a rapid fall to horizontal stillness, a fast push or strike impulse with reaction displacement, or a knife-like object near hand—for immediate human review.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Four non-negotiable guardrails',
            text:
              '1) Observable geometry only—models never infer emotions or motives. 2) Uncalibrated priors—shipped weights (priors-2026-12-15) are starting points labeled event score (uncalibrated) and never shown with a percent symbol. 3) Complete identity isolation—zero face imports, zero track IDs in pt live packets or pattern trace lines, alerts.bbox stored as NULL, and HTTP 403 blocking Face Search, ReID, and AI Video Search on all pattern:* clips. 4) Every SOP card ends with: “No action is taken against an individual on this alert alone.”',
          },
        ],
      },
      {
        id: 'catalog',
        title: 'Physical-event catalog, stages, and GPU burst priority',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Pose estimation costs zero GPU compute on calm scenes. When the box-level InteractionGate opens, BurstScheduler allocates up to 15 posed fps per camera within the global pose budget (60 crops/s default), prioritizing Person down — welfare check first. If thermal throttling or load drops posed rate below a pattern’s minimum FPS, that pattern reports inactive_low_fps and emits zero events.',
          },
          {
            type: 'table',
            columns: ['Pattern', 'Stage -> Severity', 'Min FPS', 'Behavior & Safeguards'],
            rows: [
              ['Close-proximity rapid approach (rapid_approach)', 'early_warning -> low', '8 fps', 'Default on where policy allows. Recorded on the timeline only (no push notification) until a site calibration is active for rapid_approach.'],
              ['Contact impulse (push or strike) (contact_impulse)', 'alert -> high', '12 fps', 'Default on*. Requires fast arm movement with reaction displacement or limb asymmetry; slow sustained contact (such as a hug) suppresses scoring.'],
              ['Multi-person rapid movement (multi_person_rapid_movement)', 'critical -> critical', '12 fps', 'Default on*. Requires 2+ people, repeated alternation, and 1500 ms persistence. Bypasses hourly notification budget (10/camera-hour cap).'],
              ['Person down — welfare check (person_down)', 'welfare -> high', '6 fps', 'Default on*. Strictly a welfare check (fast vertical drop + horizontal stillness). Uses distinct non-red welfare styling, bypasses hourly budget (10/camera-hour cap), and is excluded from camera alert-rate fairness flags.'],
              ['Knife-like object near hand (weapon_near_hand)', 'alert (high) / critical', '6 fps', 'Default on* (knife on; scissors and baseball bat optional per camera). Requires 2-of-3 frame corroboration; escalates to critical only with raised arm + close hand proximity within 3 s.'],
              ['Convergence/dispersal (tracked people) (crowd_convergence)', 'alert -> high', '4 fps', 'Opt-in (requires camera Venue crowd flag). Evaluates velocity divergence across 6+ settled tracks.'],
              ['Extended dwell (owner zones) (extended_dwell)', 'info -> info', '1 fps', 'Off by default; requires owner pattern_dwell polygons. Events list only—never notifies or escalates.'],
            ],
          },
        ],
      },
      {
        id: 'sops-and-policy',
        title: 'SOP playbooks, exclusion zones, and jurisdiction / DPIA gates',
        blocks: [
          {
            type: 'table',
            columns: ['Stage', 'Default Site SOP (editable up to 2048 chars by Owner/Admin)'],
            rows: [
              ['early_warning', 'Watch the camera live for 30–60 seconds.'],
              ['alert', 'On-site staff observe the area and de-escalate if needed.'],
              ['critical', 'After confirming on the live view, follow the site emergency procedure.'],
              ['welfare', 'Check on the person. Call for medical help if they need it.'],
              ['info', 'Review when convenient. No action is required.'],
            ],
          },
          {
            type: 'bullets',
            items: [
              'Every SOP edit is versioned, HTML-escaped, and audited, and every event records which sop_version was displayed above the fixed footer: “No action is taken against an individual on this alert alone.”',
              'Draw pattern_exclusion polygons over gym mats, beds, benches, dance floors, and play areas to suppress expected motion.',
              'US jurisdiction gate: default on (except office sites, which default off until Owner-enabled). On employee_only cameras in configured notice states (CT, NY, DE, CA by default—verify with counsel), Early Warning stays locked off until a tenant Owner records an audited employee-monitoring notice acknowledgement.',
              'EU / EEA / UK gate: all patterns default off and require a tenant Owner to upload a PDF DPIA (<= 10 MB, SHA-256 audited) before enabling any pattern or feature sampling. At workplace, school, or unclassified EU/EEA/UK sites, confrontation patterns (rapid_approach, contact_impulse, multi_person_rapid_movement) are permanently disabled.',
            ],
          },
        ],
      },
      {
        id: 'shadow-and-feedback',
        title: '7-day shadow mode pilot and structured event labeling',
        blocks: [
          {
            type: 'steps',
            items: [
              'Start new cameras in a 7-day Shadow mode pilot (shadow: true). Sentinel scores live scenes and records up to 60 PatternEvent rows per camera-hour with 30-day review clips (pattern_event_clips), without creating Alerts or sending notifications.',
              'Note role privacy: Viewer sessions receive 404 on shadow events and see only pose skeletons (no stage, event score, or group halos) on live shadow cameras. Turning shadow mode on, lowering sensitivity, or turning patterns off applies immediately and notifies all Owners.',
              'Owners and Admins review clips and submit structured feedback using fixed outcomes (true_escalated, true_resolved, false_benign, or unsure—Owner label wins on conflict; ties become unsure).',
              'Select a fixed structured reason code (general: play, hug, sport, staff, dance, other; welfare check: person_ok, assistance_given, exclusion_zone_missed). Free-text notes are disabled by design.',
            ],
          },
        ],
      },
      {
        id: 'calibration',
        title: 'Site calibration, fairness diagnostics, and instant owner rollback',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Platt Scaling (platt)',
                kicker: '30+ distinct labeled events (>= 10 positives)',
                description: 'Fits scale and bias on the pattern’s prior log-odds for your site.',
                points: ['Proposable by Owner or Admin', 'Calibrates precision on triggered windows', 'Unlocks low-severity notifications for rapid_approach'],
              },
              {
                title: 'Full IRLS Refit (full)',
                kicker: '100+ positives and 300+ negatives',
                description: 'L2-regularized logistic regression shrunk toward catalog priors across the 18 allowlisted kinematic scalars.',
                points: ['Optional 30-day scalar-only pattern_feature_samples', 'Zero images or IDs in feature samples', 'Samples purged automatically on refit activation'],
              },
            ],
          },
          {
            type: 'bullets',
            items: [
              'Strict Owner approval & separation of duties: only a tenant Owner can approve, reject, or roll back a calibration (Admins and Platform Admins are rejected). On multi-owner sites, a different Owner than the proposer must approve; single-owner approvals are flagged self_approved and audited.',
              'Camera fairness & noisy-camera hints: after 24 camera-hours, Sentinel flags cameras whose non-welfare alert rate deviates from the site mean and suggests exclusions or sensitivity tuning when 7-day confirmed precision drops below 0.30 across 10+ labeled events.',
              'Stale protection & instant rollback: calibrations automatically go stale if MODEL_ID or SCORER_VERSION changes, and any Owner can roll back to uncalibrated priors in one click.',
            ],
          },
        ],
      },
    ],
    related: ['zones', 'alerts-and-evidence', 'live-view'],
  },
  {
    id: 'roi-calculator',
    category: 'intelligence',
    title: 'ROI Calculator',
    description:
      'Model labor, loss, and operating assumptions transparently without presenting a planning estimate as guaranteed savings.',
    readTime: 7,
    keywords: ['ROI', 'calculator', 'payback', 'annual savings', '3 year'],
    sections: [
      {
        id: 'inputs',
        title: 'The calculator is an assumptions model',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Enter your site’s real baseline costs and conservative impact ranges to estimate payback months, annual savings, and three-year savings. The calculator is a planning tool—it does not audit accounting ledgers or guarantee future financial outcomes.',
          },
        ],
      },
      {
        id: 'method',
        title: 'Build a defensible estimate',
        blocks: [
          {
            type: 'steps',
            items: [
              'Use a documented historical period for labor, shrinkage, or downtime inputs.',
              'Include GPU appliance hardware, installation, maintenance, and operator review time.',
              'Compare low, expected, and high scenarios rather than quoting a single point figure.',
              'Re-evaluate against real site records after commissioning.',
            ],
          },
        ],
      },
    ],
    related: ['analytics', 'sentinel-overview', 'hardware-recommendation'],
  },
];
