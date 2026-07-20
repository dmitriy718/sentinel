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
      'Understand how cameras become live intelligence, evidence, alerts, and business insight.',
    readTime: 7,
    keywords: ['overview', 'getting started', 'workflow', 'edge', 'local', 'architecture'],
    sections: [
      {
        id: 'purpose',
        title: 'What Sentinel is designed to do',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Sentinel is a local-first camera intelligence system. It turns approved camera streams into live views, detections, zone events, evidence clips, alerts, and operational analytics on hardware at your site. The edge computer performs the primary video processing, so ordinary live analysis does not require footage to be sent to a public cloud.',
          },
          {
            type: 'callout',
            tone: 'info',
            title: 'A decision-support system',
            text:
              'Sentinel helps people find and prioritize relevant activity. A detection is a machine-generated observation, not proof of intent, identity, criminal conduct, or policy violation. Keep a person in the final review process for consequential decisions.',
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
                description: 'Sentinel opens each enabled USB, CSI, or approved RTSP source.',
              },
              {
                title: '2. Detect',
                description: 'One verified model is shared across cameras to identify supported objects.',
              },
              {
                title: '3. Interpret',
                description: 'Tracking, profiles, schedules, lines, and zones turn detections into events.',
              },
              {
                title: '4. Preserve',
                description: 'Configured events can create metadata, thumbnails, and bounded evidence clips.',
              },
              {
                title: '5. Respond',
                description: 'The dashboard, search, incidents, and approved channels bring events to people.',
              },
            ],
          },
          {
            type: 'paragraph',
            text:
              'Each layer answers a different question. A model asks “what object may be present?” A profile asks “what behavior matters here?” A zone asks “where does it matter?” A schedule asks “when does it matter?” The alert workflow asks “who needs to review or respond?” Keeping these concepts separate makes tuning safer and easier to explain.',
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
              'Open Settings > Cameras, scan for local devices, and add the correct color camera.',
              'Complete commissioning until broker, capture heartbeat, and first live frame are ready.',
              'Choose a Ready profile, draw the smallest meaningful zone or line, and activate it.',
              'Open Live View, enable the zone overlay, and confirm the geometry matches the scene.',
              'Open Settings > System, review readiness and the hardware-aware model recommendation.',
              'Create a controlled test event, then review its alert, evidence, and status workflow.',
            ],
          },
        ],
      },
    ],
    related: ['status-language', 'dashboard', 'camera-commissioning'],
  },
  {
    id: 'status-language',
    category: 'start',
    title: 'Status Language & Capability Availability',
    description:
      'Read online, ready, inactive, hardware-limited, and module-required states correctly.',
    readTime: 6,
    keywords: ['ready', 'offline', 'module required', 'hardware limited', 'grey', 'disabled'],
    sections: [
      {
        id: 'operating-status',
        title: 'Operating status is layered',
        blocks: [
          {
            type: 'table',
            columns: ['Label', 'What it confirms', 'What it does not confirm'],
            rows: [
              ['Online / Live', 'A current stream or heartbeat is available.', 'That detections, zones, or alerts are configured.'],
              ['Enabled', 'The configuration permits the item to run.', 'That its dependencies are currently healthy.'],
              ['Ready', 'The checks required for the stated workflow pass.', 'A guaranteed accuracy or site capacity.'],
              ['Inactive', 'The item is installed or configured but not currently active.', 'That it is broken or deleted.'],
              ['Offline', 'A current capture or service signal is missing.', 'The exact root cause without further checks.'],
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
                description: 'The current verified software and model support setup.',
                points: ['Normal card', 'Creation allowed', 'Commission before relying on it'],
              },
              {
                title: 'Upgrade Available',
                kicker: 'Detector change',
                description: 'The general workflow needs a stronger verified detector.',
                points: ['Card remains visible', 'Exact upgrade is explained', 'Server blocks premature setup'],
              },
              {
                title: 'Hardware Limited',
                kicker: 'Measured capacity',
                description: 'The workload exceeds the present accelerator or memory budget.',
                points: ['Hardware reason shown', 'No false install promise', 'Re-evaluate on a stronger host'],
              },
              {
                title: 'Module Required',
                kicker: 'Specialist dependency',
                description: 'A dedicated model, pipeline, license, or policy decision is missing.',
                points: ['Not blamed on hardware', 'General YOLO size cannot unlock it', 'Setup fails closed'],
              },
            ],
          },
          {
            type: 'callout',
            tone: 'warning',
            title: 'Greyed out does not mean defective',
            text:
              'A subdued, struck-through card advertises a supported Sentinel workflow while making the current boundary clear. Read the reason on the card: adding GPU memory cannot solve a missing specialist model or an unapproved biometric policy.',
          },
        ],
      },
      {
        id: 'confidence',
        title: 'Confidence is not certainty',
        blocks: [
          {
            type: 'paragraph',
            text:
              'A confidence value expresses how strongly the active model matched its learned visual pattern. It is not the probability that an event truly occurred, and values from different model families or classes are not automatically comparable. Tune thresholds with representative day, night, weather, angle, crowding, and obstruction conditions.',
          },
        ],
      },
    ],
    related: ['sentinel-overview', 'models-and-sizes', 'readiness-center'],
  },
  {
    id: 'navigation-and-access',
    category: 'start',
    title: 'Navigation, Roles & Safe Access',
    description:
      'Know where product areas live, why some links are absent, and how authorization affects controls.',
    readTime: 5,
    keywords: ['sidebar', 'navigation', 'role', 'admin', 'viewer', 'platform admin', 'access'],
    sections: [
      {
        id: 'navigation',
        title: 'The navigation groups',
        blocks: [
          {
            type: 'table',
            columns: ['Group', 'Purpose', 'Typical destinations'],
            rows: [
              ['Overview', 'Current operating picture', 'Dashboard, Live View, Daily Digest'],
              ['Intelligence', 'Review and investigate activity', 'Alerts, Incidents, Search, Analytics, Heat Map'],
              ['Operations', 'Run configured workflows', 'Parking, Plates, Faces, Schedules, Hotkeys, ROI'],
              ['System', 'Configure and understand Sentinel', 'Settings and Knowledge Base'],
            ],
          },
          {
            type: 'paragraph',
            text:
              'Desktop navigation can collapse to icons to create more workspace. On smaller screens, the bottom bar prioritizes common destinations and includes Knowledge Base access. Deep links remain protected by the same authenticated layout as the rest of the dashboard.',
          },
        ],
      },
      {
        id: 'roles',
        title: 'Roles and appliance authority',
        blocks: [
          {
            type: 'paragraph',
            text:
              'Tenant roles control business data and configuration within one customer boundary. Platform-administrator authority is separate and is required for appliance-wide actions such as installing and applying a detector. A disabled or read-only control can therefore be an intentional authorization boundary rather than an interface fault.',
          },
          {
            type: 'callout',
            tone: 'security',
            title: 'Least privilege is protective',
            text:
              'Use the least powerful account that can complete the task. Do not share administrator credentials, and do not treat browser visibility as authorization—the API checks permissions independently.',
          },
        ],
      },
    ],
    related: ['account-and-security', 'settings-map', 'status-language'],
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
          return block.items;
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
