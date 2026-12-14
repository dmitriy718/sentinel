import type { KnowledgeArticle } from './knowledgeBase';

export const administrationKnowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'settings-map',
    category: 'administration',
    title: 'Settings: Complete Control Map',
    description:
      'Understand every Settings tab, which changes are tenant-scoped or appliance-wide, and when a restart or recommission is required.',
    readTime: 10,
    keywords: ['settings', 'cameras', 'channels', 'alerts', 'system', 'security', 'account'],
    sections: [
      {
        id: 'tabs',
        title: 'Six settings areas',
        blocks: [
          {
            type: 'table',
            columns: ['Tab', 'Controls', 'Scope'],
            rows: [
              ['Cameras', 'Scan, manual add, camera list, setup, profile management, deletion, commissioning', 'Tenant cameras; capture runs on the appliance'],
              ['Channels', 'Email, Telegram, SMS, WhatsApp credentials, enable state, alert budget, test delivery', 'Current user’s destinations and secrets'],
              ['Alerts', 'Severity, camera, system, storage, temperature, and account-event preferences', 'Current user’s notification choices'],
              ['System', 'Readiness, reports, hardware-aware AI, pipeline toggles, detector settings, retention, quota, timezone', 'Mixed: tenant retention/timezone plus platform-admin appliance controls'],
              ['Security', 'Current password, new password, confirmation, policy feedback', 'Current authenticated account'],
              ['Account', 'Business, tier, quota, email, role, support, version, detected hardware', 'Read-only identity and deployment information'],
            ],
          },
        ],
      },
      {
        id: 'save',
        title: 'Save behavior and change discipline',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Save actions are explicit. Notification channels and notification types have separate save buttons. System tenant settings and appliance inference settings are applied through separate protected API operations even though the dashboard presents one coordinated action. Model and precision changes require a verified compatible artifact and a clean inference restart. Sentinel compares each editable subsection with its last saved baseline and locks section navigation whenever they differ.',
          },
          {
            type: 'flow',
            title: 'Protected settings change',
            items: [
              { title: 'Edit', description: 'Sentinel detects a real difference from the saved subsection—not merely that a field received focus.' },
              { title: 'Protected', description: 'The banner appears; other Settings tabs, dashboard links, and browser unload are guarded.' },
              { title: 'Resolve', description: 'Save successfully, or deliberately discard and reload the authoritative values.' },
              { title: 'Continue', description: 'The lock clears and normal section navigation resumes.' },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'A failed save does not clear the guard',
            text:
              'Read the error, correct the value or connection, and save again. If the change is no longer wanted, use Discard changes. Sentinel does not treat a failed API request as saved and does not silently abandon the edited form.',
          },
          {
            type: 'steps',
            items: [
              'Record the current value and the business reason before a consequential change.',
              'Change one tuning dimension at a time when practical.',
              'Read the success or error toast; do not assume a selection was applied.',
              'Refresh readiness and wait for camera heartbeat/live frame after an inference restart.',
              'Run a controlled event and record the result.',
            ],
          },
        ],
      },
      {
        id: 'permissions',
        title: 'Why a control may be read-only',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Tenant viewers cannot perform write operations.',
              'Appliance-wide detector settings and model installation require platform-administrator authority.',
              'Storage quota, subscription, and protected account data are deployment-managed.',
              'A capability can remain unavailable until its model, module, license, hardware, or policy is ready.',
              'The API enforces these boundaries even if a browser interface is modified.',
            ],
          },
        ],
      },
    ],
    related: ['readiness-center', 'notification-channels', 'account-and-security'],
  },
  {
    id: 'notification-channels',
    category: 'administration',
    title: 'Notification Channels',
    description:
      'Configure destinations, protect provider credentials, test delivery, and control channel-specific alert volume.',
    readTime: 11,
    keywords: ['notification', 'email', 'SMTP', 'Telegram', 'SMS', 'Twilio', 'WhatsApp', 'budget'],
    sections: [
      {
        id: 'channels',
        title: 'Supported dashboard channels',
        blocks: [
          {
            type: 'table',
            columns: ['Channel', 'Required context', 'Best use'],
            rows: [
              ['Email (SMTP)', 'Recipient, SMTP host/port/user/password', 'Detailed, auditable messages and thumbnails where provider policy permits'],
              ['Telegram', 'Bot token and target chat ID', 'Fast team delivery to an approved bot/chat'],
              ['SMS (Twilio)', 'Account SID, auth token, from/to numbers', 'Short urgent messages when data service may be unreliable'],
              ['WhatsApp (Twilio)', 'Account SID, auth token, approved from/to numbers', 'Approved business messaging workflow'],
            ],
          },
          {
            type: 'paragraph',
            text:
              'Expand one channel, enable it, enter its required fields, set a noncritical hourly alert budget, and save all changes. Then send a test. A successful test proves that one test request reached the provider; it does not prove every future alert will deliver during an outage or provider restriction.',
          },
        ],
      },
      {
        id: 'security',
        title: 'Credential handling',
        blocks: [
          {
            type: 'callout',
            tone: 'security',
            title: 'Use dedicated provider credentials',
            text:
              'Create least-privilege application credentials for Sentinel. Provider secrets are encrypted at rest and masked in dashboard responses, but they remain powerful external credentials. Rotate them after suspected exposure and never paste them into support screenshots or incident notes.',
          },
          {
            type: 'bullets',
            items: [
              'Use an app password or dedicated SMTP account instead of a personal mailbox password.',
              'Restrict Telegram bots and chats to the intended recipients.',
              'Use Twilio messaging services and geographic permissions appropriate to the deployment.',
              'Confirm that transmitted thumbnails or messages comply with privacy and retention policy.',
              'Disable the channel before revoking credentials to avoid noisy retry failures.',
            ],
          },
        ],
      },
      {
        id: 'delivery',
        title: 'Budgets, deduplication, and retries',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Event', description: 'A configured detection becomes an alert.' },
              { title: 'Preference', description: 'Severity/type and enabled-channel choices are evaluated.' },
              { title: 'Budget', description: 'Noncritical channel volume is checked; critical bypasses the hourly budget.' },
              { title: 'Outbox', description: 'Delivery work is persisted and retried with bounded backoff.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'Critical and high alerts are eligible for immediate routing. Medium alerts are delayed by 30 seconds to reduce rapid duplicate bursts. Low and informational alerts remain available in the dashboard rather than being routed in real time. SMS also has a five-minute cooldown per user and alert type. Provider failures are retried through durable scheduled work instead of blocking alert ingestion.',
          },
        ],
      },
      {
        id: 'test',
        title: 'Interpreting a channel test',
        blocks: [
          {
            type: 'table',
            columns: ['Result', 'What to check next'],
            rows: [
              ['Success', 'Verify the expected recipient, sender identity, formatting, and provider logs.'],
              ['Authentication failure', 'Re-enter dedicated credentials and confirm provider-side app access.'],
              ['Accepted but not received', 'Check spam, bot initiation, template approval, number formatting, and provider delivery logs.'],
              ['Timeout or network error', 'Check outbound map, DNS, firewall/VPN policy, provider reachability, and retry state.'],
            ],
          },
        ],
      },
    ],
    related: ['notification-preferences', 'storage-continuity', 'notifications-browser-troubleshooting'],
  },
  {
    id: 'notification-preferences',
    category: 'administration',
    title: 'Alert & Account Notification Preferences',
    description:
      'Choose which event categories should reach you without disabling the channel needed for urgent response.',
    readTime: 8,
    keywords: ['preferences', 'critical', 'high', 'medium', 'camera offline', 'disk', 'password'],
    sections: [
      {
        id: 'two-layers',
        title: 'Channel and event preferences are two layers',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Channels tab',
                kicker: 'Where',
                description: 'Defines enabled providers, destinations, secrets, and hourly budgets.',
                points: ['Email / Telegram / SMS / WhatsApp', 'Provider test', 'Per-channel volume ceiling'],
              },
              {
                title: 'Alerts tab',
                kicker: 'What',
                description: 'Defines the severity and operational event categories you want.',
                points: ['Security severity', 'Camera/system/storage/temperature', 'Account and settings activity'],
              },
            ],
          },
          {
            type: 'paragraph',
            text:
              'A notification is delivered only when its event category and an appropriate configured channel are enabled and the routing rules allow it. Saving a preference does not configure missing provider credentials.',
          },
        ],
      },
      {
        id: 'categories',
        title: 'Preference categories',
        blocks: [
          {
            type: 'table',
            columns: ['Group', 'Available choices', 'Recommended posture'],
            rows: [
              ['Security Alerts', 'Critical, high, medium, low, info', 'Keep urgent categories enabled; add lower levels only when the team can handle the volume.'],
              ['System Events', 'Camera online/offline, errors, warnings, low disk, high GPU temperature', 'Keep offline, errors, disk, and temperature enabled for responsible operators.'],
              ['Account Events', 'Password changed, settings changed, login from new IP', 'Keep enabled for account owners and security administrators.'],
            ],
          },
        ],
      },
      {
        id: 'fatigue',
        title: 'Reduce fatigue without creating blindness',
        blocks: [
          {
            type: 'steps',
            items: [
              'Fix noisy camera angles, zones, or unsupported workflows before suppressing messages.',
              'Review false-positive patterns and adjust confidence in controlled increments.',
              'Keep critical routing intact and lower noncritical channel budgets.',
              'Route routine information to a lower-interruption channel.',
              'Review notification volume and missed-event feedback after each change.',
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Preferences do not change detection',
            text:
              'Turning a notification category off does not stop alerts from being recorded. Changing detector confidence or profile rules changes what is generated; changing notification preferences changes what is pushed to you.',
          },
        ],
      },
    ],
    related: ['notification-channels', 'alerts-and-evidence', 'settings-map'],
  },
  {
    id: 'readiness-center',
    category: 'administration',
    title: 'Readiness Center & Commissioning Reports',
    description:
      'Distinguish liveness from operational readiness and use each check’s action to close setup gaps.',
    readTime: 10,
    keywords: ['readiness', 'database', 'redis', 'model', 'camera', 'storage', 'report', 'support bundle'],
    sections: [
      {
        id: 'checks',
        title: 'What readiness verifies',
        blocks: [
          {
            type: 'table',
            columns: ['Check', 'Ready means', 'Typical action when not ready'],
            rows: [
              ['Database', 'A bounded query succeeds against the configured store.', 'Check startup, storage permissions, migration state, and database integrity.'],
              ['Redis', 'The broker used for frames, events, and control is reachable.', 'Start Redis and verify the configured URL/network.'],
              ['Model', 'The selected artifact, checksum, and provenance records all verify.', 'Provision the pinned recommendation or restore the approved artifact set.'],
              ['Cameras', 'Tenant cameras have the required current runtime signals.', 'Open camera commissioning and follow its first failing step.'],
              ['Storage', 'Physical free space and tenant quota leave sufficient headroom.', 'Reduce retention/clip rate or expand approved storage.'],
              ['Architecture / resources', 'The host and selected operating mode are understood.', 'Review hardware recommendation and sustained target measurements.'],
            ],
          },
        ],
      },
      {
        id: 'language',
        title: 'Liveness, readiness, and commissioning',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Alive', description: 'The API process can answer a health request.' },
              { title: 'Ready', description: 'Shared dependencies and tenant operating prerequisites pass.' },
              { title: 'Commissioned', description: 'Each real camera/profile/workflow has passed a controlled site test.' },
              { title: 'Monitored', description: 'Ongoing alerts and continuity checks catch later degradation.' },
            ],
          },
        ],
      },
      {
        id: 'exports',
        title: 'Safe installer and support exports',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Commissioning Report',
                kicker: 'Installer handoff',
                description: 'A JSON snapshot of safe configuration, readiness, and hardware context.',
                points: ['Useful at acceptance', 'No raw credentials', 'Record with site/date/version'],
              },
              {
                title: 'Sanitized Support Bundle',
                kicker: 'Diagnostic handoff',
                description: 'An allow-listed ZIP of readiness, continuity, outbound categories, safe configuration, and hardware metadata.',
                points: ['No footage or clips', 'No tokens or provider secrets', 'No biometric or plate records'],
              },
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Review before transmission',
            text:
              'The bundle is designed to exclude logs, databases, footage, credentials, face data, plate data, and evidence. It can still reveal operational metadata. Review it and use the organization’s approved secure support channel.',
          },
        ],
      },
    ],
    related: ['camera-commissioning', 'storage-continuity', 'hardware-recommendation'],
  },
  {
    id: 'storage-continuity',
    category: 'administration',
    title: 'Storage, Retention & Continuity',
    description:
      'Plan evidence retention from measured clip rates and understand queued, retried, or quarantined work.',
    readTime: 11,
    keywords: ['storage', 'retention', 'quota', 'runway', 'continuity', 'dead letter', 'backup'],
    sections: [
      {
        id: 'retention',
        title: 'Retention and quota work together',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Clip Retention Days controls when old local alert clips become eligible for tenant-scoped cleanup. Storage Quota is a protected deployment limit. Actual runway depends on free physical space, quota, recent average clip size, alert rate, resolution, codec, and whether clip saving is enabled.',
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Retention is not a backup',
            text:
              'Keeping clips for 30 days on one device does not protect them from device failure, theft, corruption, or accidental administrative loss. Back up required evidence under an approved policy and verify restore procedures.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Footage is locked',
            text:
              'Retention is at least 7 days. Only owners can shorten it, stop clip saving, delete incidents, or delete tenant data, and with two or more owners a second owner must approve under Settings → System → Footage Changes. A shorter retention takes effect 7 days after approval. Incident-linked and escalated clips are never removed automatically.',
          },
        ],
      },
      {
        id: 'sizing',
        title: 'Size from measured behavior',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Measure', description: 'Observe real alerts/day and finalized clip sizes across representative periods.' },
              { title: 'Project', description: 'Multiply by retention and include operating, export, and database headroom.' },
              { title: 'Constrain', description: 'Use the lower runway imposed by tenant quota or physical free space.' },
              { title: 'Monitor', description: 'Review trend and low-space alerts after scene or rule changes.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'A lower confidence threshold, Detect All Objects, a busier zone, longer clips, or a new camera can change the clip rate abruptly. Recalculate after any of those changes rather than relying on the original estimate.',
          },
        ],
      },
      {
        id: 'continuity',
        title: 'Continuity ledger',
        blocks: [
          {
            type: 'table',
            columns: ['Signal', 'Meaning', 'Response'],
            rows: [
              ['Queued / pending stream work', 'Events await a consumer or acknowledgement.', 'Brief counts can be normal; sustained growth means worker or dependency trouble.'],
              ['Pending notifications', 'Persisted deliveries await their due time or retry.', 'Check provider health, credentials, egress, and budgets.'],
              ['Pending webhooks', 'Durable outbox deliveries have not completed.', 'Check destination policy and bounded retry state.'],
              ['Quarantined / dead letter', 'A poison event exceeded safe processing attempts.', 'Preserve metadata and investigate the root cause; do not blindly replay.'],
            ],
          },
          {
            type: 'paragraph',
            text:
              'The dashboard reports counts without exposing event payloads or destination secrets. Continuity is expected to be dynamic; the concern is an unexplained backlog that grows or never drains.',
          },
        ],
      },
      {
        id: 'backup',
        title: 'What the compact backup covers',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Sentinel’s verified compact backup includes the SQLite database, configuration copy, and bounded local key files with a SHA-256 manifest. Models and evidence are deliberately outside that compact set and need a separate offline/site backup policy. Restore requires all Sentinel services to be stopped and validates members and database integrity before replacement.',
          },
        ],
      },
    ],
    related: ['readiness-center', 'performance-storage-troubleshooting', 'account-and-security'],
  },
  {
    id: 'account-and-security',
    category: 'administration',
    title: 'Account, Password & Session Security',
    description:
      'Protect access, understand read-only account data, change a password safely, and interpret the dynamic About panel.',
    readTime: 11,
    keywords: ['account', 'password', 'session', 'role', 'about', 'hardware', 'support'],
    sections: [
      {
        id: 'account',
        title: 'Protected account information',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Account displays business name, subscription tier, storage quota, login email, and role. These fields are read-only because they affect identity, entitlement, billing, or authorization. Use the verified deployment support contact for approved changes rather than asking an operator to edit local data.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Role is an authorization boundary',
            text:
              'Viewer, tenant administration, and platform administration are distinct. A user should not receive broader authority merely to bypass an inconvenient disabled control.',
          },
        ],
      },
      {
        id: 'password',
        title: 'Password policy and change behavior',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Use at least 12 characters with uppercase, lowercase, number, and symbol.',
              'Whitespace is rejected and the encoded value must remain within the secure 72-byte hashing limit.',
              'Use a password manager and a unique value that is not shared with cameras or provider accounts.',
              'Enter current password, new password, and exact confirmation before submitting.',
              'A successful change revokes existing sessions; sign in again and check for unexpected account activity.',
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Assigned passwords unlock only account activation',
            text:
              'Bootstrap and administrator-created accounts are marked for mandatory replacement. On first login, Sentinel opens a dedicated security screen and keeps the dashboard plus operational APIs locked. Enter the assigned value once, create a compliant private password, then sign in again. Typing a dashboard URL cannot bypass this server-enforced state.',
          },
        ],
      },
      {
        id: 'first-login',
        title: 'First-login activation from start to finish',
        blocks: [
          {
            type: 'flow',
            title: 'Assigned credential lifecycle',
            items: [
              { title: 'Assigned', description: 'An installer or administrator provides an initial password through an approved channel.' },
              { title: 'Restricted login', description: 'Authentication succeeds, but the session can reach only self identity, policy validation, password replacement, and logout.' },
              { title: 'Private replacement', description: 'The server verifies the current value, complete password policy, exact confirmation in the browser, and non-reuse.' },
              { title: 'Session revocation', description: 'Sentinel clears the marker, advances token state, revokes refresh sessions, removes cookies, and returns to login.' },
              { title: 'Normal access', description: 'The user signs in with the new password and receives role-appropriate dashboard/API access.' },
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Why a new sign-in is required',
            text:
              'Password replacement invalidates the activation session and every other refresh session for that account. This ensures that a browser, copied token, or device that possessed the assigned credential does not remain authorized after the user takes ownership.',
          },
        ],
      },
      {
        id: 'sessions',
        title: 'Sessions and login protection',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Sentinel uses short-lived access tokens and revocable, rotated refresh sessions. Logout and password changes invalidate session state. Repeated login attempts are throttled and authentication failures remain generic so account existence is not disclosed.',
          },
          {
            type: 'steps',
            items: [
              'If compromise is suspected, disconnect untrusted network exposure.',
              'Use the approved reset/revocation process and do not send passwords through email or command arguments.',
              'Rotate related secrets if the same credential was reused elsewhere.',
              'Review account and settings audit activity and preserve relevant evidence.',
            ],
          },
        ],
      },
      {
        id: 'about',
        title: 'Dynamic About information',
        blocks: [
          {
            type: 'paragraph',
            text:
              'About reports the running Sentinel version and a summary detected from the current host: operating system, architecture, CPU, GPU, accelerator memory, system memory, and Jetson device model where available. It is intentionally dynamic—the software may run on an Orin edge device, an ARM CPU appliance, or an Intel/NVIDIA workstation.',
          },
        ],
      },
    ],
    related: ['navigation-and-access', 'readiness-center', 'settings-map'],
  },
];
