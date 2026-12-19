import type { KnowledgeArticle } from './knowledgeBase';

export const monitorKnowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'dashboard',
    category: 'monitor',
    title: 'Dashboard Command Center',
    description:
      'Read the operating summary, camera previews, activity feed, and GPU system health without mistaking a summary for a full investigation.',
    readTime: 8,
    keywords: ['dashboard', 'people inside', 'alerts today', 'cameras online', 'system health', 'setup wizard'],
    sections: [
      {
        id: 'summary-cards',
        title: 'What the summary cards mean',
        blocks: [
          {
            type: 'table',
            columns: ['Card', 'Meaning', 'Best follow-up'],
            rows: [
              ['People Inside', 'Current occupancy estimate from configured crossing lines backed by ByteTrack occlusion continuity.', 'Compare with Entered and Exited totals; inspect line placement in Live View if drift appears.'],
              ['Alerts Today', 'Alerts recorded during the current local day, including unreviewed zone, watchlist, and active Early Warning alerts.', 'Open Alerts to triage unreviewed items by severity and stage SOP.'],
              ['Cameras Online', 'Cameras reporting an active capture heartbeat out of all configured cameras.', 'Run the First-Run Camera Wizard (/setup) or check Commissioning in Settings > Cameras for offline sources.'],
              ['Parking Available', 'Open spaces when the specialist parking module is active.', 'Open Parking for per-space occupancy and verification state.'],
              ['Exited Today', 'Departure count displayed when parking is not the primary dashboard card.', 'Use Analytics to compare hourly and weekly traffic patterns.'],
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Counts are operational estimates',
            text:
              'Heavy crowding, camera angle, or a poorly placed doorway line can still introduce counting drift even with ByteTrack two-stage tracking. Validate counts on representative shifts before using them for regulated occupancy.',
          },
        ],
      },
      {
        id: 'camera-and-activity',
        title: 'Camera previews and recent activity',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Dashboard previews answer “is something happening right now?” in a compact grid. Select any camera to open Live View for low-latency WebSocket video, synchronized AI Vision HUD reticles, profile switching, and the Live Model Trace terminal. Recent Activity surfaces the latest detections, welfare checks, and operating events; use Alerts or Incidents for formal disposition and clip verification.',
          },
          {
            type: 'flow',
            items: [
              { title: 'Notice', description: 'Spot a count shift, welfare check, alert badge, or offline camera.' },
              { title: 'Open', description: 'Jump to Live View, Alerts, or Settings > System.' },
              { title: 'Verify', description: 'Inspect live context, stage SOP instructions, and clip receipts.' },
              { title: 'Record', description: 'Mark the alert disposition or link related events into an Incident.' },
            ],
          },
        ],
      },
      {
        id: 'health-panel',
        title: 'System health and GPU readiness',
        blocks: [
          {
            type: 'paragraph',
            text:
              'CPU, memory, disk, GPU temperature, uptime, and thermal throttle signals explain runtime behavior. Because Sentinel 3.0 runs inference exclusively on an NVIDIA CUDA GPU, always pair System Health gauges with Settings > System > Readiness Center to confirm GPU CUDA availability, dual Redis health, model provenance, and storage runway.',
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Green host gauges are not full readiness',
            text:
              'The web API can stay responsive while GPU CUDA is unavailable, redis-transient is restarting, or a camera lacks an active profile. Use Readiness Center for commissioning sign-off.',
          },
        ],
      },
    ],
    related: ['live-view', 'alerts-and-evidence', 'camera-wizard-and-bridge'],
  },
  {
    id: 'live-view',
    category: 'monitor',
    title: 'Live View, AI Vision Overlay & Live Model Trace',
    description:
      'Monitor low-latency WebSocket video with synchronized AI Vision reticles, clean and analyst HUD controls, face cards, pattern skeletons, and the Live Model Trace terminal.',
    readTime: 13,
    keywords: [
      'live view', 'stream', 'websocket', 'expand', 'zone overlay', 'profile switch', 'ai vision', 'overlay',
      'guard mode', 'analyst mode', 'cinematic mode', 'clean', 'focus', 'reticle', 'predicted box', 'ai paused',
      'heading', 'heartbeat', 'now watching', 'timeline', 'detector score', 'event score', 'skeleton', 'model trace',
    ],
    sections: [
      {
        id: 'grid',
        title: 'Low-latency WebSocket video and grid controls',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Live View streams source-rate camera video over an authenticated WebSocket (/ws/live/{camera_id}) backed by per-camera CaptureReader threads and an isolated, in-memory redis-transient broker. When WebRTC WHEP is enabled in /api/stream/config, the player negotiates a single-use WHEP session with ICE trickle support and gates video handoff on the first decoded frame, automatically falling back to WebSocket JPEG frames on ICE failure, HTTP error, or stall. Each binary JPEG frame carries a 16-byte capture header so the browser canvas draws video and matching JSON perception packets on the exact same frame. When no operator is watching a camera, live JPEG encoding drops to zero.',
          },
          {
            type: 'bullets',
            items: [
              'Live confirms the browser holds a single-use live ticket and an active WebSocket re-verified every 60 seconds against your session and role.',
              'Offline, Reconnecting, or Live view unavailable means the transient live link dropped; detection and clip recording continue on persistent Redis while the player reconnects automatically.',
              'Viewer limit reached appears when a camera already has four concurrent live viewers (or your account has six open live views); close an unused tab and it reconnects shortly.',
              'Adaptive quality automatically steps JPEG compression (72 to 55 to 40) before stepping frame rate (15 to 10 to 5 fps) when a browser link is congested.',
              'Closing Live View never stops background GPU inference, clip recording, or alerting.',
            ],
          },
        ],
      },
      {
        id: 'ai-vision',
        title: 'Reading the AI Vision HUD, reticles, face cards, and pattern skeletons',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Video plays smoothly at capture rate while an adaptive jitter buffer (up to 200 ms) aligns every reticle, trail, face ring, and Early Warning pose glyph to the frame on screen. Every mark reflects a real GPU model output rather than decorative animation.',
          },
          {
            type: 'table',
            columns: ['Mark', 'What it means'],
            rows: [
              ['Corner-bracket reticle with label (PERSON #3)', 'A confirmed ByteTrack object. The track number and color match the same object inside the Live Model Trace side terminal.'],
              ['Dashed corner reticle', 'Predicted position between detector passes. Fades out if no detector confirmation arrives within roughly 300 ms.'],
              ['Segmented bar (Analyst mode)', 'Detector score (uncalibrated). More lit segments indicate a stronger class match; it is not a probability and is never shown with a percent symbol.'],
              ['Dwell timer (0:14) and fading trail', 'How long the track has remained in view and where its centre moved over the last three seconds.'],
              ['Velocity chevron labelled heading', 'Current travel direction derived from recent Kalman velocity; hidden in Guard mode.'],
              ['Brightening focus outline and glowing zone tether', 'Highlights an object currently inside an active monitored zone.'],
              ['Head lock ring and face identity card', 'On compliance-approved face cameras: Known or New in Guard mode, and resolved names for owners and administrators in Analyst mode (owners also see logged visits today). Cards report qualitative match bands (strong match, possible match, weak match), frame agreement (2/3 agree), and auto-enrolled · unverified for 7-day provisional visitors.'],
              ['17-keypoint skeleton glyph, stage halo, and event score (uncalibrated) bar', 'Early Warning physical-event layer (pt packet) drawn while the interaction gate is open. Skeletons align by bounding box without track IDs or identities. Shows stage-colored group halos, an event score (uncalibrated) bar without percentages, or an inactive badge if posed FPS drops below the pattern floor. Viewers on shadow cameras see skeletons only.'],
              ['Red alert banner, steady outline, or single ring', 'Active alert indicator. Critical non-flood alerts show one expanding ring in Analyst and Cinematic modes and a steady red outline in Guard mode.'],
              ['AI PAUSED – video only', 'Camera video continues streaming while GPU inference is restarting, thermally paused, or awaiting an NVIDIA CUDA device.'],
            ],
          },
          {
            type: 'table',
            columns: ['HUD Mode or Layer Posture', 'Who can use it and what it shows'],
            rows: [
              ['Clean or Focused layer toggles (Boxes, Trails, Faces, Zones, HUD)', 'All roles: switch individual layers off for a completely clean video feed or a focused view showing only active zones and alert outlines.'],
              ['Guard (default)', 'All roles: calm shift posture showing target reticles, occupied zones, steady alert outlines, and generic Known or New face cards. Forced automatically when OS reduced motion is active.'],
              ['Analyst', 'Owners and administrators only: enables motion trails, heading chevrons, dwell timers, uncalibrated detector and event score bars, and permitted face identity names.'],
              ['Cinematic', 'All roles for wall monitors: full motion with a soft vignette; omits personal names, track IDs, and people counts.'],
            ],
          },
          {
            type: 'bullets',
            items: [
              'The AI VISION status chip reports video fps, AI fps, GPU milliseconds per pass with a sparkline, tracked object count, and a heartbeat dot that blinks once per detector pass.',
              'Your chosen HUD mode and layer toggles persist so your station reopens in your preferred clean, focused, guard, or analyst layout.',
              'Below expanded views (outside Cinematic mode), the 5-minute Timeline Ribbon plots people-in-view density with red alert ticks and pink enrollment ticks.',
            ],
          },
        ],
      },
      {
        id: 'model-trace',
        title: 'Expanded view and the Live Model Trace side terminal',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Expand any camera tile and toggle Model trace to open the read-only side terminal (GET /api/inference/trace/{camera_id}). It streams metadata-only detect, track, rule, face, alert, pattern, and system lines from a capped Redis stream so operators can audit what the GPU models reported in real time.',
          },
          {
            type: 'bullets',
            items: [
              'Now watching displays live cards for currently tracked objects with dwell time, occupied zones, and role-permitted face status.',
              'Bidirectional hover link: hover a trace line to highlight that reticle on the live canvas, or hover a reticle on the video to highlight its trace lines.',
              'Early Warning pattern lines intentionally omit track numbers and names so physical-event kinematics remain separated from identity.',
              'Use stage filter buttons (detect, track, rule, face, alert, pattern) or Pause and Resume to inspect busy scenes.',
            ],
          },
        ],
      },
      {
        id: 'overlays',
        title: 'Zone overlays and switching the active profile',
        blocks: [
          {
            type: 'steps',
            items: [
              'Expand the camera you want to inspect or reassign.',
              'Review the active profile badge and select Zones to verify lines, detection polygons, and Early Warning exclusion or dwell regions against the live floor.',
              'Select another commissioned profile from the header dropdown when operational state changes (note that narrowing coverage on multi-owner sites may enter owner approval).',
              'Stage a controlled walk-through and confirm both the AI Vision HUD and Live Model Trace reflect the expected rule.',
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Recommission after physical movement',
            text:
              'Any change in camera aim, mount angle, lens zoom, or stream aspect ratio shifts normalized zone coordinates. Re-check zone overlays after maintenance or cleaning.',
          },
        ],
      },
      {
        id: 'privacy',
        title: 'Secure streaming boundaries',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Live frames stay strictly in volatile memory inside redis-transient and are never written to disk by Live View. Every WebSocket enforces browser Origin checks, single-use ticket consumption, and 60-second session re-validation: signing out, changing a password, or demoting a role closes open streams immediately.',
          },
        ],
      },
    ],
    related: ['camera-wizard-and-bridge', 'early-warning', 'face-recognition'],
  },
  {
    id: 'daily-digest',
    category: 'monitor',
    title: 'Daily Digest',
    description:
      'Turn a selected time window into an executive summary of alerts, cameras, severity, and notification-ready text.',
    readTime: 6,
    keywords: ['digest', 'summary', '12 hours', '24 hours', '48 hours', '7 days'],
    sections: [
      {
        id: 'window',
        title: 'Choose the right window',
        blocks: [
          {
            type: 'table',
            columns: ['Window', 'Useful for', 'Interpretation'],
            rows: [
              ['12 hours', 'Shift handoff', 'A focused view of the most recent operating period.'],
              ['24 hours', 'Daily management review', 'Captures a full day without hiding overnight events.'],
              ['48 hours', 'Weekend or missed-day catch-up', 'Useful when a manager was away for one day.'],
              ['7 days', 'Weekly pattern review', 'Shows volume and mix, but investigate individual events elsewhere.'],
            ],
          },
        ],
      },
      {
        id: 'content',
        title: 'What the digest contains',
        blocks: [
          {
            type: 'paragraph',
            text:
              'The Digest presents total and unreviewed alerts, active-camera context, severity distribution, alert-type distribution, and a notification preview. Regenerate after changing the time window. The preview is a concise communication aid; it does not replace evidence clips, incident notes, or the Merkle audit chain.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Zero can be meaningful—or incomplete',
            text:
              'No alerts can mean a quiet site, disabled profiles, shadow-only Early Warning pilots, an offline camera, or unavailable GPU inference. Pair a quiet digest with Camera Online and Readiness Center checks.',
          },
        ],
      },
      {
        id: 'handoff',
        title: 'A disciplined handoff',
        blocks: [
          {
            type: 'steps',
            items: [
              'Generate the digest for the completed shift or business day.',
              'Open the Alerts queue and resolve unexplained critical, welfare, or high items.',
              'Create or update Incidents for activity that requires continued investigation and clip hold protection.',
              'Record any offline camera or GPU readiness condition separately from security events.',
              'Share only through an approved channel and follow the site retention policy.',
            ],
          },
        ],
      },
    ],
    related: ['alerts-and-evidence', 'incidents', 'dashboard'],
  },
  {
    id: 'alerts-and-evidence',
    category: 'monitor',
    title: 'Alerts, SOP Playbooks & Evidence Integrity',
    description:
      'Triage zone, watchlist, and Early Warning alerts, follow stage SOP playbooks and welfare checks, and verify read-only clip receipts.',
    readTime: 12,
    keywords: [
      'alerts', 'severity', 'reviewed', 'false positive', 'evidence', 'sha-256', 'clip', 'early warning',
      'welfare check', 'sop', 'knife-like object near hand', '0440',
    ],
    sections: [
      {
        id: 'triage',
        title: 'Triage the queue',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Alerts represent machine-generated detections that crossed an active profile rule, watchlist threshold, or Early Warning physical-event stage. Filter by severity and camera, then select an alert to inspect its finalized video clip, timestamp, disposition state, SHA-256 evidence receipt, and—for Early Warning pattern:* events—its stage SOP playbook.',
          },
          {
            type: 'table',
            columns: ['Severity / Stage', 'Typical posture', 'Operator response'],
            rows: [
              ['Critical', 'Urgent configured rule or sustained multi-person / corroborated Early Warning stage', 'Confirm immediately on Live View and follow the site emergency procedure rather than acting on the badge alone.'],
              ['High / Welfare', 'Person down — welfare check, contact impulse, knife-like object near hand, or restricted breach', 'For welfare checks, check on the person promptly and summon medical help if needed; for security alerts, observe and de-escalate per SOP.'],
              ['Medium', 'Notable zone or loiter activity requiring awareness', 'Review in queue order; notifications delay 30 seconds to collapse rapid bursts.'],
              ['Low / Info', 'Routine context or calibrated close-proximity early warning', 'Review for situational awareness and trend tuning.'],
            ],
          },
        ],
      },
      {
        id: 'early-warning-sops',
        title: 'Early Warning alerts, welfare checks, and SOP disclaimer',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Early Warning alerts (pattern:*) describe observable body kinematics or object-hand proximity—such as Person down — welfare check or Knife-like object near hand. They display up to three plain-language contributing signals (low, medium, or high) and an event score (uncalibrated) value without percentage signs, paired with the site SOP for that stage and the permanent footer: “No action is taken against an individual on this alert alone.”',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Identity isolation on pattern:* clips',
            text:
              'Early Warning alerts store no bounding box (bbox is NULL) and never join face identities. Their clips remain playable for human review and evidence receipts, but Sentinel blocks Face Search, multi-camera Re-Identification (ReID), and AI Video Search indexing on all pattern:* media with HTTP 403.',
          },
        ],
      },
      {
        id: 'states',
        title: 'Review states and permanent escalation protection',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'New',
                kicker: 'Unworked',
                description: 'No operator disposition has been recorded.',
                points: ['Prioritize critical and welfare items', 'Watch the full clip', 'Read the stage SOP card'],
              },
              {
                title: 'Reviewed',
                kicker: 'Seen and assessed',
                description: 'An operator completed normal review.',
                points: ['Preserves clip under normal retention', 'Supports shift accountability', 'Pair with structured Early Warning feedback when applicable'],
              },
              {
                title: 'False Positive',
                kicker: 'Rule did not match reality',
                description: 'Benign motion or scene geometry triggered the rule.',
                points: ['Valuable tuning signal', 'Add a pattern_exclusion zone if recurring', 'Never use to hide real events'],
              },
              {
                title: 'Escalated',
                kicker: 'Permanent evidence hold',
                description: 'Requires formal follow-up and latches permanent clip protection.',
                points: ['Latches evidence_protected_at permanently', 'Exempt from automatic retention cleanup', 'Group related alerts into an Incident'],
              },
            ],
          },
        ],
      },
      {
        id: 'receipt',
        title: 'Immutable 0440 clips and evidence integrity receipts',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Seal (0440)', description: 'Worker finalizes the MP4, locks permissions to 0440, and appends footage.sealed to the Merkle chain.' },
              { title: 'Read-only API', description: 'The API mounts clip storage read-only and re-hashes the file in 1 MiB chunks on receipt request.' },
              { title: 'Compare', description: 'Matching observed and recorded SHA-256 digests confirm local byte integrity without mutating DB rows.' },
              { title: 'Sign / Respond', description: 'Hardware RoT Ed25519 signing succeeds only on matching bytes; mismatches require immediate investigation.' },
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Integrity is not automatic legal admissibility',
            text:
              'A verified SHA-256 receipt proves the file on disk matches the bytes finalized by Sentinel. Pair it with authenticated NTP clock sync, physical custody controls, and human verification—never infer motive or identity from a general detector.',
          },
        ],
      },
    ],
    related: ['early-warning', 'footage-integrity', 'incidents'],
  },
  {
    id: 'incidents',
    category: 'monitor',
    title: 'Incident Timelines & Evidence Holds',
    description:
      'Organize related alerts into a durable investigation case that protects linked video clips from automatic retention expiry.',
    readTime: 7,
    keywords: ['incident', 'timeline', 'open', 'investigating', 'closed', 'alerts', 'legal hold', 'dual control'],
    sections: [
      {
        id: 'difference',
        title: 'Alert versus incident',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Alert',
                kicker: 'Machine observation',
                description: 'A single detection or physical-event trigger with time, camera, score, and clip.',
                points: ['Higher volume', 'Rule or pattern driven', 'Subject to normal retention unless escalated or linked'],
              },
              {
                title: 'Incident',
                kicker: 'Human case record & hold',
                description: 'A named investigation grouping related alerts and protecting their clips from automatic deletion.',
                points: ['Operator curated', 'Tracks Open, Investigating, and Closed states', 'Deletion requires owner sign-off'],
              },
            ],
          },
        ],
      },
      {
        id: 'workflow',
        title: 'Incident workflow and dual-owner deletion guard',
        blocks: [
          {
            type: 'steps',
            items: [
              'Create a factual title stating the observable situation, location, and date without asserting unverified motive.',
              'Link all related alerts so their finalized clips receive permanent retention protection.',
              'Move the case from Open to Investigating while gathering context and external notes.',
              'Close the incident when response is complete; closing keeps the record and clip protection intact.',
              'Because deleting an incident removes retention protection from its clips, deletion enters Settings > System > Footage Changes and requires two-owner approval on multi-owner tenants.',
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Severity follows the highest linked alert',
            text:
              'An incident displays the strongest severity among its linked alerts as a triage cue; it does not replace your organization’s own incident classification.',
          },
        ],
      },
      {
        id: 'quality',
        title: 'Write records another operator can inherit',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Separate direct camera observations from witness statements or assumptions.',
              'Reference exact camera names, UTC/local timestamps, and Evidence Receipt verification.',
              'Never paste passwords, RTSP URLs with credentials, or unnecessary personal data into case notes.',
            ],
          },
        ],
      },
    ],
    related: ['alerts-and-evidence', 'footage-integrity', 'daily-digest'],
  },
  {
    id: 'smart-search',
    category: 'monitor',
    title: 'Smart Search',
    description:
      'Query recorded detections by object class, camera, date range, and detector confidence, and understand Early Warning privacy exclusions.',
    readTime: 8,
    keywords: ['smart search', 'object type', 'camera', 'date', 'confidence', 'results', 'pattern exclusion'],
    sections: [
      {
        id: 'filters',
        title: 'Build a precise search',
        blocks: [
          {
            type: 'table',
            columns: ['Filter', 'Use it when', 'Important limit'],
            rows: [
              ['Object type', 'You know the recorded detection class, such as person or vehicle.', 'Matches stored object labels rather than arbitrary visual descriptions.'],
              ['Camera', 'The location is known.', 'Historical records from removed cameras remain searchable by camera identifier.'],
              ['From / To', 'You have an event window.', 'Uses the tenant timezone configured in Settings > System.'],
              ['Minimum confidence', 'You want to narrow or broaden general object detections.', 'Setting confidence too high can hide distant or partially occluded detections.'],
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Start broad, then narrow',
            text:
              'Begin with camera and a realistic time window before tightening class or confidence filters. Over-filtering is the most common reason an existing detection appears missing.',
          },
        ],
      },
      {
        id: 'results',
        title: 'Read the result grid and pattern:* privacy exclusions',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Each result corresponds to a stored alert record (up to 100 per query) with its thumbnail, class label, camera, timestamp, and read-only finalized clip when available.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Early Warning (pattern:*) media is excluded from identity & semantic search',
            text:
              'By design in Sentinel 3.0, Early Warning physical-event clips (pattern:* alerts and 30-day shadow/timeline pattern_event_clips) are blocked server-side (HTTP 403) from Face Search, multi-camera Re-Identification (ReID), and AI Video Search embedding so body-kinematic safety detection can never be repurposed for person tracking.',
          },
        ],
      },
      {
        id: 'no-result',
        title: 'When an expected event is absent',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Clear', description: 'Reset confidence and object-class filters.' },
              { title: 'Expand', description: 'Widen From/To dates and verify the tenant timezone.' },
              { title: 'Check', description: 'Confirm camera capture, GPU readiness, and active profile at that hour.' },
              { title: 'Explain', description: 'Check whether the event occurred during an Early Warning shadow pilot or expired past retention.' },
            ],
          },
        ],
      },
    ],
    related: ['alerts-and-evidence', 'ai-video-search', 'early-warning'],
  },
  {
    id: 'ai-video-search',
    category: 'monitor',
    title: 'AI Video Search',
    description:
      'Use natural-language visual similarity to explore indexed alert keyframes when the optional module is active, subject to pattern:* privacy exclusions.',
    readTime: 8,
    keywords: ['AI video search', 'natural language', 'CLIP', 'semantic search', 'optional', 'pattern exclusion'],
    availability: 'Optional GPU module',
    sections: [
      {
        id: 'how',
        title: 'How semantic search differs from Smart Search',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Smart Search',
                kicker: 'Structured fields',
                description: 'Matches exact stored columns such as class, camera, time, and detector confidence.',
                points: ['Deterministic filters', 'Queries alert metadata', 'Best when event class is known'],
              },
              {
                title: 'AI Video Search',
                kicker: 'Visual-language similarity',
                description: 'Ranks indexed alert keyframes by vector similarity to a plain-English scene description.',
                points: ['Flexible attribute queries', 'Requires optional embedding model', 'Excludes all pattern:* Early Warning media'],
              },
            ],
          },
          {
            type: 'paragraph',
            text:
              'Describe visible objects, colors, and locations—such as “person carrying a yellow box near the loading bay door.” Do not ask semantic search to judge personal identity, emotion, legal status, or motive.',
          },
        ],
      },
      {
        id: 'scores',
        title: 'Similarity scores and Early Warning exclusions',
        blocks: [
          {
            type: 'callout',
            tone: 'warning',
            title: 'Always verify the source clip',
            text:
              'A high similarity number only means the frame embedding lies close to your text prompt in vector space—it is not a calibrated probability and can return visually similar unrelated scenes.',
          },
          {
            type: 'bullets',
            items: [
              'All Early Warning clips (pattern:*) are excluded from keyframe indexing (POST /api/nl-search/index-alert returns HTTP 403) to preserve strict identity and search isolation.',
              'Try two or three short concrete descriptions rather than one complex sentence.',
              'Cross-check timestamps, camera views, and adjacent footage before drawing conclusions.',
              'If AI Video Search is absent from the sidebar, the optional module is not enabled on this appliance.',
            ],
          },
        ],
      },
      {
        id: 'edge-cost',
        title: 'Why this module is capability-gated',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Semantic search consumes extra GPU memory, embedding compute, and vector storage. Sentinel capability-gates it so multi-camera YOLO11, ByteTrack, Face Recognition, and Early Warning workloads keep predictable GPU headroom.',
          },
        ],
      },
    ],
    related: ['smart-search', 'early-warning', 'hardware-recommendation'],
  },
  {
    id: 'analytics',
    category: 'intelligence',
    title: 'Analytics & System Health',
    description:
      'Interpret occupancy, alert distributions, weekly traffic patterns, and live GPU/host resource gauges as operational decision support.',
    readTime: 9,
    keywords: ['analytics', 'charts', 'occupancy', 'severity', 'traffic heatmap', 'health', 'gpu'],
    sections: [
      {
        id: 'business-metrics',
        title: 'Operational metrics',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Currently Inside, Entered Today, and Exited Today aggregate line-crossing counts tracked by ByteTrack. Alert Summary and Severity Breakdown show which rules and stages fire most often so you can spot busy hours or noisy zones that need refinement.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Trend before total',
            text:
              'Consistent camera geometry makes day-over-day trend comparisons reliable even when absolute crowd counts carry small occlusion errors. Annotate any camera move, model tier change, or zone edit before comparing periods.',
          },
        ],
      },
      {
        id: 'weekly-pattern',
        title: 'Weekly traffic pattern',
        blocks: [
          {
            type: 'paragraph',
            text:
              'The day-and-hour matrix uses relative color intensity to reveal recurring peak periods within the displayed range. Intensities are normalized to the chart window rather than across separate sites.',
          },
        ],
      },
      {
        id: 'health',
        title: 'Resource and GPU thermal gauges',
        blocks: [
          {
            type: 'table',
            columns: ['Gauge', 'Sustained concern', 'Likely investigation'],
            rows: [
              ['CPU', 'Sustained high utilization', 'RTSP/H.264 decode load, live JPEG viewer fan-out, clip packaging, camera count'],
              ['Memory', 'Pressure near host or container ceiling', 'Jetson shared RAM/VRAM budget, concurrent streams, optional modules'],
              ['Disk', 'Capacity approaching warning threshold', 'Retention days, alert clip rate, S3 archive reclaim, physical storage size'],
              ['GPU temperature', 'Persistent thermal warning under normal load', 'Enclosure airflow, dust, ambient heat, Detail mode, dense pose/face bursts'],
              ['Thermal throttle / Safe mode', 'Protective throttling active', 'Early Warning pose bursts shed first (inactive_low_fps); inspect cooling and Readiness Center'],
            ],
          },
        ],
      },
      {
        id: 'export',
        title: 'Using exported analytics responsibly',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Treat exported charts and CSV summaries as bounded snapshots of Sentinel records. Document the date window, tenant timezone, active profiles, and any camera downtime alongside operational conclusions.',
          },
        ],
      },
    ],
    related: ['dashboard', 'heat-map', 'performance-storage-troubleshooting'],
  },
  {
    id: 'heat-map',
    category: 'intelligence',
    title: 'Spatial Heat Map',
    description:
      'Understand where tracked activity concentrates in a camera scene and how perspective, dwell, and camera movement affect interpretation.',
    readTime: 7,
    keywords: ['heat map', 'spatial', 'camera', 'density', 'traffic'],
    availability: 'Capability-gated',
    sections: [
      {
        id: 'reading',
        title: 'What the color field represents',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Select a camera to inspect accumulated spatial density from supported tracked detections. Warmer regions indicate more recorded presence or movement relative to cooler regions in the same view—not a thermal infrared sensor reading and not a count of unique individuals.',
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Perspective changes floor area',
            text:
              'A small cell near the top of an angled view can cover many square meters of floor, whereas a large foreground cell covers much less. Never equate equal pixel area with equal floor area.',
          },
        ],
      },
      {
        id: 'uses',
        title: 'Strong operational uses',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Spot recurring bottlenecks around entrances, aisles, counters, and service queues.',
              'Verify whether detection, dwell, or pattern_exclusion zones cover real movement paths.',
              'Compare floor-layout adjustments using an unchanged camera mount and equivalent hours.',
            ],
          },
        ],
      },
      {
        id: 'limits',
        title: 'Conditions that can distort the map',
        blocks: [
          {
            type: 'table',
            columns: ['Condition', 'Effect', 'Response'],
            rows: [
              ['Camera moved or zoomed', 'Old and new coordinates map to different floor locations.', 'Start a fresh comparison period and re-verify zones.'],
              ['Extended stationary dwell', 'One stationary person adds many observations to one cell.', 'Interpret as presence concentration rather than unique visitor count.'],
              ['Foreground occlusion', 'Blocked walkways appear cooler than actual foot traffic.', 'Improve mounting height or angle under site policy.'],
            ],
          },
        ],
      },
    ],
    related: ['analytics', 'zones', 'camera-commissioning'],
  },
];
