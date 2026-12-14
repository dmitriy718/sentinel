import type { KnowledgeArticle } from './knowledgeBase';

export const configureKnowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'camera-commissioning',
    category: 'configure',
    title: 'Cameras: Scan, Add & Commission',
    description:
      'Connect laptop, USB, CSI, or approved RTSP cameras and prove that the complete capture path is ready.',
    readTime: 12,
    keywords: ['camera', 'scan', 'USB', 'webcam', 'RTSP', 'CSI', 'commissioning', 'heartbeat'],
    sections: [
      {
        id: 'scan',
        title: 'Scan for a local camera',
        blocks: [
          {
            type: 'steps',
            items: [
              'Close Camera, Teams, Zoom, OBS, browser calls, and other applications that may own the webcam.',
              'Open Settings > Cameras and choose Scan for cameras.',
              'Allow the bounded probe to test native Windows DirectShow or Linux V4L2 devices.',
              'Review the reported camera name, source identifier, resolution, and frame rate.',
              'Choose Add on the intended color camera; do not assume a Windows Hello infrared sensor is a normal webcam.',
              'Keep the commissioning card open until every required check has a clear result.',
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Why scanning is deliberate',
            text:
              'Operating systems can expose several logical devices for one laptop: a color sensor, infrared sensor, virtual phone camera, or software camera. Sentinel tests candidates and returns usable details instead of requiring a customer to guess a device index.',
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
              ['USB', '0 or /dev/video0', 'Integrated or attached local color cameras.'],
              ['CSI', 'A deployment-approved pipeline/source', 'Jetson camera modules exposed through the configured capture stack.'],
              ['RTSP', 'rtsp://camera-host/path', 'Network cameras reachable under the site network policy.'],
            ],
          },
          {
            type: 'paragraph',
            text:
              'Give every source a location-based name that remains useful after hardware replacement, such as “North Entrance — Interior.” RTSP credentials are encrypted at rest and redacted in normal responses, but the network address is still untrusted input: Sentinel applies destination policy and does not treat any camera URL as automatically safe.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Do not reuse camera administrator credentials',
            text:
              'Create a least-privilege, read-only streaming account on each network camera when supported. Keep camera management interfaces on an approved network segment and never expose an RTSP or Sentinel API port directly to the public Internet.',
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
              { title: 'Capture', description: 'Inference owns the camera and publishes a current heartbeat.' },
              { title: 'Live frame', description: 'A recent image reached the browser-facing frame path.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'The API does not reopen a commissioned camera just to test it. Inference remains the single camera owner, avoiding contention with Windows and V4L2. A working preview without a current capture heartbeat is not a complete pass; follow the specific action shown by the failed check.',
          },
        ],
      },
      {
        id: 'lifecycle',
        title: 'Enable, configure, and remove carefully',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Configure profiles and zones after capture is commissioned, not before.',
              'An enabled camera is eligible to run; online confirms current operation.',
              'Use Manage Profiles to retain different behaviors for business hours and closed hours.',
              'Deleting a camera is a consequential action. Historical alerts preserve their meaning, but live capture and configuration stop.',
              'After replacing hardware, scan and recommission even if the location name stays the same.',
            ],
          },
        ],
      },
    ],
    related: ['camera-troubleshooting', 'profiles-and-templates', 'live-view'],
  },
  {
    id: 'profiles-and-templates',
    category: 'configure',
    title: 'Detection Profiles & Template Catalog',
    description:
      'Choose what a camera should watch for, understand all eleven templates, and keep specialist claims honest.',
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
              'A profile combines a named business purpose with the zone types and behavior required for that purpose. Cameras can retain several profiles, but only one is active at a time. This keeps geometry and rules understandable: a front entrance can use one profile while open and another after closing.',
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
              ['Foot Traffic', 'Count directional crossings at an entrance or passage.', 'General person detector and line logic'],
              ['Restricted Area', 'Alert when a supported object enters a protected region.', 'General detector and zone logic'],
              ['Property Boundary', 'Monitor a perimeter or defined outside edge.', 'General person/vehicle detector and zone logic'],
              ['Merchandise Watch', 'Measure meaningful dwell or loiter behavior around selected merchandise.', 'Specialist temporal module'],
              ['Parking', 'Track individual space occupancy and verification state.', 'Specialist parking workflow'],
              ['Anti-Theft', 'Model checkout and exit relationships.', 'Specialist checkout-loss workflow'],
              ['Weapons Scan', 'Detect policy-defined weapon classes.', 'Dedicated validated weapon model'],
              ['Queue Monitor', 'Estimate queue length and wait behavior.', 'Specialist queue analytics'],
              ['Smoke & Fire', 'Detect validated smoke or flame conditions.', 'Dedicated fire/smoke model'],
              ['License Plate Reader', 'Locate, read, normalize, and match plates.', 'ALPR pipeline and policy'],
              ['Face Recognition', 'Compare face embeddings with an approved gallery.', 'Biometric model and policy'],
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Visible is not the same as enabled',
            text:
              'Sentinel intentionally shows unavailable templates in a greyed, struck-through state with an exact reason. The API also blocks creation. This communicates product range without pretending that an RTX GPU or a larger general detector supplies a missing specialist pipeline.',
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
              'Write the business question in one sentence: what visible event should prompt what response?',
              'Confirm the needed template is Ready rather than Module Required or Hardware Limited.',
              'Choose a camera angle that makes the relevant object and boundary visible.',
              'Draw only the required lines or areas and name them for their real location.',
              'Activate, display the overlay, and run controlled positive and negative tests.',
              'Record the threshold, model, scene conditions, and date of commissioning.',
            ],
          },
        ],
      },
      {
        id: 'management',
        title: 'Manage retained profiles',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Manage Profiles lists the camera’s configurations, identifies the active one, and supports switching, editing zones, toggling, and deletion subject to authorization. Clear names matter because Live View, schedules, and hotkeys all refer to these profiles.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Deletion is not a tuning shortcut',
            text:
              'Deactivate or switch away from a profile when evaluating another setup. Delete only when the configuration is no longer needed and the organization’s change process allows it.',
          },
        ],
      },
    ],
    related: ['zones', 'schedules', 'status-language'],
  },
  {
    id: 'zones',
    category: 'configure',
    title: 'Lines, Rectangles & Polygon Zones',
    description:
      'Translate a real business boundary into image geometry that remains understandable and testable.',
    readTime: 10,
    keywords: ['zone', 'line', 'rectangle', 'polygon', 'drawing', 'geometry', 'overlay'],
    sections: [
      {
        id: 'tools',
        title: 'Choose geometry by question',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Line',
                kicker: 'Crossing event',
                description: 'Use when direction through a narrow passage matters.',
                points: ['Doorways and gates', 'Entry/exit counting', 'Avoid broad open areas'],
              },
              {
                title: 'Rectangle',
                kicker: 'Simple area',
                description: 'Use for a regular region that can be described with two corners.',
                points: ['Fast to set up', 'Easy to audit', 'May include unwanted background'],
              },
              {
                title: 'Polygon',
                kicker: 'Precise area',
                description: 'Use advanced mode for an irregular floor, boundary, or exclusion area.',
                points: ['Follows perspective', 'Excludes irrelevant regions', 'More points mean more maintenance'],
              },
            ],
          },
        ],
      },
      {
        id: 'drawing',
        title: 'Three-step setup',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Template', description: 'Select a Ready business workflow.' },
              { title: 'Draw', description: 'Create the required number and type of zones over the current preview.' },
              { title: 'Review', description: 'Rename each zone, confirm its type and points, then activate the profile.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'The Continue action remains disabled until the template’s minimum geometry is present. The review step is your chance to replace generic names with durable descriptions such as “Stockroom Door Line” or “West Fence Interior.” Activation persists the profile and zone set together.',
          },
        ],
      },
      {
        id: 'placement',
        title: 'Placement principles',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Draw on the floor or crossing plane where an object’s tracked position will pass—not around a person in one sample frame.',
              'Keep zones away from moving trees, displays, mirrors, public roads, and irrelevant entrances when possible.',
              'For lines, leave enough visible approach on both sides for stable tracking and direction.',
              'For polygons, use the fewest points that accurately follow the intended region.',
              'Test edge cases at the boundary, not only obvious events in the center.',
            ],
          },
        ],
      },
      {
        id: 'revalidation',
        title: 'When to revalidate',
        blocks: [
          {
            type: 'table',
            columns: ['Change', 'Why it matters', 'Action'],
            rows: [
              ['Camera moved, zoomed, or replaced', 'Stored normalized points map to a different scene.', 'Edit or redraw and recommission.'],
              ['Layout changed', 'Shelves, ropes, desks, or gates change the meaningful area.', 'Update geometry and test both event/no-event paths.'],
              ['Model or input size changed', 'Detection and tracking behavior can shift.', 'Run the commissioning test set again.'],
              ['Season or lighting changed', 'Glare, shadows, coats, weather, or darkness can alter detection.', 'Test representative footage and tune carefully.'],
            ],
          },
        ],
      },
    ],
    related: ['profiles-and-templates', 'live-view', 'schedules'],
  },
  {
    id: 'schedules',
    category: 'configure',
    title: 'Scheduled Profile Changes',
    description:
      'Activate the right camera behavior by local day and time without creating gaps or ambiguous overlaps.',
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
              'A schedule connects one camera profile to selected days and a start/end time. It is useful when business-hours monitoring differs from closed-hours monitoring. The schedule acts on the configured IANA timezone in Settings > System, not on an operator’s browser clock.',
          },
          {
            type: 'flow',
            items: [
              { title: 'Camera', description: 'Choose the physical view whose assignment changes.' },
              { title: 'Profile', description: 'Choose an already commissioned profile for that camera.' },
              { title: 'Window', description: 'Set local start and end times plus applicable days.' },
              { title: 'Enable', description: 'Activate the rule and verify its next real transition.' },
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
              'Use names that include operating intent, such as “Lobby — Open” and “Lobby — Closed.”',
              'Confirm timezone and daylight-saving behavior for the site before relying on schedules.',
              'Avoid overlapping rules for the same camera unless the intended winner is documented and tested.',
              'Handle overnight windows deliberately; test a transition that crosses midnight.',
              'Keep a safe default active for periods no schedule covers.',
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'A schedule cannot fix an unready profile',
            text:
              'The target profile still needs a verified model, valid zones, and a healthy camera. Scheduling only changes which retained profile is active.',
          },
        ],
      },
      {
        id: 'maintenance',
        title: 'Operational maintenance',
        blocks: [
          {
            type: 'steps',
            items: [
              'Review rules before holidays, seasonal hours, and timezone changes.',
              'Disable rather than delete a rule during a temporary trial so it can be audited and restored.',
              'After editing a profile, verify every schedule and hotkey that references it.',
              'Confirm the active profile in Live View after the first scheduled transition.',
            ],
          },
        ],
      },
    ],
    related: ['profiles-and-templates', 'hotkeys', 'settings-map'],
  },
  {
    id: 'hotkeys',
    category: 'configure',
    title: 'Hotkey Profiles',
    description:
      'Bind a deliberate keyboard combination to a camera profile for fast, local operating changes.',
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
              'A hotkey can activate a selected profile on a selected camera without navigating through several pages. This is useful for staffed environments with repeatable operating states—for example, changing a loading-bay camera when a delivery begins.',
          },
        ],
      },
      {
        id: 'create',
        title: 'Create a binding',
        blocks: [
          {
            type: 'steps',
            items: [
              'Choose New Hotkey and enter a name that describes the resulting state.',
              'Record or select a key combination that does not conflict with browser, operating-system, or assistive-technology shortcuts.',
              'Choose the camera, then choose one of that camera’s commissioned profiles.',
              'Save the binding and test it while Live View shows the active profile badge.',
              'Keep the on-screen activation toast visible long enough to confirm the change.',
            ],
          },
        ],
      },
      {
        id: 'safety',
        title: 'Avoid surprise changes',
        blocks: [
          {
            type: 'callout',
            tone: 'warning',
            title: 'Hotkeys are not emergency controls',
            text:
              'Browser focus, keyboard layout, operating-system interception, and user permissions can prevent a shortcut. Do not use a hotkey as the only means to perform a life-safety or legally required action.',
          },
          {
            type: 'bullets',
            items: [
              'Document bindings at the monitoring station.',
              'Disable unused bindings and delete retired ones.',
              'Review conflicts after browser or operating-system updates.',
              'Remember that schedules may later activate another profile.',
            ],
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
      'Read per-space occupancy and verification state when the specialist parking workflow is installed.',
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
              ['Total Spots', 'Configured spaces in the active parking layout.', 'A layout change requires geometry review.'],
              ['Occupied', 'Spaces currently classified as containing a vehicle.', 'Obstruction and large vehicles can affect adjacent spaces.'],
              ['Available', 'Configured spaces not currently classified as occupied.', 'Not a guarantee that a space is legally usable or accessible.'],
              ['Verified', 'Spaces whose current state passed the module’s verification criteria.', 'Unverified should be treated as uncertain, not forced into available/occupied.'],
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
              'Use a stable elevated view with each bay visible across expected vehicle sizes.',
              'Draw individual space polygons that follow the pavement, not the outline of one parked car.',
              'Test empty, compact, large, partially parked, shadowed, wet, snowy, and nighttime conditions.',
              'Preserve an uncertain or unverified state rather than presenting a false certainty.',
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Availability in the app',
            text:
              'Parking navigation and setup are capability-gated. A greyed template marked Module Required means the current general detector and hardware alone do not provide the specialist occupancy workflow.',
          },
        ],
      },
      {
        id: 'business-use',
        title: 'Business interpretation',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Use aggregate availability and occupancy trends for staffing, customer guidance, and facility planning after site validation. Do not use a camera-only space state to issue penalties, guarantee ADA access, or direct emergency response without the required human and policy controls.',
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
      'Search recent reads, manage a vehicle-of-interest list, and understand why a plate match needs human confirmation.',
    readTime: 10,
    keywords: ['ALPR', 'license plate', 'vehicle of interest', 'VOI', 'plate read'],
    availability: 'Specialist module and policy',
    sections: [
      {
        id: 'pipeline',
        title: 'ALPR is more than object detection',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Locate', description: 'Find a plate region under the scene’s angle and lighting.' },
              { title: 'Read', description: 'Recognize characters with a dedicated OCR pipeline.' },
              { title: 'Normalize', description: 'Apply jurisdiction-aware formatting and comparison rules.' },
              { title: 'Review', description: 'Present the image, text, time, camera, and any list match to a person.' },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'A general vehicle detector cannot read plates',
            text:
              'YOLO11 Extra Large may detect a supported vehicle class more accurately, but it does not supply plate OCR, jurisdiction rules, or vehicle-of-interest policy. The License Plate Reader template remains Module Required until the dedicated pipeline is present.',
          },
        ],
      },
      {
        id: 'page',
        title: 'What the page provides',
        blocks: [
          {
            type: 'paragraph',
            text:
              'The License Plates page summarizes reads today, unique plates, weekly volume, and vehicle-of-interest matches. Search narrows recent reads by plate text. The Vehicles of Interest panel lets an authorized user add a plate and label or remove it under site policy.',
          },
          {
            type: 'bullets',
            items: [
              'Normalize and visually compare the plate image before acting on a text match.',
              'Use labels that state the approved business reason, not unverified accusations.',
              'Remove entries when the purpose expires and follow local retention requirements.',
              'Treat partial plates, glare, dirt, temporary tags, decorative characters, and look-alike glyphs as common error sources.',
            ],
          },
        ],
      },
      {
        id: 'privacy',
        title: 'Privacy and response',
        blocks: [
          {
            type: 'callout',
            tone: 'security',
            title: 'Policy comes before activation',
            text:
              'Plate records can be personal or regulated data. Define purpose, authorized users, notice, retention, sharing, match review, and correction procedures before enabling ALPR. A list match should begin verification, not trigger an automatic accusation.',
          },
        ],
      },
    ],
    related: ['status-language', 'alerts-and-evidence', 'account-and-security'],
  },
  {
    id: 'face-recognition',
    category: 'intelligence',
    title: 'People: Face Recognition, Releases & Identities',
    description:
      'Understand onboarding, signed releases, provisional identities, sightings, and the controls required for biometric use.',
    readTime: 12,
    keywords: ['face recognition', 'people', 'biometric', 'release', 'roster', 'provisional', 'identities', 'sightings'],
    availability: 'Specialist biometric module and policy',
    sections: [
      {
        id: 'function',
        title: 'Detection, embedding, and matching are separate',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Detect face', description: 'Locate a usable face region in a frame.' },
              { title: 'Encode', description: 'A specialist model converts it to a biometric embedding.' },
              { title: 'Compare', description: 'The embedding is measured against an approved local gallery.' },
              { title: 'Review', description: 'A person confirms context and follows the authorized procedure.' },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'A person detector is not face recognition',
            text:
              'General object detection only identifies the possible presence of a person. Model size and GPU power do not provide identity matching. Sentinel keeps Face Recognition unavailable until its dedicated model and explicit policy gate are satisfied.',
          },
        ],
      },
      {
        id: 'registration',
        title: 'Onboard, record releases, and manage identities',
        blocks: [
          {
            type: 'paragraph',
            text:
              'The People page (owners and admins) walks through onboarding: an owner sets the site location, acknowledges the biometric policy, and classifies who each camera sees. Turning recognition off or narrowing a camera applies at once; turning it on, widening an audience, or enabling automatic enrollment needs a second approval—another owner, or for a single owner an admin or a re-confirmation after 24 hours.',
          },
          {
            type: 'bullets',
            items: [
              'Add each signed release to the roster. Your browser computes the document’s SHA-256 fingerprint; the file itself is not uploaded.',
              'Automatically enrolled people appear as “auto-enrolled · unverified”, cannot be named, and are erased after 7 days unless linked to a signed release.',
              'Revoking a release erases every identity linked to it. Erasing an identity can keep a nameless, encrypted do-not-re-enroll template only when a release covers it.',
              'Sightings—where and when someone was seen—are visible to owners only, and every view is audited. Viewers see readiness status only.',
              'Face recognition is for site security only—never for productivity, attendance or behavior scoring.',
            ],
          },
        ],
      },
      {
        id: 'limits',
        title: 'Accuracy and fairness limits',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Pose, lighting, age, camera quality, masks, glasses, motion blur, distance, demographic performance differences, and gallery quality can affect results. A match score is not proof of identity. Establish independent verification and an appeal/correction path, especially for access, employment, or security decisions.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Biometric deployment requires governance',
            text:
              'Before activation, obtain legal and privacy review for the jurisdiction and use case. Define consent or other authority, notice, access, encryption, retention, deletion, incident response, and prohibited uses. Sentinel capability gating is not a substitute for that governance.',
          },
        ],
      },
    ],
    related: ['account-and-security', 'status-language', 'models-and-sizes'],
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
              'Enter the site’s real costs and expected impact rather than a generic sales scenario. The output estimates payback months, annual savings, and three-year savings from the entered values. It does not inspect accounting systems, prove causation, or guarantee that a proposed detection workflow will deliver the assumed improvement.',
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
              'Use a documented baseline period for labor, loss, downtime, or other selected inputs.',
              'Separate costs Sentinel can plausibly influence from unrelated operating costs.',
              'Use a conservative impact range and include hardware, installation, support, training, and maintenance.',
              'Calculate low, expected, and high scenarios rather than reporting one precise number.',
              'After deployment, compare equivalent periods and document changes in cameras, hours, staffing, and site conditions.',
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Decision aid, not financial advice',
            text:
              'The ROI view supports planning conversations. Finance and operations owners should validate assumptions and decide which benefits are measurable and attributable.',
          },
        ],
      },
      {
        id: 'communicate',
        title: 'Communicate the result honestly',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Name the period, currency, site, and assumption source.',
              'Show the scenario range and major sensitivity drivers.',
              'Do not present estimated loss prevention as recovered cash.',
              'Revisit the model after actual operating data becomes available.',
            ],
          },
        ],
      },
    ],
    related: ['analytics', 'sentinel-overview', 'hardware-recommendation'],
  },
];
