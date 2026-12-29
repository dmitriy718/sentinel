export type EdgeLabVariantKey =
  | 'horizonsvc'
  | 'sentinel'
  | 'novahorizon'
  | 'nodeandbench';

export interface EdgeLabSku {
  id: string;
  name: string;
  hardware: string;
  priceRange: string;
  period: string;
  retailAnchor: string;
  badge?: string;
  highlight?: boolean;
  bullets: string[];
}

export interface EdgeLabMetric {
  value: string;
  label: string;
}

export interface EdgeLabEpisode {
  ep: string;
  title: string;
  angle: string;
  status: string;
}

export interface EdgeLabFaq {
  question: string;
  answer: string;
}

export interface EdgeLabVariantConfig {
  key: EdgeLabVariantKey;
  sourceTag: string;
  seoTitle: string;
  seoDescription: string;
  badge: string;
  badgeVariant: 'blue' | 'amber' | 'emerald';
  headline: string;
  subheadline: string;
  primaryCtaLabel: string;
  secondaryCtaLabel: string;
  secondaryCtaHref: string;
  secondaryCtaExternal?: boolean;
  stats: EdgeLabMetric[];
  spotlightTitle: string;
  spotlightSubtitle: string;
  runwayTitle: string;
  runwayBody: string;
  runwayPrimaryLabel: string;
  runwayPrimaryHref: string;
  formTitle: string;
  formSubtitle: string;
}

export const SENTINEL_GITHUB_URL = 'https://github.com/dmitriy718/sentinel';

export const EDGELAB_SKUS: EdgeLabSku[] = [
  {
    id: 'orin-nano-super',
    name: 'Jetson Orin Nano Super',
    hardware: 'JetPack 6.1 · 2 TB NVMe · CUDA / TensorRT',
    priceRange: '$149–$199',
    period: 'mo',
    retailAnchor: '$399 dev kit street price (before NVMe & PDU)',
    badge: 'Flagship',
    highlight: true,
    bullets: [
      'Dedicated physical board (zero shared tenancy)',
      'Real TensorRT .engine builds & CUDA regressions',
      '2 TB NVMe with LUKS-encrypted tenant cache',
      'Smart PDU / PoE++ hard reset on hung jobs',
    ],
  },
  {
    id: 'rpi5-8gb-ai-hat2',
    name: 'Pi 5 (8 GB) + AI HAT+ 2',
    hardware: 'Hailo-10H NPU · 40 TOPS INT4 · 8 GB NPU RAM',
    priceRange: '$99–$129',
    period: 'mo',
    retailAnchor: '~$375 board + HAT before storage & power',
    badge: 'Best NPU Value',
    bullets: [
      'Dedicated 8 GB LPDDR4X NPU RAM onboard',
      'HailoRT, .hef models, Qwen2.5-VL & Whisper tests',
      'USB 3.2 NVMe boot (no microSD CI wear)',
      'External PoE+ / smart PDU power-cycle ready',
    ],
  },
  {
    id: 'rpi5-16gb-ai-hat2',
    name: 'Pi 5 (16 GB) + AI HAT+ 2',
    hardware: '16 GB Host RAM + 8 GB Hailo-10H NPU RAM',
    priceRange: '$149–$179',
    period: 'mo',
    retailAnchor: '~$585 board + HAT before storage & power',
    bullets: [
      'Extra host RAM for heavy Docker & build pipelines',
      'Same dedicated Hailo-10H 40 TOPS INT4 silicon',
      'Optional pre-recorded RTSP replay test feed',
      'Full cryptographic wipe on cancellation',
    ],
  },
  {
    id: 'dual-vendor-bundle',
    name: 'Dual-Vendor Lab Bundle',
    hardware: 'Orin Nano Super + Pi 5 / AI HAT+ 2',
    priceRange: '$229–$269',
    period: 'mo',
    retailAnchor: 'Verify NVIDIA CUDA & Hailo NPU from one PR',
    badge: 'Multi-Target',
    bullets: [
      'Two isolated physical boards under one org',
      'Compare TensorRT vs. Hailo-10H FPS & latency',
      'Dedicated MediaMTX replay clip storage',
      'Priority founding pilot onboarding',
    ],
  },
];

export const SENTINEL_RTX_PROOF: EdgeLabMetric[] = [
  { value: '6 / 6', label: 'CUDA real_model gates passed' },
  { value: '14.62s', label: 'End-to-end GPU suite runtime' },
  { value: 'CUDA 13.0', label: 'PyTorch 2.14.1+cu130 runtime' },
  { value: '0', label: 'Live home cameras exposed' },
];

