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
    hardware: 'JetPack 6.1 · 500 GB–1 TB NVMe · 33.5T dense (67T sparse) INT8',
    priceRange: '$299–$399',
    period: 'mo',
    retailAnchor: '$249 MSRP / $399–$500+ street · 3-mo prepay + $250 setup',
    badge: 'Flagship B2B',
    highlight: true,
    bullets: [
      'Single-tenant board (trusted private repos only)',
      'Real TensorRT .engine builds & CUDA regressions',
      '500 GB–1 TB NVMe with full luksFormat between tenants',
      '19V AC + IP-switched smart PDU hard-reset recovery',
    ],
  },
  {
    id: 'rpi5-8gb-ai-hat2',
    name: 'Pi 5 (8 GB) + AI HAT+ 2',
    hardware: 'Hailo-10H NPU · 40 TOPS INT4 · 8 GB NPU RAM',
    priceRange: '$199–$249',
    period: 'mo',
    retailAnchor: '$375 board + HAT ($175 + $200) · 3-mo prepay + $250 setup',
    badge: 'Best NPU Value',
    bullets: [
      'Dedicated 8 GB LPDDR4X NPU RAM (PCIe Gen3 x1)',
      'HailoRT, .hef models, Qwen2.5-VL & Whisper tests',
      'USB 3.0 5 Gbps NVMe boot (RTL9210B / unmap verified)',
      '802.3at PoE+ (5V/5A PD) + power-cycle recovery',
    ],
  },
  {
    id: 'rpi5-16gb-ai-hat2',
    name: 'Pi 5 (16 GB) + AI HAT+ 2',
    hardware: '16 GB Host RAM + 8 GB Hailo-10H NPU RAM',
    priceRange: '$299–$349',
    period: 'mo',
    retailAnchor: '$585 board + HAT (purchased post-deposit only)',
    bullets: [
      'Extra host RAM for heavy Docker & build pipelines',
      'Same dedicated Hailo-10H 40 TOPS INT4 silicon',
      'Optional pre-recorded synthetic RTSP replay feed',
      'Full luksFormat + verified unmap teardown (see limits)',
    ],
  },
  {
    id: 'dual-vendor-bundle',
    name: 'Dual-Vendor Lab Bundle',
    hardware: 'Orin Nano Super + Pi 5 / AI HAT+ 2',
    priceRange: '$499–$599',
    period: 'mo',
    retailAnchor: 'CUDA + Hailo NPU · 3-mo prepay + $250 setup',
    badge: 'Multi-Target',
    bullets: [
      'Two single-tenant boards under one org',
      'Compare TensorRT vs. Hailo-10H FPS & latency',
      'Dedicated MediaMTX synthetic replay clip storage',
      'Max 3 founding seats · direct founder onboarding',
    ],
  },
];

export const SENTINEL_RTX_PROOF: EdgeLabMetric[] = [
  { value: '6 / 6', label: 'CUDA real_model gates passed' },
  { value: '14.62s', label: 'End-to-end GPU suite runtime' },
  { value: '35.05h', label: 'Cleanest soak (140 probes, 0 fails)' },
  { value: '0', label: 'Live home cameras exposed' },
];

export const LATE_2026_PRICE_SHOWDOWN = [
  {
    board: 'Jetson Orin Nano Super',
    boardPrice: '$399–$500+ kit',
    notes: '$249 official MSRP; tight stock. 33.5T dense / 67T sparse INT8.',
  },
  {
    board: 'Pi 5 (8 GB) + AI HAT+ 2',
    boardPrice: '$375 pair',
    notes: '$175 board + $200 HAT. 40T INT4, dedicated 8 GB NPU RAM.',
  },
  {
    board: 'Pi 5 (16 GB) + AI HAT+ 2',
    boardPrice: '$585 pair',
    notes: '$385 bare 16 GB board (>3.2× $120 Jan 2025 MSRP) + $200 HAT.',
  },
];

