import { monitorKnowledgeArticles } from './knowledgeMonitor';
import { configureKnowledgeArticles } from './knowledgeConfigure';
import { administrationKnowledgeArticles } from './knowledgeAdministration';
import { aiSupportKnowledgeArticles } from './knowledgeAiSupport';

export type KnowledgeTone = 'info' | 'success' | 'warning' | 'security';

export type KnowledgeBlock =
  | { type: 'paragraph'; text: string }
  | { type: 'bullets'; items: string[] }
  | { type: 'steps'; items: string[] }
  | { type: 'callout'; tone: KnowledgeTone; title: string; text: string }
  | { type: 'table'; columns: string[]; rows: string[][] }
  | {
      type: 'flow';
      title?: string;
      items: { title: string; description: string }[];
    }
  | {
      type: 'comparison';
      items: {
        title: string;
        kicker: string;
        description: string;
        points: string[];
      }[];
    };

export interface KnowledgeSection {
  id: string;
  title: string;
  blocks: KnowledgeBlock[];
}

export interface KnowledgeArticle {
  id: string;
  category: string;
  title: string;
  description: string;
  readTime: number;
  keywords: string[];
  availability?: string;
  sections: KnowledgeSection[];
  related?: string[];
}

export interface KnowledgeCategory {
  id: string;
  label: string;
  description: string;
}

export const knowledgeCategories: KnowledgeCategory[] = [
  {
    id: 'start',
    label: 'Start Here',
    description: 'The Sentinel mental model, navigation, and status language.',
  },
  {
    id: 'monitor',
    label: 'Monitor',
    description: 'Live operations, summaries, alerts, and investigations.',
  },
  {
    id: 'configure',
    label: 'Configure',
    description: 'Cameras, profiles, zones, schedules, and automation.',
  },
  {
    id: 'intelligence',
    label: 'Intelligence',
    description: 'Analytics and specialist AI workflows.',
  },
  {
    id: 'administration',
    label: 'Administration',
    description: 'System, storage, notifications, identity, and security.',
  },
  {
    id: 'ai',
    label: 'AI & Hardware',
    description: 'Models, precision, performance, and edge sizing.',
  },
  {
    id: 'support',
    label: 'Troubleshooting',
    description: 'Decision guides for common operating conditions.',
  },
];