export const LATE_2026_PRICE_SHOWDOWN = [
  {
    board: 'Jetson Orin Nano Super',
    boardPrice: '$399 kit',
    notes: 'Up from $249 launch promo; native CUDA/TensorRT.',
  },
  {
    board: 'Pi 5 (8 GB) + AI HAT+ 2',
    boardPrice: '~$375 pair',
    notes: 'Best Hailo-10H build: NPU brings its own 8 GB RAM.',
  },
  {
    board: 'Pi 5 (16 GB) + AI HAT+ 2',
    boardPrice: '~$585 pair',
    notes: 'Pi 5 16 GB alone sits at $385 (>3× launch MSRP).',
  },
];

export const NODE_AND_BENCH_EPISODES: EdgeLabEpisode[] = [
  {
    ep: 'Ep 1',
    title: '$399 Orin Nano Super vs. $585 Pi 5 + AI HAT+ 2 vs. RTX 5060',
    angle: 'Real late-2026 street prices, power draw, FPS, and TensorRT vs. Hailo-10H friction.',
    status: 'Up next',
  },
  {
    ep: 'Ep 2',
    title: 'Turning a Lab Shelf Into Isolated Hardware CI',
    angle: '2 TB NVMe A/B rollback, VLAN firewalling, smart PDU resets, and synthetic RTSP replay.',
    status: 'Planned',
  },
  {
    ep: 'Ep 3',
    title: 'What Broke Running Open-Source Vision AI 72+ Hours Straight',
    angle: 'VRAM/thermal drift, real catches (PG17 + slim inference container bugs), Sentinel 4.5.',
    status: 'Planned',
  },
];

export const EDGELAB_FAQS: EdgeLabFaq[] = [
  {
    question: 'Do customer runners ever touch your live cameras or home network?',
    answer:
      'No — never. Each board sits on an isolated VLAN that blocks RFC1918 LAN ranges, Tailscale, and all physical cameras. The optional RTSP replay stream loops pre-recorded synthetic, stock, or customer-uploaded .mp4 test clips through MediaMTX.',
  },
  {
    question: 'Can anonymous public fork pull requests run on these boards?',
    answer:
      'No. Founding pilot boards are dedicated one-org-per-board for private repositories (with fork-workflow approval enforced). This eliminates shared bare-metal firmware risk and avoids noisy neighbors.',
  },
  {
    question: 'Why are these beta pilot slots instead of instant checkout?',
    answer:
      'Hardware pricing in late 2026 is steep, so we reserve boards based on confirmed pilots rather than buying shelves speculatively. Billing starts only after your dedicated board is online, isolated, and verified.',
  },
  {
    question: 'What happens to my Docker cache, models, and code if I cancel?',
    answer:
      'On cancellation we drop and rotate the LUKS encryption key on your cache volume, issue TRIM/blkdiscard, and restore the OS partition from a clean read-only golden image (or perform a full USB-C re-flash).',
  },
  {
    question: 'Why offer Pi 5 (8 GB) with AI HAT+ 2 alongside the 16 GB model?',
    answer:
      'The AI HAT+ 2 (Hailo-10H) carries 8 GB of its own dedicated LPDDR4X RAM onboard. Pairing it with the 8 GB Pi saves ~$210 in hardware cost per node with nearly identical NPU inference performance — reserving 16 GB host RAM for heavy Docker builds.',
  },
  {
    question: 'What is the SLA during the beta pilot?',
    answer:
      'Pilot slots are explicitly labeled beta with hardware power-cycle recovery and direct founder support, but not a datacenter uptime SLA yet. Colocation upgrades follow once initial founding cohorts settle in.',
  },
];

