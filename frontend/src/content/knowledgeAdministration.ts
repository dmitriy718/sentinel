import type { KnowledgeArticle } from './knowledgeBase';

export const administrationKnowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'settings-map',
    category: 'administration',
    title: 'Settings: Complete Control Map',
    description:
      'Understand every Settings tab, unsaved-change protection, dual-owner footage requests, and appliance-wide versus tenant-scoped actions.',
    readTime: 10,
    keywords: ['settings', 'cameras', 'channels', 'alerts', 'system', 'security', 'account', 'footage changes'],
    sections: [
      {
        id: 'tabs',
        title: 'Six settings areas',
        blocks: [
          {
            type: 'table',
            columns: ['Tab', 'Controls', 'Scope & authority'],
            rows: [
              ['Cameras', 'Scan, manual add, camera list, profile setup, commissioning, deletion requests', 'Tenant cameras; deletions and coverage reductions require Owner approval'],
              ['Channels', 'Email, Telegram, SMS, WhatsApp credentials, enable toggles, hourly budget, test send', 'Current user’s notification destinations and encrypted secrets'],
              ['Alerts', 'Severity, camera, system, storage, GPU temperature, and account-event preferences', 'Current user’s notification routing choices'],
              ['System', 'GPU Readiness Center, reports, Hardware-Aware AI, detector tuning, retention, timezone, Footage Changes queue, Owner roster, privacy actions', 'Mixed: Owner footage governance, tenant settings, and Platform Admin GPU detector install'],
              ['Security', 'Current password, new password, confirmation, live policy validation', 'Current authenticated user (revokes other sessions on change)'],
              ['Account', 'Business, tier, quota, email, role, verified support contact, version, host GPU/hardware summary', 'Read-only deployment identity and host-bound licensing info'],
            ],
          },
        ],
      },
      {
        id: 'save',
        title: 'Save behavior, unsaved-form guard, and HTTP 202 approvals',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Every subsection uses explicit save actions and guards unsaved edits against accidental tab switches, sidebar navigation, or browser close. Changes that shorten retention, disable clip saving, delete incidents/cameras, or reduce zone/profile coverage create an owner approval request (HTTP 202 Accepted) in Settings > System > Footage Changes rather than mutating evidence silently.',
          },
          {
            type: 'flow',
            title: 'Protected settings change',
            items: [
              { title: 'Edit', description: 'Sentinel detects a real value difference from the saved baseline.' },
              { title: 'Guard', description: 'Other tabs, routes, and browser unload stay protected until resolved.' },
              { title: 'Save or Queue', description: 'Applies immediately, or queues a Footage Change Request when dual control applies.' },
              { title: 'Verify', description: 'Refresh Readiness Center or Footage Changes to confirm execution.' },
            ],
          },
        ],
      },
      {
        id: 'permissions',
        title: 'Why a control may be read-only or awaiting approval',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Viewers have strictly read-only dashboard access.',
              'Admins manage operations but cannot shorten retention, delete footage, export tenant-wide privacy data, view face Sightings, or approve Early Warning calibrations.',
              'Platform Administrators manage appliance-wide GPU model artifacts without holding rights to delete or weaken a tenant’s recorded footage.',
              'Multi-owner tenants require two distinct active Owners to approve destructive, coverage-reducing, or biometric-widening requests.',
            ],
          },
        ],
      },
    ],
    related: ['footage-integrity', 'readiness-center', 'account-and-security'],
  },
  {
    id: 'notification-channels',
    category: 'administration',
    title: 'Notification Channels',
    description:
      'Configure destinations, protect provider credentials, test delivery, and understand how critical and welfare events bypass hourly budgets safely.',
    readTime: 11,
    keywords: ['notification', 'email', 'SMTP', 'Telegram', 'SMS', 'Twilio', 'WhatsApp', 'budget', 'welfare'],
    sections: [
      {
        id: 'channels',
        title: 'Supported dashboard channels',
        blocks: [
          {
            type: 'table',
            columns: ['Channel', 'Required context', 'Best use'],
            rows: [
              ['Email (SMTP)', 'Recipient, SMTP host/port/user/password', 'Detailed, auditable messages where provider policy permits'],
              ['Telegram', 'Bot token and target chat ID', 'Fast delivery to an approved security team chat'],
              ['SMS (Twilio)', 'Account SID, auth token, from/to numbers', 'Short urgent alerts when mobile data may be spotty'],
              ['WhatsApp (Twilio)', 'Account SID, auth token, approved from/to numbers', 'Approved business messaging workflow'],
            ],
          },
          {
            type: 'paragraph',
            text:
              'Expand a channel, enable it, enter dedicated credentials, configure the noncritical hourly alert budget, save, and click Send Test.',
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
            title: 'Use dedicated least-privilege provider credentials',
            text:
              'Provider secrets are encrypted at rest and masked in API responses. Use dedicated SMTP app passwords and scoped messaging tokens, rotate them on staff changes, and never paste secrets into incident notes. Note that Early Warning pattern:* notifications never attach biometric names or track IDs.',
          },
        ],
      },
      {
        id: 'delivery',
        title: 'Budgets, welfare/critical bypass, and durable retries',
        blocks: [
          {
            type: 'flow',
            items: [
              { title: 'Event', description: 'A rule, watchlist match, or active Early Warning stage fires.' },
              { title: 'Preference', description: 'User severity/category and enabled channels are matched.' },
              { title: 'Budget & Bypass', description: 'Critical alerts and Person down — welfare check bypass the hourly budget (up to 10/camera-hour safety cap).' },
              { title: 'Outbox', description: 'Transactional outbox persists delivery and retries with bounded backoff.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'Critical, welfare, and high alerts route immediately (and stage escalations on an existing Early Warning alert re-notify immediately). Medium alerts wait 30 seconds to collapse rapid bursts; SMS enforces a 5-minute per-user/type cooldown; low and info events stay in the dashboard (except calibrated early_warning events when low notifications are enabled).',
          },
        ],
      },
    ],
    related: ['notification-preferences', 'early-warning', 'notifications-browser-troubleshooting'],
  },
  {
    id: 'notification-preferences',
    category: 'administration',
    title: 'Alert & Account Notification Preferences',
    description:
      'Choose which security, GPU/system, and governance events push to your enabled channels.',
    readTime: 8,
    keywords: ['preferences', 'critical', 'high', 'medium', 'camera offline', 'disk', 'password', 'owner'],
    sections: [
      {
        id: 'two-layers',
        title: 'Channels and preferences work together',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Channels tab',
                kicker: 'Where to deliver',
                description: 'Configures providers, recipients, encrypted tokens, and hourly noncritical budgets.',
                points: ['Email / Telegram / SMS / WhatsApp', 'Send Test button', 'Per-channel hourly cap'],
              },
              {
                title: 'Alerts tab',
                kicker: 'What to deliver',
                description: 'Selects security severities, appliance health warnings, and account events.',
                points: ['Critical / high / medium / low / info', 'Camera offline, disk, high GPU temp', 'Password, settings, and new-IP login'],
              },
            ],
          },
        ],
      },
      {
        id: 'categories',
        title: 'Recommended posture by role',
        blocks: [
          {
            type: 'table',
            columns: ['Group', 'Available choices', 'Recommended posture'],
            rows: [
              ['Security & Welfare Alerts', 'Critical, high (includes welfare checks), medium, low, info', 'Keep critical and high enabled for shift responders; add low when reviewing calibrated early_warning events.'],
              ['System & GPU Events', 'Camera online/offline, errors, warnings, low disk, high GPU temperature', 'Keep offline, errors, low disk, and high GPU temperature enabled for site administrators.'],
              ['Account & Governance Events', 'Password changed, settings changed, login from new IP', 'Keep enabled for all Owners (Owners also receive automatic notifications on Early Warning settings changes and pending Footage Changes).'],
            ],
          },
        ],
      },
    ],
    related: ['notification-channels', 'alerts-and-evidence', 'footage-integrity'],
  },
  {
    id: 'readiness-center',
    category: 'administration',
    title: 'Readiness Center & Commissioning Reports',
    description:
      'Verify mandatory NVIDIA CUDA GPU readiness, dual Redis brokers, model provenance, camera heartbeats, and sanitized support exports.',
    readTime: 10,
    keywords: ['readiness', 'gpu', 'cuda', 'database', 'redis', 'redis-transient', 'model', 'camera', 'storage', 'support bundle'],
    sections: [
      {
        id: 'checks',
        title: 'What Sentinel 3.0 readiness verifies',
        blocks: [
          {
            type: 'table',
            columns: ['Check', 'Ready means', 'Typical action when not ready'],
            rows: [
              ['GPU (gpu)', 'NVIDIA CUDA GPU and ONNX Runtime CUDAExecutionProvider are active.', 'Install NVIDIA driver (580+ for CUDA 13 amd64, or JetPack 6.1 on Jetson Orin) and NVIDIA Container Toolkit. Sentinel 3.0 never runs CPU inference.'],
              ['Database', 'Bounded query and migration state (through 013) succeed on SQLite.', 'Inspect storage permissions, migration logs, and SQLite integrity.'],
              ['Redis & redis-transient', 'Persistent Redis broker and isolated in-memory live broker respond with valid auth secrets.', 'Verify redis and redis-transient containers and /mnt/sentinel-data/redis-secrets/ permissions.'],
              ['Model & Provenance', 'Pinned detector and specialist ONNX artifacts match exact byte sizes, SHA-256 digests, and provenance records.', 'Run Install & Apply or provision the pinned model bundle.'],
              ['Cameras', 'Enabled tenant cameras report fresh CaptureReader heartbeats.', 'Open Settings > Cameras > Commissioning or check camera_bridge.py.'],
              ['Storage', 'Physical free space and tenant quota provide safe retention headroom.', 'Reclaim archived storage or request a dual-owner retention reduction.'],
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
                kicker: 'Acceptance snapshot',
                description: 'JSON record of readiness checks, GPU/host hardware, and safe configuration.',
                points: ['Attach to site sign-off packet', 'Redacts RTSP and provider secrets', 'Records exact Sentinel 3.0 version'],
              },
              {
                title: 'Sanitized Support Bundle',
                kicker: 'Troubleshooting archive',
                description: 'Allow-listed ZIP of readiness, continuity counts, and hardware telemetry.',
                points: ['Zero video clips or thumbnails', 'Zero passwords, tokens, or keys', 'Zero face embeddings, names, or plate reads'],
              },
            ],
          },
        ],
      },
    ],
    related: ['hardware-recommendation', 'camera-commissioning', 'storage-continuity'],
  },
  {
    id: 'storage-continuity',
    category: 'administration',
    title: 'Storage, Retention & Continuity',
    description:
      'Size storage across standard alert_clips and 30-day pattern_event_clips, understand dual-Redis isolation, and monitor durable queues.',
    readTime: 11,
    keywords: ['storage', 'retention', 'quota', 'runway', 'continuity', 'dead letter', 'backup', 'redis-transient', 'pattern_event_clips'],
    sections: [
      {
        id: 'retention',
        title: 'Retention tiers, 7-day floor, and legal holds',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Clip Retention Days governs when aged local clips become eligible for daily cleanup, subject to a hard 7-day minimum floor and dual-timestamp verification (both file mtime and the YYYY-MM-DD recording folder must be older than the cutoff).',
          },
          {
            type: 'table',
            columns: ['Media Class', 'Retention Rule', 'Hold & Erasure Behavior'],
            rows: [
              ['alert_clips (standard & active Early Warning alerts)', 'max(tenant.retention_days, 7) up to 365 days; sealed mode 0440.', 'Permanently exempt from cleanup when linked to an Incident or ever marked Escalated (evidence_protected_at).'],
              ['pattern_event_clips (shadow & uncalibrated timeline-only Early Warning)', 'min(30 days, max(tenant.retention_days, 7)).', 'Deleted together with PatternEvent and PatternFeedback rows unless the file path is covered by an active footage hold.'],
              ['Encrypted face sightings (faces/<tenant>/log/*.jpg.enc)', '30 days, or earlier on release revocation / subject erasure.', 'Rows with legal_hold = True survive the 30-day purge and pseudonymize (known_face_id = NULL) if the identity is erased.'],
            ],
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'Dual Redis separation keeps live video off disk',
            text:
              'Live WebSocket frames and transient encrypted face crops run exclusively inside redis-transient (64 MiB in-memory LRU, persistence disabled), while durable event streams, outboxes, and stream tickets use authenticated main Redis.',
          },
        ],
      },
      {
        id: 'continuity',
        title: 'Continuity ledger and outage spooling',
        blocks: [
          {
            type: 'table',
            columns: ['Signal', 'Meaning', 'Operator response'],
            rows: [
              ['Queued stream work', 'Events awaiting alert_worker persistence and XACK.', 'Brief spikes are normal; sustained growth points to worker or disk pressure.'],
              ['Pattern spool (logs/pattern-spool/)', 'Unsigned Early Warning events buffered locally (mode 0600, 10k cap) if main Redis blips.', 'Drains and signs automatically once Redis recovers (entries > 15 min old drop safely).'],
              ['Pending notifications / webhooks', 'Transactional outbox rows awaiting delivery or backoff retry.', 'Check external network egress, provider credentials, and channel test status.'],
              ['Quarantined / dead letter', 'Malformed or exhausted messages set aside safely.', 'Include sanitized support bundle when escalating; never delete DB files manually.'],
            ],
          },
        ],
      },
      {
        id: 'backup',
        title: 'Paired database and footage backups (3.0 migration note)',
        blocks: [
          {
            type: 'callout',
            tone: 'warning',
            title: 'Always back up sentinel.db and clips together before upgrading',
            text:
              'Sentinel 3.0 migrations 011–013 (dual control, encrypted face schema with PRAGMA secure_delete zeroing, and Early Warning tables) are one-way: Sentinel 2.x binaries cannot open a 3.0 database. Back up sentinel.db, keys, and /mnt/sentinel-data/clips together so SHA-256 receipts stay paired with their media.',
          },
        ],
      },
    ],
    related: ['footage-integrity', 'readiness-center', 'performance-storage-troubleshooting'],
  },
  {
    id: 'footage-integrity',
    category: 'administration',
    title: 'Footage Integrity, Dual Control & Privacy Export',
    description:
      'Understand mode-0440 immutable clip sealing, single-owner versus two-owner sign-off workflows, Merkle audit chain verification, and owner-only privacy exports.',
    readTime: 13,
    keywords: [
      'footage integrity', 'immutable', '0440', 'dual control', 'two owner', 'footage changes',
      'merkle', 'audit chain', 'hardware rot', 'ed25519', 'privacy export', 'wipe', 'retention decrease',
    ],
    sections: [
      {
        id: 'immutable-lock',
        title: 'Read-only footage lock after ingest',
        blocks: [
          {
            type: 'flow',
            title: 'Four-layer immutability boundary',
            items: [
              { title: '1. Atomic hash', description: 'Recorder writes the MP4 atomically and hashes it in 1 MiB chunks.' },
              { title: '2. Mode 0440', description: 'Worker locks clip and thumbnail files to POSIX read-only (0440).' },
              { title: '3. Merkle seal', description: 'Appends an immutable footage.sealed block to the tenant hash chain.' },
              { title: '4. Read-only API', description: 'The web API mounts clips and timelapses read-only at the OS/container boundary.' },
            ],
          },
          {
            type: 'paragraph',
            text:
              'Pre-roll frame buffers in RAM are likewise read-only and tenant-isolated. Requesting an Evidence Receipt (GET /api/alerts/{id}/receipt) re-hashes the on-disk file without ever mutating database columns or backfilling missing legacy hashes.',
          },
        ],
      },
      {
        id: 'dual-control',
        title: 'Single-owner versus dual-owner sign-off workflow',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Only active tenant Owners can authorize changes that delete footage, shorten retention, reduce camera/zone coverage, change Owner membership, or expand biometric face capture. Admins, Viewers, and Platform Administrators cannot bypass this gate, and SSO cannot sign into Owner accounts.',
          },
          {
            type: 'table',
            columns: ['Protected Action', 'Single-Owner Site (1 Owner)', 'Multi-Owner Site (2+ Owners)', 'Mandatory Post-Approval Delay'],
            rows: [
              ['Shorten clip retention (7-day floor)', '1 Owner sign-off', '2 distinct active Owners', 'Waits 7 days after approval before shorter retention runs'],
              ['Turn off Save Alert Clips, delete Incident, purge cameras, reclaim S3 clips (>= 7d), or wipe tenant data', '1 Owner sign-off', '2 distinct active Owners', 'Executed by alert_worker (~1 min) after quorum re-check'],
              ['Delete/narrow/disable zones, profiles, schedules, cameras, or Detect All', '1 Owner sign-off', '2 distinct active Owners', 'Applies immediately once quorum passes'],
              ['Promote or remove an Owner', 'Promote: 1 Owner (cannot remove sole Owner)', '2 distinct active Owners (target cannot vote against own removal)', '0 s if target consents; 7-day wait if unconsented'],
              ['Enable camera Face Recognition, widen audience, or enable US auto-enrollment', 'Owner + active Admin, OR Owner Re-confirm after 24 hours', '2 distinct active Owners', '0 s after 2nd person approves; 24-hour cooling-off for solo Owner'],
            ],
          },
          {
            type: 'bullets',
            items: [
              'Protective actions—lengthening retention, enabling clip saving, adding zones, turning face recognition off, revoking a release, or switching Early Warning to Shadow mode / off—apply immediately without waiting.',
              'Pending requests in Settings > System > Footage Changes expire after 72 hours if unapproved.',
              'Any active Owner can click Reject on a pending request or Stop during a 7-day post-approval countdown to cancel execution.',
              'Before executing any due request, alert_worker re-verifies quorum against currently active Owners so mid-delay ownership changes are honored.',
            ],
          },
        ],
      },
      {
        id: 'privacy-export',
        title: 'Owner-only privacy export and audited tenant wipe',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Owner-Only Privacy Export',
                kicker: 'GET /api/privacy/export',
                description: 'Streams a bounded-memory JSON archive (sentinel-privacy-export-v2) of tenant metadata, users, cameras, alerts, biometric records, and audit logs.',
                points: ['Restricted strictly to active tenant Owners (HTTP 403 for Admins/Viewers)', 'Redacts password hashes, tokens, and encrypted secrets', 'References on-device media without embedding raw video bytes'],
              },
              {
                title: 'Dual-Control Tenant Wipe',
                kicker: 'DELETE /api/privacy/delete-all',
                description: 'Queues a tenant.wipe_footage request requiring Owner quorum approval.',
                points: ['Irreversibly removes clips, face media, alerts, and operational rows', 'Preserves AuditLog and merkle_audit_blocks', 'Proves cryptographically who requested and approved the wipe'],
              },
            ],
          },
        ],
      },
      {
        id: 'audit-chain',
        title: 'Verifying the Merkle audit chain and Hardware Root of Trust',
        blocks: [
          {
            type: 'steps',
            items: [
              'Verify an individual clip from Alerts > Evidence Receipt to confirm observed_sha256 matches recorded_sha256.',
              'Run GET /api/audit/chain/verify to check contiguous 1..N per-tenant sequence numbers, genesis anchoring, prev_hash links, and canonical SHA-256 block digests (SQLite triggers block UPDATE and DELETE on merkle_audit_blocks, and biometric blocks store only HMAC subject_ref pseudonyms).',
              'Use POST /api/trust/sign/alert/{id} when an external Ed25519-signed Hardware Root of Trust manifest (with TPM 2.0 / Tegra fuse posture) or epoch Merkle seal (POST /api/audit/chain/seal) is required by your chain-of-custody procedure.',
            ],
          },
        ],
      },
    ],
    related: ['storage-continuity', 'alerts-and-evidence', 'face-recognition'],
  },
  {
    id: 'account-and-security',
    category: 'administration',
    title: 'Account, Password & Session Security',
    description:
      'Protect Owner and operator credentials, complete mandatory first-login activation, understand host-bound licensing, and read the dynamic About panel.',
    readTime: 11,
    keywords: ['account', 'password', 'session', 'role', 'owner', 'about', 'hardware', 'license', 'device id'],
    sections: [
      {
        id: 'account',
        title: 'Protected account information and role separation',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Settings > Account displays your business name, subscription tier, storage quota, email, and role (Owner, Admin, or Viewer) as protected read-only fields. Manage additional tenant Owners from Settings > System > Footage Changes > Owners under owner quorum rather than sharing a single login.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Owner accounts are local-auth only and high-trust',
            text:
              'Because Owners govern immutable footage, biometric onboarding, owner-only sightings, calibration approval, and tenant privacy exports, SSO cannot provision or sign into Owner accounts. Keep at least two separate named Owner accounts on team deployments so dual control works smoothly.',
          },
        ],
      },
      {
        id: 'password',
        title: 'Password policy and first-login activation',
        blocks: [
          {
            type: 'bullets',
            items: [
              'Require at least 12 characters including uppercase, lowercase, number, and symbol (no whitespace, <= 72 UTF-8 bytes).',
              'Bootstrap and administrator-issued passwords open a mandatory replacement screen (/change-password) that blocks all operational APIs and WebSockets until replaced.',
              'Changing a password or role increments token_version, revokes all active refresh sessions, and immediately closes any open Live View WebSockets.',
            ],
          },
        ],
      },
      {
        id: 'about',
        title: 'Dynamic About panel and stable host-bound Device ID',
        blocks: [
          {
            type: 'paragraph',
            text:
              'About reports the running Sentinel 3.0 version, live detected host CPU, NVIDIA GPU, VRAM, RAM, and Jetson model, plus the appliance’s stable host-bound Device ID derived from /host/machine-id. Container upgrades preserve this Device ID (sites upgrading from 2.x container-bound licenses receive a 7-day grace window to re-issue against the stable host ID).',
          },
        ],
      },
    ],
    related: ['navigation-and-access', 'footage-integrity', 'readiness-center'],
  },
];