export const knowledgeArticles: KnowledgeArticle[] = [
  {
    id: 'sentinel-overview',
    category: 'start',
    title: 'Sentinel at a Glance',
    description:
      'Understand how cameras become live intelligence, immutable evidence, alerts, and business insight on local NVIDIA GPU hardware.',
    readTime: 8,
    keywords: [
      'overview', 'getting started', 'workflow', 'edge', 'local', 'architecture', 'gpu', '3.0', 'setup wizard',
    ],
    sections: [
      {
        id: 'purpose',
        title: 'What Sentinel is designed to do',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Sentinel 3.0 is a local-first camera intelligence appliance. It connects IP cameras, local V4L2 USB/CSI devices, and remote USB webcams shared via the Sentinel Camera Bridge, then runs GPU-only NVIDIA CUDA vision models locally to deliver frame-synchronized AI Vision Live View, zone detections, compliance-gated face recognition, identity-isolated Early Warning physical-event alerts, immutable evidence clips, and operational analytics without sending live footage to a public cloud.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'A decision-support system',
            text:
              'Sentinel helps operators notice and prioritize observable physical activity. A detection or score is a machine-generated observation, never proof of motive, personal identity, criminal conduct, or policy violation. Keep a trained person in the loop for every consequential action.',
          },
        ],
      },
      {
        id: 'workflow',
        title: 'From camera to action',
        blocks: [
          {
            type: 'flow',
            title: 'The operating path',
            items: [
              {
                title: '1. Capture',
                description: 'Per-camera reader threads ingest approved RTSP, Camera Bridge, USB, or CSI feeds at source rate.',
              },
              {
                title: '2. Detect',
                description: 'NVIDIA CUDA models run YOLO11 detection, ByteTrack continuity, and gated specialist stages.',
              },
              {
                title: '3. Interpret',
                description: 'Profiles, schedules, lines, zones, and stage SOP playbooks turn observations into structured events.',
              },
              {
                title: '4. Preserve',
                description: 'Finalized clips lock read-only (0440) on disk and seal SHA-256 digests into the tenant Merkle chain.',
              },
              {
                title: '5. Respond',
                description: 'AI Vision Live View, Alerts, Incidents, and budgeted notification channels bring events to staff.',
              },
            ],
          },
          {
            type: 'paragraph',
            text:
              'Each layer answers a distinct operational question. YOLO11 and ByteTrack ask “what supported objects and tracks are present?” A profile and zone ask “where and when does movement matter?” Specialist compliance gates decide whether biometric face matching or identity-free Early Warning pose scoring is permitted on that camera. Dual-owner footage controls ensure recorded evidence cannot be weakened or erased unilaterally.',
          },
        ],
      },
      {
        id: 'first-session',
        title: 'A strong first session',
        blocks: [
          {
            type: 'steps',
            items: [
              'Run the First-Run Camera Wizard (/setup) or open Settings > Cameras to connect RTSP, USB Camera Bridge, or direct V4L2 cameras.',
              'Confirm NVIDIA GPU readiness in Settings > System > Readiness Center and verify each camera passes Broker, Capture, and Live Frame commissioning.',
              'Choose a Ready detection profile, draw tight floor zones (plus any Early Warning pattern_exclusion polygons), and activate it.',
              'Open Live View, inspect the AI Vision overlay and Live Model Trace side terminal, and verify zone alignment.',
              'If deploying People face recognition or an Early Warning 7-day shadow pilot, complete site jurisdiction and compliance onboarding first.',
              'Stage a controlled walk-through, then verify its alert, SOP playbook, read-only clip receipt, and disposition workflow.',
            ],
          },
        ],
      },
    ],
    related: ['camera-wizard-and-bridge', 'live-view', 'footage-integrity'],
  },
  {
    id: 'status-language',
    category: 'start',
    title: 'Status Language & Capability Availability',
    description:
      'Read online, ready, inactive, hardware-limited, module-required, and uncalibrated score states accurately.',
    readTime: 7,
    keywords: ['ready', 'offline', 'module required', 'hardware limited', 'grey', 'disabled', 'uncalibrated'],
    sections: [
      {
        id: 'operating-status',
        title: 'Operating status is layered',
        blocks: [
          {
            type: 'table',
            columns: ['Label', 'What it confirms', 'What it does not confirm'],
            rows: [
              ['Online / Live', 'A current WebSocket video stream or capture heartbeat is active.', 'That profiles, zones, or GPU inference are active.'],
              ['AI PAUSED – video only', 'Camera video is still live while GPU detection is paused or restarting.', 'That the camera itself disconnected.'],
              ['Enabled', 'Configuration permits the camera, channel, or pattern to run.', 'That compliance gates or GPU budgets are currently satisfied.'],
              ['Ready', 'Required database, Redis, GPU CUDA, model, and storage checks pass.', 'Guaranteed site accuracy without representative testing.'],
              ['Inactive (low FPS)', 'An Early Warning pattern paused because posed FPS dropped below its floor.', 'A software crash; it prevents noisy low-rate scoring.'],
              ['Offline', 'A current capture heartbeat or service signal is missing.', 'The exact network or cable root cause without commissioning checks.'],
            ],
          },
        ],
      },
      {
        id: 'catalog-status',
        title: 'Why unavailable features remain visible',
        blocks: [
          {
            type: 'comparison',
            items: [
              {
                title: 'Ready',
                kicker: 'Selectable now',
                description: 'The verified NVIDIA CUDA runtime, model, and policy support setup.',
                points: ['Normal card', 'Creation allowed', 'Commission on real scenes before relying on it'],
              },
              {
                title: 'Upgrade Available',
                kicker: 'Detector change',
                description: 'The general workflow needs a stronger verified YOLO11 tier.',
                points: ['Card remains visible', 'Exact upgrade is explained', 'Server blocks premature setup'],
              },
              {
                title: 'Hardware Limited',
                kicker: 'Measured GPU requirement',
                description: 'The workload exceeds the present GPU VRAM budget or lacks an NVIDIA CUDA accelerator.',
                points: ['Hardware reason shown', 'Sentinel 3.0 never runs CPU inference', 'Re-evaluate on an approved NVIDIA GPU host'],
              },
              {
                title: 'Module Required',
                kicker: 'Specialist dependency',
                description: 'A dedicated specialist model, compliance onboarding gate, or license is missing.',
                points: ['Not blamed on general GPU size', 'Larger YOLO11 cannot unlock it', 'Setup fails closed'],
              },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Greyed out does not mean defective',
            text:
              'A subdued card advertises a supported Sentinel workflow while making its prerequisite explicit. Adding VRAM or choosing YOLO11 Extra Large cannot substitute for a missing specialist ONNX model, an unacknowledged biometric policy, or a required EU/EEA/UK DPIA.',
          },
        ],
      },
      {
        id: 'confidence',
        title: 'Scores, match bands, and uncalibrated priors',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Sentinel 3.0 separates three distinct model outputs so none is mistaken for a probability of truth: general object detections expose a detector score (uncalibrated) segmented bar in Analyst mode; Face Recognition displays qualitative similarity bands (Strong match, Possible match, Weak match) after 2-of-3 frame agreement; and Early Warning physical events display an event score (uncalibrated) meter without percentage signs until a tenant owner approves a site calibration.',
          },
        ],
      },
    ],
    related: ['sentinel-overview', 'early-warning', 'readiness-center'],
  },
  {
    id: 'navigation-and-access',
    category: 'start',
    title: 'Navigation, Roles & Safe Access',
    description:
      'Know where Sentinel 3.0 routes live and how Owner, Admin, Viewer, and Platform Admin roles enforce least privilege.',
    readTime: 6,
    keywords: ['sidebar', 'navigation', 'role', 'owner', 'admin', 'viewer', 'platform admin', 'access', 'people'],
    sections: [
      {
        id: 'navigation',
        title: 'The navigation groups',
        blocks: [
          {
            type: 'table',
            columns: ['Group', 'Purpose', 'Typical destinations'],
            rows: [
              ['Overview', 'Current operating picture', 'Dashboard, Live View (/live), Daily Digest'],
              ['Intelligence', 'Review and investigate activity', 'Alerts, Incidents, Smart Search, AI Video Search, Analytics, Heat Map'],
              ['Operations', 'Run specialist & scheduled workflows', 'Parking, License Plates, People (/faces), Schedules, Hotkey Profiles, ROI Calculator'],
              ['System', 'Configure, govern, and learn Sentinel', 'Settings, First-Run Setup (/setup), Knowledge Base'],
            ],
          },
          {
            type: 'paragraph',
            text:
              'Desktop navigation collapses to icons for maximum video workspace, while mobile navigation keeps core routes and the Knowledge Base one tap away. Capability-gated routes appear automatically when their model and hardware prerequisites are ready.',
          },
        ],
      },
      {
        id: 'roles',
        title: 'Owner, Admin, Viewer, and Platform Admin authority',
        blocks: [
          {
            type: 'table',
            columns: ['Role', 'Primary authority', 'Intentional restrictions'],
            rows: [
              ['Owner', 'Full tenant governance: Footage Changes sign-off (dual-owner quorum when 2+ owners exist), People jurisdiction/policy setup, owner-only Sightings timeline, US employee-notice & EU DPIA uploads, Early Warning calibration approval/rollback, and owner-only privacy export.', 'Cannot bypass 7-day retention floor/wait or act unilaterally when a second active Owner exists. SSO cannot sign into Owner accounts.'],
              ['Admin', 'Day-to-day operations: camera setup, Live View Analyst mode (including linked face names), Release Roster & identity linking/merging/erasure, single-owner face expansion seconding, Early Warning event labeling, SOP editing, and calibration proposals.', 'Read-only for footage/coverage reductions; cannot view face Sightings, approve calibrations, or download tenant privacy exports.'],
              ['Viewer', 'Shift monitoring: Live View Guard and Cinematic modes (generic Known/New face cards, no shadow-mode pattern scores), non-shadow Alerts, Incidents, and status.', 'No write access, no Analyst mode, no biometric roster/identities, and 404 on shadow Early Warning events.'],
              ['Platform Admin', 'Appliance-level maintenance such as Hardware-Aware AI model installation and sanitized diagnostics.', 'Cannot delete tenant footage, disable clip saving, become a tenant Owner, or approve Early Warning calibrations.'],
            ],
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Least privilege is enforced by the API',
            text:
              'Assign daily shift staff Viewer or Admin accounts rather than sharing Owner credentials. Every endpoint and WebSocket re-checks role, tenant, and session state server-side.',
          },
        ],
      },
    ],
    related: ['footage-integrity', 'face-recognition', 'account-and-security'],
  },
  ...monitorKnowledgeArticles,
  ...configureKnowledgeArticles,
  ...administrationKnowledgeArticles,
  ...aiSupportKnowledgeArticles,
];

export function articleSearchText(article: KnowledgeArticle): string {
  const blockText = article.sections.flatMap((section) => [
    section.title,
    ...section.blocks.flatMap((block) => {
      switch (block.type) {
        case 'paragraph':
          return [block.text];
        case 'bullets':
        case 'steps':
          return [block.items].flat();
        case 'callout':
          return [block.title, block.text];
        case 'table':
          return [...block.columns, ...block.rows.flat()];
        case 'flow':
          return [block.title ?? '', ...block.items.flatMap((item) => [item.title, item.description])];
        case 'comparison':
          return block.items.flatMap((item) => [
            item.title,
            item.kicker,
            item.description,
            ...item.points,
          ]);
      }
    }),
  ]);

  return [
    article.title,
    article.description,
    article.category,
    ...article.keywords,
    ...blockText,
  ]
    .join(' ')
    .toLowerCase();
}