export const EDGELAB_VARIANTS: Record<EdgeLabVariantKey, EdgeLabVariantConfig> = {
  horizonsvc: {
    key: 'horizonsvc',
    sourceTag: 'edgelab_horizonsvc',
    seoTitle: 'EdgeLab CI — Dedicated Edge AI Hardware Runners',
    seoDescription:
      'Dedicated real-hardware GitHub Actions runners for NVIDIA Jetson Orin Nano Super and Raspberry Pi 5 + AI HAT+ 2 (Hailo-10H). Isolated VLAN, NVMe storage, zero live cameras.',
    badge: 'Horizon Services · Beta Pilot',
    badgeVariant: 'blue',
    headline: 'Dedicated real-hardware CI runners for Edge AI.',
    subheadline:
      'Stop taping a Jetson under a desk for PR checks. Connect your private GitHub repo to an isolated Jetson Orin Nano Super or Raspberry Pi 5 + AI HAT+ 2 with NVMe storage, hardware power-cycle recovery, and deterministic RTSP test replay.',
    primaryCtaLabel: 'Reserve a Pilot Slot',
    secondaryCtaLabel: 'See Sentinel Proof Case',
    secondaryCtaHref: '/sentinel/edgelab',
    stats: [
      { value: '1:1', label: 'Dedicated board per org' },
      { value: 'CUDA + NPU', label: 'Orin Nano Super & Hailo-10H' },
      { value: '0', label: 'Live cameras exposed' },
      { value: 'Beta', label: 'Billing starts when live' },
    ],
    spotlightTitle: 'Why real silicon beats cloud CI for Vision AI',
    spotlightSubtitle:
      'Cloud runners cannot compile TensorRT .engine binaries for Orin, exercise HailoRT .hef models, or catch CUDA runtime drift before hardware deploys. Sentinel 4.5 runs on this exact harness.',
    runwayTitle: 'Dogfooded on Sentinel 4.5 — open-source CUDA Vision AI',
    runwayBody:
      'Every EdgeLab CI design choice comes straight from operating Sentinel across x86 CUDA and Jetson ARM64: strict runtime separation, VRAM/thermal telemetry, and deterministic test clips.',
    runwayPrimaryLabel: 'Explore Sentinel Platform',
    runwayPrimaryHref: '/platform',
    formTitle: 'Reserve a founding pilot slot',
    formSubtitle:
      'No credit card required to join the pilot queue. We confirm hardware availability, VLAN isolation details, and provisioning timeline before billing begins.',
  },
  sentinel: {
    key: 'sentinel',
    sourceTag: 'edgelab_sentinel',
    seoTitle: 'Sentinel Hardware Lab & EdgeLab CI',
    seoDescription:
      'See how Sentinel 4.5 validates CUDA, TensorRT, pose, face, and GOP forensics models on real edge hardware — and reserve the same dedicated runner harness for your own repo.',
    badge: 'Sentinel 4.5 · Hardware Lab',
    badgeVariant: 'emerald',
    headline: 'How Sentinel 4.5 is tested on real edge silicon.',
    subheadline:
      'No mock GPUs and no hand-waving. Sentinel runs real PyTorch, ONNXRuntime-GPU, pose, risk, and provenance gates on physical NVIDIA hardware — and EdgeLab CI opens that exact isolated runner harness to your Vision-AI team.',
    primaryCtaLabel: 'Request the Same Runner Harness',
    secondaryCtaLabel: 'View Sentinel on GitHub',
    secondaryCtaHref: SENTINEL_GITHUB_URL,
    secondaryCtaExternal: true,
    stats: SENTINEL_RTX_PROOF,
    spotlightTitle: 'Real bugs caught on real hardware before release',
    spotlightSubtitle:
      'Running actual container images against CUDA and live PostgreSQL 17 caught issues CPU unit tests never saw — including a top-level FastAPI import breaking the slim GPU inference container and asyncpg multi-statement trigger DDL.',
    runwayTitle: 'Evaluating Sentinel for your cameras or site?',
    runwayBody:
      'EdgeLab CI handles automated hardware CI for engineering teams. If you want Sentinel running locally on your own USB or RTSP cameras, explore the full platform or book a site demo.',
    runwayPrimaryLabel: 'Explore Sentinel Platform',
    runwayPrimaryHref: '/platform',
    formTitle: 'Bring this harness to your own Edge-AI repo',
    formSubtitle:
      'Tell us which target board and frameworks (TensorRT, DeepStream, ONNXRuntime, HailoRT, ROS 2) you need tested. Billing starts only after your board is live.',
  },
  novahorizon: {
    key: 'novahorizon',
    sourceTag: 'edgelab_novahorizon',
    seoTitle: 'EdgeLab CI by Horizon — Turnkey Edge AI Lab Access',
    seoDescription:
      'Avoid peak 2026 RAM-shortage CapEx. Rent dedicated Jetson Orin Nano Super and Hailo-10H CI nodes managed by Horizon Services with clean isolation and fast pilot onboarding.',
    badge: 'Via NovaHorizon · Turnkey Lab Access',
    badgeVariant: 'blue',
    headline: 'Skip peak hardware CapEx. Ship on real edge silicon.',
    subheadline:
      'With late-2026 board prices surging past $399–$585 before storage and power, buying a lab rack for occasional builds hurts. Get a dedicated, pre-wired Orin Nano Super or Pi 5 + AI HAT+ 2 runner managed end-to-end by Horizon Services.',
    primaryCtaLabel: 'Join the Beta Pilot',
    secondaryCtaLabel: 'Explore Sentinel AI',
    secondaryCtaHref: '/platform',
    stats: [
      { value: '$0', label: 'Upfront board CapEx' },
      { value: 'Private', label: 'Per-tenant VLAN isolation' },
      { value: 'Flexible', label: 'Cancel anytime + full wipe' },
      { value: '2026', label: 'Live beta pilot cohort' },
    ],
    spotlightTitle: 'Turnkey infrastructure for teams shipping edge products',
    spotlightSubtitle:
      'Power-cycle recovery, NVMe wear management, synthetic RTSP replay, and OS rollbacks stay handled so your engineers spend time shipping models — not rebooting dev kits.',
    runwayTitle: 'Powered by the same stack running Sentinel 4.5',
    runwayBody:
      'NovaHorizon connects operators to Horizon Services’ production tools — from EdgeLab CI hardware runners to Sentinel, our local-first GPU camera intelligence platform.',
    runwayPrimaryLabel: 'See Sentinel Pricing',
    runwayPrimaryHref: '/pricing',
    formTitle: 'Book a turnkey hardware pilot',
    formSubtitle:
      'Share your team size and target edge architecture. We’ll reply with exact availability and beta pricing before anything is billed.',
  },
  nodeandbench: {
    key: 'nodeandbench',
    sourceTag: 'edgelab_nodeandbench',
    seoTitle: 'EdgeLab CI — From the Node & Bench Series',
    seoDescription:
      'Benchmarks, real late-2026 hardware pricing, and dedicated beta runners straight from the Node & Bench YouTube build series (Orin Nano Super, Pi 5 + AI HAT+ 2, Sentinel 4.5).',
    badge: 'Node & Bench · From the Series',
    badgeVariant: 'amber',
    headline: 'Real boards. Real watts. Zero cloud hand-waving.',
    subheadline:
      'Welcome from Node & Bench. Every benchmark in our 3-part Edge AI showdown runs on the exact same isolated lab shelf powering Sentinel 4.5 — and founding viewers can reserve a dedicated runner slot on it.',
    primaryCtaLabel: 'Claim a Viewer Pilot Slot',
    secondaryCtaLabel: 'Star Sentinel on GitHub',
    secondaryCtaHref: SENTINEL_GITHUB_URL,
    secondaryCtaExternal: true,
    stats: [
      { value: '$399', label: 'Orin Nano Super kit price' },
      { value: '$375', label: 'Pi 5 8 GB + AI HAT+ 2 pair' },
      { value: '$585', label: 'Pi 5 16 GB + AI HAT+ 2 pair' },
      { value: '3 Parts', label: 'Benchmark & CI build series' },
    ],
    spotlightTitle: '3-Part Node & Bench Series Roadmap',
    spotlightSubtitle:
      'Every episode ships real FPS, thermal, wattage, and failure logs — never sponsored fluff or theoretical TOPS slides.',
    runwayTitle: 'Follow the real workload: Sentinel 4.5 (AGPL-3.0)',
    runwayBody:
      'All benchmarks run our open-source CUDA Vision-AI stack end-to-end: YOLO, ByteTrack, YuNet/SFace, Early Warning pose, and GOP provenance.',
    runwayPrimaryLabel: 'See Sentinel Platform',
    runwayPrimaryHref: '/platform',
    formTitle: 'Reserve a board from the bench',
    formSubtitle:
      'Want a dedicated Orin Nano Super or Pi 5 + AI HAT+ 2 wired straight to your private GitHub repo? Drop your build target below — beta billing only starts once your board is live.',
  },
};