export const NODE_AND_BENCH_EPISODES: EdgeLabEpisode[] = [
  {
    ep: 'Ep 1',
    title: "Don't Buy the $385 Pi 5 (Spend $10 Less)",
    angle: 'Late-2026 street prices, real AC wall watts, PCIe Gen3 x1 flag, and USB-NVMe HMB trap.',
    status: 'Filming Jan 1',
  },
  {
    ep: 'Ep 2',
    title: 'My Local Camera AI Crashed (35.05h RTX 5060 Log)',
    angle: 'FastAPI slim-container crash, PG17 DDL bug, 7,069.8 MB VRAM drift, and 14.62s CUDA gate.',
    status: 'Next up',
  },
  {
    ep: 'Ep 3',
    title: "This $80 PoE Switch Can't Run 4 AI Boards (60W)",
    angle: 'EBP15 802.3at limit, Orin 19V PDU fix, 600 mA USB clamp, IPv4/IPv6 firewall, and luksFormat caveats.',
    status: 'Planned',
  },
];

export const EDGELAB_FAQS: EdgeLabFaq[] = [
  {
    question: 'Do customer runners ever touch live cameras or a home LAN?',
    answer:
      'No live physical cameras are ever attached — optional RTSP replay loops pre-recorded synthetic, stock, or customer-uploaded .mp4 clips through MediaMTX. Runners sit behind an upstream default-deny IPv4+IPv6 firewall and lab VLAN (blocking RFC1918, SLAAC/RA, mDNS, switch management, and peer boards). Treat it as a best-effort isolated lab beta, not a certified enterprise datacenter.',
  },
  {
    question: 'Can anonymous public fork PRs or untrusted multi-tenant jobs run here?',
    answer:
      'No. Founding seats are single-tenant, one board per org, for trusted private repositories with fork approval enforced. On bare-metal Pi 5 (SPI EEPROM) and Orin (QSPI NOR flash), a root-level job can tamper with bootloader firmware, so these nodes are not pitched for hostile untrusted multi-tenancy.',
  },
  {
    question: 'How does the teardown wipe work when a pilot cancels?',
    answer:
      'We run a full luksFormat (destroying the old master DEK — never just luksChangeKey) plus TRIM/blkdiscard on verified RTL9210B/ASM2362 bridges with provisioning_mode=unmap, then re-image the OS partition. Caveat: SSD wear-leveling keeps off-LBA pages and SPI/QSPI flash is not cryptographically erased without reflash or secure boot.',
  },
  {
    question: 'Why 3-month prepay + $250 setup instead of $99 month-to-month?',
    answer:
      'Late-2026 RAM hikes pushed bare hardware up sharply ($385 16 GB Pi 5, $399–$500+ Orin). Month-to-month at $99–$199 loses money after NVMe, switch/rack amortization, fiber/IP, depreciation, and support hours. Founding seats (capped at 3) use 3-month prepay + $250 setup so boards are reserved for real B2B teams comparing against $150/hr engineer setup time.',
  },
  {
    question: 'Why offer Pi 5 (8 GB) with AI HAT+ 2 alongside the 16 GB model?',
    answer:
      'The AI HAT+ 2 ($200 MSRP, Hailo-10H) brings 8 GB of its own dedicated LPDDR4X RAM onboard. Pairing it with the $175 8 GB Pi 5 ($375 total) saves $210 vs. the 16 GB model ($585 total) with nearly the same NPU inference ceiling — reserving 16 GB host RAM strictly for heavy Docker builds (purchased post-deposit).',
  },
  {
    question: 'What is the SLA and relationship with Node & Bench?',
    answer:
      'Beta slots are AS-IS with no uptime SLA (see Terms of Service for AUP banning crypto-mining, scanning, DDoS, and malware). Disclosure: I own both Node & Bench and Horizon Services (Sentinel & EdgeLab). No card is charged until availability and written terms are confirmed.',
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
      'With late-2026 board prices hitting $375–$585+ before NVMe, cooling, and PDU, buying dev kits for occasional builds hurts. Reserve 1 of 3 founding single-tenant Orin Nano Super or Pi 5 + AI HAT+ 2 slots from Horizon Services (3-mo prepay + $250 setup).',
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
      'Welcome from Node & Bench. Disclosure: I own both Node & Bench and Horizon Services (EdgeLab & Sentinel). Every benchmark runs on the same lab bench — founding B2B teams can request 1 of 3 single-tenant beta pilot slots below.',
    primaryCtaLabel: 'Claim a Viewer Pilot Slot',
    secondaryCtaLabel: 'Star Sentinel on GitHub',
    secondaryCtaHref: SENTINEL_GITHUB_URL,
    secondaryCtaExternal: true,
    stats: [
      { value: '$399+', label: 'Orin Nano Super street ($249 MSRP)' },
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
