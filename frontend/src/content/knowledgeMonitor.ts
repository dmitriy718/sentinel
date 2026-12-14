import type { KnowledgeArticle } from './knowledgeBase';

export const monitorKnowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'dashboard',
    category: 'monitor',
    title: 'Dashboard Command Center',
    description:
      'Read the operating summary, camera preview, activity feed, and system health without mistaking a summary for a full investigation.',
    readTime: 8,
    keywords: ['dashboard', 'people inside', 'alerts today', 'cameras online', 'system health'],
    sections: [
      {
        id: 'summary-cards',
        title: 'What the summary cards mean',
        blocks: [
          {
            type: 'table',
            columns: ['Card', 'Meaning', 'Best follow-up'],
            rows: [
              ['People Inside', 'The current occupancy estimate from configured crossing logic.', 'Compare with Entered and Exited totals; investigate drift at the counting line.'],
              ['Alerts Today', 'Alerts created during the current local day, including the unreviewed count.', 'Open Alerts and work the unreviewed queue by severity.'],
              ['Cameras Online', 'Sources with current operating status compared with all configured cameras.', 'Commission an offline camera before trusting its absence of alerts.'],
              ['Parking Available', 'Open spaces when the parking capability is installed.', 'Open Parking for the per-space map and verification state.'],
              ['Exited Today', 'Departure count shown when parking is not the active dashboard capability.', 'Use Analytics to compare the wider traffic pattern.'],
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Counts are operational estimates',
            text:
              'Occlusion, camera angle, a poorly placed line, crowding, and missed detections can create drift. Use the count to support operations and trend analysis; validate it before using it for regulated occupancy or billing.',
          },
        ],
      },
      {
        id: 'camera-and-activity',
        title: 'Camera feeds and recent activity',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Dashboard previews answer “is something happening now?” They are intentionally compact. Select a camera to work in Live View, where you can expand it, inspect the active profile, and display zone overlays. Recent Activity provides a fast chronological pulse of new detections and operating events; the Alerts or Incidents page remains the correct place for review decisions.',
          },
          {
            type: 'flow',
            items: [
              { title: 'Notice', description: 'See a count change, activity item, or offline camera.' },
              { title: 'Open', description: 'Move to Live View, Alerts, or System according to the signal.' },
              { title: 'Verify', description: 'Check source health, scene context, evidence, and status.' },
              { title: 'Record', description: 'Mark the alert or manage a related incident.' },
            ],
          },
        ],
      },
      {
        id: 'health-panel',
        title: 'System health at a glance',
        blocks: [
          {
            type: 'paragraph',
            text:
              'CPU, memory, disk, temperature, uptime, and safe-mode signals help explain behavior. A brief spike can be normal during model loading, clip conversion, or report generation. Sustained high memory, repeated temperature warnings, a filling disk, or safe mode deserves investigation in Settings > System.',
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Green health is not the same as readiness',
            text:
              'A process can be alive while Redis, a verified model, camera capture, or storage is not ready. Use the Readiness Center for commissioning decisions.',
          },
        ],
      },
    ],
    related: ['live-view', 'alerts-and-evidence', 'readiness-center'],
  },
  {
    id: 'live-view',
    category: 'monitor',
    title: 'Live View, AI Vision Overlay & Profile Switching',
    description:
      'Monitor smooth live video with the AI Vision overlay, read what each mark means, expand a scene, and switch the active detection profile safely.',
    readTime: 12,
    keywords: [
      'live view', 'stream', 'expand', 'zone overlay', 'profile switch', 'retry', 'ai vision', 'overlay',
      'guard mode', 'analyst mode', 'cinematic mode', 'predicted box', 'ai paused', 'heading', 'heartbeat',
      'now watching', 'timeline', 'detector score',
    ],
    sections: [
      {
        id: 'grid',
        title: 'Grid and expanded views',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Live View arranges configured cameras according to screen size and camera count. Each tile displays the configured name, resolution, frame rate, stream state, and active profile when present. Expand a tile for a larger scene and use the camera strip to move between sources without returning to the grid.',
          },
          {
            type: 'bullets',
            items: [
              'Live means the browser is receiving video over a single-use live ticket and a secure WebSocket.',
              'Offline, Reconnecting or Live view unavailable means the live connection dropped; it reconnects on its own. If it stays offline, check commissioning rather than repeatedly refreshing.',
              'Viewer limit reached means this camera already has the maximum number of live viewers (four by default) or you have six live views open; close another view and it reconnects shortly.',
              'A camera can stream normally while alerts remain inactive because no profile or zone has been configured.',
              'Closing the browser view does not stop the inference service or disable the camera.',
            ],
          },
        ],
      },
      {
        id: 'ai-vision',
        title: 'Reading the AI Vision overlay',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Video plays at the camera’s own frame rate. The detector runs slower, so every mark on the overlay is tied to the exact frame it describes and is moved smoothly between detector passes. Every mark comes from a real model output; nothing is decoration.',
          },
          {
            type: 'table',
            columns: ['Mark', 'What it means'],
            rows: [
              ['Corner brackets with a label (PERSON #3)', 'An object the detector found and the tracker is following. The number is the track id; the same color is used for that track in the model trace.'],
              ['Dashed corners', 'Predicted position: the latest detector pass has not confirmed the object yet. The box disappears if no confirmation arrives within about 300 ms (longer when the detector is running slowly).'],
              ['Segmented bar (Analyst mode)', 'Detector score (uncalibrated). More lit segments mean a higher score; it is not a probability and is never shown as a percentage.'],
              ['Dwell time (0:14)', 'How long the object has been tracked.'],
              ['Fading trail', 'Where the object’s centre has been over the last three seconds.'],
              ['Small chevron labelled heading', 'The direction the object is currently moving, from its recent motion. It is not a prediction of what a person will do and is hidden in Guard mode.'],
              ['Soft outline that slowly brightens', 'An object the system is paying attention to, for example because it is inside a zone.'],
              ['Glowing zone with a dotted tether', 'A tracked object is inside that zone.'],
              ['Ring around the head and identity card', 'Face results at sites where face identity is enabled: Known or New for most users, names only for owners and administrators in Analyst mode. Cards show the match strength in words (strong, possible, weak), how many recent samples agree (2/3 agree), and “auto-enrolled · unverified” until a person is linked to a signed release.'],
              ['Red banner, outline or ring', 'An alert. Critical alerts in Analyst and Cinematic modes show one expanding ring and an edge pulse; Guard mode shows the banner and a steady red outline only. Repeated or flood-collapsed alerts never animate.'],
              ['AI PAUSED – video only', 'Video is still live but the detector has stopped reporting (for example during a restart or thermal pause). Marks stop moving and the overlay greys out until detections resume.'],
            ],
          },
          {
            type: 'table',
            columns: ['Mode', 'Use it for'],
            rows: [
              ['Guard (default)', 'Long shifts: boxes, zones, alerts and identity cards, with calm, steady visuals.'],
              ['Analyst (owners and administrators)', 'Investigating: adds trails, heading, detector scores, dwell and names where permitted.'],
              ['Cinematic', 'Wall displays: full motion with a darker vignette; never shows names or counts.'],
            ],
          },
          {
            type: 'bullets',
            items: [
              'The status chip shows video fps, AI fps, GPU time per pass, and how many objects are tracked. The heartbeat dot blinks once per detector pass.',
              'Use the Boxes, Trails, Faces, Zones and HUD switches to reduce clutter; your mode choice is saved for your account.',
              'If your device asks for reduced motion, Live View uses Guard mode with no animations.',
              'In the expanded view, the model trace lists what the models reported. Hover a line to highlight that object on the video, or hover an object to highlight its lines. “Now watching” summarizes the tracked objects, and the stage buttons filter the log.',
              'The strip under the video shows the last five minutes: people in view, with red ticks for alerts and pink ticks for new enrollments.',
            ],
          },
        ],
      },
      {
        id: 'overlays',
        title: 'Zone overlays are a visual verification tool',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Zones are hidden by default so the live scene stays clear. Select Zones to draw the active profile geometry over the feed. This does not change the stored geometry; it lets an operator confirm that a line still crosses the doorway or a polygon still covers the intended floor area after a camera has moved.',
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Recommission after physical movement',
            text:
              'Even a small change in aim, zoom, mounting height, or digital crop can invalidate a zone. Inspect overlays after maintenance, cleaning, impact, firmware changes, or camera replacement.',
          },
        ],
      },
      {
        id: 'switching',
        title: 'Switching the active profile',
        blocks: [
          {
            type: 'steps',
            items: [
              'Expand the camera whose behavior you want to change.',
              'Review the currently active profile badge and the schedule state.',
              'Choose another configured profile from the selector.',
              'Turn on Zones and confirm the newly active geometry.',
              'Create a controlled test event and check the resulting alert behavior.',
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'One active profile per camera',
            text:
              'A camera can retain multiple profiles, but only one is active at a time. Schedules and hotkeys can change that active profile later, so use clear names such as “Front Door — Business Hours” and “Front Door — Closed.”',
          },
        ],
      },
      {
        id: 'privacy',
        title: 'Secure streaming behavior',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Sentinel does not expose the clips directory as a public website. Live video uses a single-use ticket tied to one camera, and the live connection is re-checked every minute: signing out, a password change, or a role change closes it. Live frames are kept only in memory and are never written to disk. Do not copy a dashboard session to an untrusted computer, and sign out when a shared monitoring station is no longer supervised.',
          },
        ],
      },
    ],
    related: ['camera-commissioning', 'profiles-and-templates', 'zones'],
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
              'The Digest presents total and unreviewed alerts, active-camera context, severity distribution, alert-type distribution, and a notification preview. Regenerate after changing the time window. The preview is a concise communication aid; it does not replace evidence clips, incident notes, or the audit trail.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Zero can be meaningful—or incomplete',
            text:
              'No alerts can mean a quiet site, disabled profiles, an offline camera, a threshold that is too high, or a stopped pipeline. Pair a quiet digest with Camera Online and Readiness checks before concluding that nothing happened.',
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
              'Open the Alerts queue and resolve unexplained critical or high items.',
              'Create or update incidents for activity that requires continued investigation.',
              'Record any offline camera or readiness condition separately from security events.',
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
    title: 'Alerts, Review States & Evidence Integrity',
    description:
      'Filter detections, understand severity and confidence, make review decisions, and verify that a local clip is unchanged.',
    readTime: 11,
    keywords: ['alerts', 'severity', 'reviewed', 'false positive', 'evidence', 'sha-256', 'clip'],
    sections: [
      {
        id: 'triage',
        title: 'Triage the queue',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Alerts are machine-generated events that crossed the active rule and confidence threshold. Filter by severity and camera to reduce the queue, then select an alert to view the event type, camera, time, confidence, status, and clip when one was finalized.',
          },
          {
            type: 'table',
            columns: ['Severity', 'Typical posture', 'Operator response'],
            rows: [
              ['Critical', 'A configured class of urgent event', 'Review promptly; follow the approved emergency procedure rather than relying on the label alone.'],
              ['High', 'Significant configured security activity', 'Inspect context and escalate when site policy requires it.'],
              ['Medium', 'Notable activity requiring awareness', 'Review in normal queue order; notifications may be delayed for deduplication.'],
              ['Low / Info', 'Contextual or routine activity', 'Use for records and trends; normally not pushed in real time.'],
            ],
          },
        ],
      },
      {
        id: 'states',
        title: 'Review states preserve meaning',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'New',
                kicker: 'Unworked',
                description: 'No operator disposition has been recorded.',
                points: ['Prioritize by severity', 'Open the detail panel', 'Avoid assumptions from thumbnail alone'],
              },
              {
                title: 'Reviewed',
                kicker: 'Seen and assessed',
                description: 'An operator has completed the normal review.',
                points: ['Does not delete evidence', 'Does not necessarily mean harmless', 'Supports queue accountability'],
              },
              {
                title: 'False Positive',
                kicker: 'Rule did not match reality',
                description: 'The event should not have fired under the intended rule.',
                points: ['Useful tuning signal', 'Check zone and threshold', 'Do not use to hide inconvenient true events'],
              },
              {
                title: 'Escalated',
                kicker: 'Higher response',
                description: 'The event requires attention beyond ordinary review.',
                points: ['Follow site procedure', 'Link related work to an incident', 'Preserve notes outside the model score'],
              },
            ],
          },
        ],
      },
      {
        id: 'receipt',
        title: 'Evidence integrity receipt',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Finalize', description: 'Sentinel completes the local clip and records its SHA-256 digest.' },
              { title: 'Verify', description: 'The receipt action re-reads the bounded file and calculates the observed digest.' },
              { title: 'Compare', description: 'Matching digests mean the current bytes equal the bytes recorded at finalization.' },
              { title: 'Respond', description: 'A mismatch must be preserved, reported, and investigated without overwriting the file.' },
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Integrity is not legal certification',
            text:
              'A matching SHA-256 receipt demonstrates local byte consistency against Sentinel’s recorded digest. It does not by itself prove authorship, custody history, clock accuracy, admissibility, or compliance with a jurisdiction’s evidence rules.',
          },
        ],
      },
      {
        id: 'good-review',
        title: 'Review with context',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Watch the full available clip, not only the first frame or confidence score.',
              'Check reflections, screens, shadows, partial objects, uniforms, and environmental changes.',
              'Compare the zone overlay and active profile with the actual scene.',
              'Use an Incident when multiple alerts describe one real-world sequence.',
              'Do not identify a person or infer intent from a general object detector.',
            ],
          },
        ],
      },
    ],
    related: ['incidents', 'smart-search', 'notification-preferences'],
  },
  {
    id: 'incidents',
    category: 'monitor',
    title: 'Incident Timelines',
    description:
      'Organize related alerts into a durable investigation record and move it through open, investigating, and closed states.',
    readTime: 7,
    keywords: ['incident', 'timeline', 'open', 'investigating', 'closed', 'alerts'],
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
                description: 'A single configured detection event with time, camera, confidence, and optional evidence.',
                points: ['High volume', 'Model and rule driven', 'Reviewed individually'],
              },
              {
                title: 'Incident',
                kicker: 'Human case record',
                description: 'A named investigation that can group related alerts and preserve workflow status.',
                points: ['Lower volume', 'Operator curated', 'Tracks a real-world sequence'],
              },
            ],
          },
        ],
      },
      {
        id: 'workflow',
        title: 'Incident workflow',
        blocks: [
          {
            type: 'steps',
            items: [
              'Create a concise title that describes the situation, location, and date without asserting unverified intent.',
              'Add an optional description with known facts, unanswered questions, and the responsible team.',
              'Move the incident from Open to Investigating when active work begins.',
              'Review the alert timeline in chronological context and preserve relevant external notes under site policy.',
              'Close only when the required response and follow-up are complete; reopen if new facts arrive.',
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Severity follows the strongest linked alert',
            text:
              'An incident’s displayed severity is a prioritization aid derived from its alert set. It does not replace an operator’s assessment or the organization’s response classification.',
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
              'Separate direct observations from assumptions and reported information.',
              'Use exact camera names and timestamps where possible.',
              'Do not place passwords, camera credentials, access tokens, or unnecessary personal data in descriptions.',
              'A closed status means workflow completion, not deletion; retention and export policy still apply.',
            ],
          },
        ],
      },
    ],
    related: ['alerts-and-evidence', 'daily-digest', 'account-and-security'],
  },
  {
    id: 'smart-search',
    category: 'monitor',
    title: 'Smart Search',
    description:
      'Query recorded detections by object, camera, date, and minimum confidence, then inspect the matching media.',
    readTime: 8,
    keywords: ['smart search', 'object type', 'camera', 'date', 'confidence', 'results'],
    sections: [
      {
        id: 'filters',
        title: 'Build a precise search',
        blocks: [
          {
            type: 'table',
            columns: ['Filter', 'Use it when', 'Important limit'],
            rows: [
              ['Object type', 'You know the recorded detection class, such as person or vehicle.', 'It searches stored event labels, not arbitrary visual concepts.'],
              ['Camera', 'The location is known.', 'A removed camera can still appear in historical records by identifier.'],
              ['From / To', 'You have an event window.', 'Use the deployment’s configured timezone when translating witness times.'],
              ['Minimum confidence', 'You need a narrower or broader result set.', 'Higher values can hide real lower-confidence detections.'],
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Start broad, then narrow',
            text:
              'Begin with camera and a realistic time window. Add object and confidence filters only after checking whether the broad search returns the expected event. Over-filtering is a common reason a known event appears to be missing.',
          },
        ],
      },
      {
        id: 'results',
        title: 'Read the result grid',
        blocks: [
          {
            type: 'paragraph',
            text:
              'A result represents a stored alert record, not continuous video indexing. The card shows the detection label, camera context, time, confidence, and available thumbnail or clip. Select it to inspect media. If clip saving was disabled, storage retention expired, or finalization failed, metadata may exist without playable media.',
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
              { title: 'Clear', description: 'Remove confidence and object filters.' },
              { title: 'Expand', description: 'Widen the date window and verify timezone.' },
              { title: 'Check', description: 'Confirm camera capture and the active profile at that time.' },
              { title: 'Explain', description: 'Review retention, clip saving, model support, and occlusion.' },
            ],
          },
        ],
      },
    ],
    related: ['alerts-and-evidence', 'ai-video-search', 'camera-commissioning'],
  },
  {
    id: 'ai-video-search',
    category: 'monitor',
    title: 'AI Video Search',
    description:
      'Use natural-language similarity to explore indexed frames when the optional search model and memory budget are available.',
    readTime: 8,
    keywords: ['AI video search', 'natural language', 'CLIP', 'semantic search', 'optional'],
    availability: 'Optional module',
    sections: [
      {
        id: 'how',
        title: 'How semantic search differs',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Smart Search',
                kicker: 'Structured records',
                description: 'Matches exact stored fields such as class, camera, time, and confidence.',
                points: ['Predictable filters', 'Uses alert records', 'Best when you know the event type'],
              },
              {
                title: 'AI Video Search',
                kicker: 'Visual-language similarity',
                description: 'Ranks indexed frames by similarity to a plain-language description.',
                points: ['Flexible wording', 'Requires optional embeddings', 'Best for exploratory discovery'],
              },
            ],
          },
          {
            type: 'paragraph',
            text:
              'Enter a concise visual description, select a camera when known, and choose a time window. Useful prompts describe visible attributes and scene context—for example, “person carrying a red backpack near the entrance.” Avoid asking the system to infer motives, legal status, emotion, or identity from appearance.',
          },
        ],
      },
      {
        id: 'scores',
        title: 'Similarity is not a factual assertion',
        blocks: [
          {
            type: 'callout',
            tone: 'warning',
            title: 'Always inspect the source image',
            text:
              'A high similarity score means the frame embedding is close to the text embedding in the optional model’s representation. It is not a confidence probability and can rank visually related but incorrect scenes.',
          },
          {
            type: 'bullets',
            items: [
              'Try two or three plain descriptions instead of one long narrative.',
              'Use visible nouns, colors, approximate locations, and actions.',
              'Confirm results against timestamps, cameras, adjacent footage, and normal alert records.',
              'If the navigation link is absent, the optional model or capability is not ready on this appliance.',
            ],
          },
        ],
      },
      {
        id: 'edge-cost',
        title: 'Why this module is optional',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Natural-language search adds an embedding model, frame-index storage, and memory/compute demand. Sentinel capability-gates it so a small edge appliance is not silently burdened. Enabling it should follow a privacy review, a representative indexing benchmark, and a storage budget.',
          },
        ],
      },
    ],
    related: ['smart-search', 'models-and-sizes', 'hardware-recommendation'],
  },
  {
    id: 'analytics',
    category: 'intelligence',
    title: 'Analytics & System Health',
    description:
      'Interpret occupancy, alert distributions, weekly traffic patterns, and live resource gauges as decision support.',
    readTime: 9,
    keywords: ['analytics', 'charts', 'occupancy', 'severity', 'traffic heatmap', 'health'],
    sections: [
      {
        id: 'business-metrics',
        title: 'Operational metrics',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Currently Inside, Entered Today, and Exited Today come from configured counting events. Alert Summary shows recent alert types, while Severity Breakdown shows the mix of urgency labels. Use these views to ask better questions—when does traffic peak, which rule produces noise, and which location needs attention—rather than treating every chart as a certified measurement.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Trend before total',
            text:
              'A stable counting setup can be valuable for comparing days even when the absolute occupancy has some error. Document camera or zone changes because they can create an artificial trend break.',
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
              'The day-and-hour grid uses color intensity to show relative activity. Darker or brighter cells help locate recurring busy periods. A cell’s intensity is meaningful inside the displayed data range; it does not automatically compare to another site, camera configuration, or month with different operating conditions.',
          },
        ],
      },
      {
        id: 'health',
        title: 'Resource gauges',
        blocks: [
          {
            type: 'table',
            columns: ['Gauge', 'Sustained concern', 'Likely investigation'],
            rows: [
              ['CPU', 'Repeated high utilization with lag', 'Decode load, CPU inference, clip conversion, camera count'],
              ['Memory', 'Pressure near the protective threshold', 'Model size, concurrent streams, optional modules, leak or backlog'],
              ['Disk', 'Capacity rising toward the warning range', 'Retention, clip rate, evidence size, exports, approved storage expansion'],
              ['GPU / CPU temperature', 'High readings that persist under normal workload', 'Cooling, dust, power mode, ambient temperature, model/camera load'],
              ['Safe mode', 'Protection remains active', 'Readiness actions, host pressure, and watchdog logs'],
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
              'When export is available, treat it as a bounded snapshot of Sentinel’s records. Record the date range, timezone, camera/profile changes, and known outages alongside any management conclusion. A polished chart cannot correct incomplete capture or an unsuitable zone.',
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
      'Understand where tracked activity concentrates in a camera scene and how normalization, perspective, and time range affect interpretation.',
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
              'Select a camera to view the accumulated spatial distribution of supported tracked activity. Hotter cells contain more recorded presence or movement relative to cooler cells in the same map. This is a visualization of model/tracker observations, not a thermal camera image and not a count of unique people.',
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Perspective changes area meaning',
            text:
              'A small distant region can represent a large real-world floor area, while a large foreground region may represent only a few feet. Do not compare equal-sized image cells as equal square footage without camera calibration.',
          },
        ],
      },
      {
        id: 'uses',
        title: 'Strong business uses',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Identify recurring congestion near entrances, displays, counters, or aisles.',
              'Compare layout changes using the same camera position and a comparable time window.',
              'Place staff or signage based on observed patterns, then measure the result.',
              'Check whether a detection zone covers actual traffic rather than unused floor space.',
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
              ['Camera moved or zoomed', 'Old and new coordinates no longer represent the same floor points.', 'Begin a new comparison period and recommission zones.'],
              ['Long dwell time', 'One person may contribute many observations in one area.', 'Interpret as occupancy concentration, not unique visits.'],
              ['Occlusion', 'Crowded or hidden paths can appear cooler than reality.', 'Improve angle or add a complementary camera under policy.'],
              ['Model/profile change', 'Detection sensitivity changes the input population.', 'Annotate the change before comparing periods.'],
            ],
          },
        ],
      },
    ],
    related: ['analytics', 'zones', 'camera-commissioning'],
  },
];