const VALID_VARIANT_SET = new Set<EdgeLabVariantKey>([
  'horizonsvc',
  'sentinel',
  'novahorizon',
  'nodeandbench',
]);

function normalizeToken(raw: string | null | undefined): string {
  if (!raw) return '';
  return raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9_-]/g, '')
    .slice(0, 48);
}

export function resolveEdgeLabVariant(
  search: string,
  hostname = '',
  defaultVariant: EdgeLabVariantKey = 'horizonsvc',
): EdgeLabVariantKey {
  const params = new URLSearchParams(search);
  const explicit = normalizeToken(params.get('variant'));
  if (VALID_VARIANT_SET.has(explicit as EdgeLabVariantKey)) {
    return explicit as EdgeLabVariantKey;
  }

  const ref = normalizeToken(params.get('ref'));
  if (ref.includes('nodeandbench') || ref.includes('benchandnode')) {
    return 'nodeandbench';
  }
  if (ref.includes('novahorizon')) {
    return 'novahorizon';
  }
  if (ref.includes('sentinel')) {
    return 'sentinel';
  }
  if (ref.includes('horizonsvc') || ref === 'edgelab_sub') {
    return 'horizonsvc';
  }

  const host = hostname.trim().toLowerCase();
  if (host.includes('nodeandbench') || host.includes('benchandnode')) {
    return 'nodeandbench';
  }
  if (host.includes('novahorizon')) {
    return 'novahorizon';
  }
  if (host.includes('sentinel')) {
    return 'sentinel';
  }

  return defaultVariant;
}

export function sanitizeRefSource(
  search: string,
  variant: EdgeLabVariantKey,
): string {
  const params = new URLSearchParams(search);
  const ref = normalizeToken(params.get('ref'));
  if (ref) {
    return `edgelab_${ref}`.slice(0, 64);
  }
  return EDGELAB_VARIANTS[variant].sourceTag;
}
