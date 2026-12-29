import { useState, useMemo } from 'react';
import { Link, useLocation } from 'react-router-dom';
import {
  ArrowRight,
  Ban,
  Building2,
  Check,
  CheckCircle2,
  Cpu,
  ExternalLink,
  HardDrive,
  Lock,
  Minus,
  Play,
  Plus,
  Power,
  Server,
  Shield,
  Terminal,
  VideoOff,
  Youtube,
} from 'lucide-react';
import { SEO, FAQSchema } from '@/components/SEO';
import { EdgeLabPilotForm } from '@/components/forms/EdgeLabPilotForm';
import {
  EDGELAB_FAQS,
  EDGELAB_SKUS,
  EDGELAB_VARIANTS,
  LATE_2026_PRICE_SHOWDOWN,
  NODE_AND_BENCH_EPISODES,
  SENTINEL_GITHUB_URL,
  SENTINEL_RTX_PROOF,
  resolveEdgeLabVariant,
  sanitizeRefSource,
  type EdgeLabVariantKey,
} from '@/data/edgelabVariants';
import { cn } from '@/lib/utils';

interface EdgeLabProps {
  defaultVariant?: EdgeLabVariantKey;
}

const ISOLATION_GUARANTEES = [
  {
    icon: Shield,
    title: 'Single-Tenant Beta Hardware',
    body: 'One org per physical board for trusted private repos only (no anonymous public forks; SPI/QSPI flash limits untrusted multi-tenancy).',
  },
  {
    icon: Lock,
    title: 'Lab VLAN + IPv4/IPv6 Firewall',
    body: 'Upstream default-deny IPv4+IPv6 firewall blocks RFC1918, SLAAC/RA, mDNS, switch GUI, and peer boards (best-effort lab beta, not certified DC).',
  },
  {
    icon: VideoOff,
    title: 'Zero Live Cameras',
    body: 'Optional RTSP test feeds loop pre-recorded synthetic, stock, or customer-uploaded .mp4 clips via MediaMTX — never physical cameras.',
  },
  {
    icon: Power,
    title: 'Smart PDU / PoE+ Recovery',
    body: '2× Pi 5 + AI HAT+ 2 use EBP15 802.3at PoE+ (60W total); Orin Nano Super uses 19V AC + IP-switched smart PDU for hard-reset recovery.',
  },
  {
    icon: HardDrive,
    title: 'Full luksFormat Teardown',
    body: 'On churn we run full luksFormat (new master DEK) + verified RTL9210B/ASM2362 unmap/TRIM. Note SSD wear-leveling and SPI/QSPI persistence limits.',
  },
  {
    icon: Cpu,
    title: 'Deterministic PR Telemetry',
    body: 'Capture build duration, inference FPS, peak VRAM, GPU temperature, and AC wall watts directly inside CI artifacts.',
  },
];

const EDITION_TABS: {
  key: EdgeLabVariantKey;
  label: string;
  to: string;
  icon: typeof Server;
}[] = [
  {
    key: 'horizonsvc',
    label: 'Horizon B2B',
    to: '/edgelab?variant=horizonsvc',
    icon: Building2,
  },
  {
    key: 'sentinel',
    label: 'Sentinel Ops',
    to: '/sentinel/edgelab?variant=sentinel',
    icon: Terminal,
  },
  {
    key: 'novahorizon',
    label: 'NovaHorizon',
    to: '/edgelab?variant=novahorizon',
    icon: Server,
  },
  {
    key: 'nodeandbench',
    label: 'Node & Bench',
    to: '/edgelab?variant=nodeandbench',
    icon: Youtube,
  },
];

const PROCUREMENT_STEPS = [
  { step: '01', title: 'Reserve Slot', body: 'Pick target silicon & private repo workload. No card charged yet.' },
  { step: '02', title: 'Confirm Terms', body: '3-mo prepay + $250 setup (3 founding seats); sign beta AUP.' },
  { step: '03', title: 'Lab Provision', body: 'IPv4/IPv6 firewall, lab VLAN, luksFormat NVMe & optional .mp4 replay.' },
  { step: '04', title: 'Verify Online', body: 'Smoke-test your runner against real silicon before start date.' },
];

const BENCH_HARDWARE_NOTES = [
  'ASUS EBP15 is 4× 802.3af/at PoE+ only (60W total, zero 802.3bt) — safely powers 2× Pi 5 + AI HAT+ 2 (~40–50W). Orin stays on 19V AC + smart PDU.',
  'Pi 5 AI HAT+ 2 takes the lone PCIe lane (set dtparam=pciex1_gen=3) and blocks PoE+ HATs. Verify 5V/5A PD or usb_max_current_enable=1 (600 mA trap).',
  'Pi 5 USB is 5 Gbps (~400–450 MB/s) and drops DRAM-less HMB. Use verified RTL9210B/ASM2362 bridges + provisioning_mode=unmap and 500 GB–1 TB NVMe.',
];

interface ThemeStyles {
  root: string;
  heroBg: string;
  heroHeading: string;
  heroSub: string;
  heroBadge: string;
  heroStatBorder: string;
  heroStatVal: string;
  heroStatLbl: string;
  primaryBtn: string;
  secondaryBtn: string;
  runwaySecondaryBtn: string;
  switcherBar: string;
  switcherLabel: string;
  tabIdle: string;
  tabActive: string;
  sectionAlt: string;
  sectionMain: string;
  kicker: string;
  h2: string;
  body: string;
  muted: string;
  card: string;
  cardHighlight: string;
  cardTitle: string;
  cardPrice: string;
  cardBadge: string;
  cardBadgeHighlight: string;
  cardBtn: string;
  checkIcon: string;
  iconBox: string;
  iconColor: string;
  runwayBg: string;
  runwayBadge: string;
  runwayTitle: string;
  runwayBody: string;
  faqRow: string;
  faqBtn: string;
  faqIcon: string;
}

const THEME_STYLES: Record<EdgeLabVariantKey, ThemeStyles> = {
  horizonsvc: {
    root: 'edgelab-theme-horizonsvc bg-[#FAFBFC] text-slate-800',
    heroBg: 'edgelab-bg-horizonsvc text-white',
    heroHeading: 'font-display text-white text-[clamp(2.35rem,3.9vw,3.75rem)] leading-[1.06]',
    heroSub: 'text-slate-300',
    heroBadge: 'border-blue-400/40 bg-blue-500/15 text-blue-200',
    heroStatBorder: 'border-white/15',
    heroStatVal: 'text-white',
    heroStatLbl: 'text-slate-300',
    primaryBtn: 'bg-blue-600 text-white hover:bg-blue-500 shadow-glow-blue',
    secondaryBtn:
      'border border-white/25 text-white hover:bg-white/10 hover:border-white/50',
    runwaySecondaryBtn:
      'border border-white/25 text-white hover:bg-white/10 hover:border-white/50',
    switcherBar: 'bg-slate-900 border-b border-slate-800',
    switcherLabel: 'text-slate-400',
    tabIdle: 'text-slate-300 border-transparent hover:bg-slate-800 hover:text-white',
    tabActive: 'bg-blue-600 text-white border-blue-400',
    sectionAlt: 'bg-slate-100 border-y border-slate-200',
    sectionMain: 'bg-white',
    kicker: 'text-blue-700',
    h2: 'font-display text-slate-900',
    body: 'text-slate-600',
    muted: 'text-slate-500',
    card: 'bg-white border border-slate-200 shadow-card rounded-2xl',
    cardHighlight: 'border-2 border-blue-600 shadow-glow-blue',
    cardTitle: 'font-heading text-slate-900',
    cardPrice: 'font-display text-slate-900',
    cardBadge: 'bg-slate-100 text-slate-700 border-slate-300',
    cardBadgeHighlight: 'bg-blue-600 text-white border-blue-600',
    cardBtn: 'border border-slate-300 bg-slate-100 text-slate-800 hover:bg-slate-200 hover:border-slate-400',
    checkIcon: 'text-blue-600',
    iconBox: 'bg-blue-50 border border-blue-100 rounded-xl',
    iconColor: 'text-blue-600',
    runwayBg: 'bg-slate-900 text-white',
    runwayBadge: 'bg-blue-500/15 border-blue-400/35 text-blue-200',
    runwayTitle: 'font-display text-white',
    runwayBody: 'text-slate-300',
    faqRow: 'bg-white border border-slate-200 rounded-xl',
    faqBtn: 'text-slate-900 hover:bg-slate-50',
    faqIcon: 'text-blue-600',
  },
  sentinel: {
    root: 'edgelab-theme-sentinel bg-[#070d0b] text-slate-100',
    heroBg: 'edgelab-bg-sentinel text-emerald-50 border-b border-emerald-500/20',
    heroHeading: 'font-mono font-bold tracking-tight text-emerald-50 text-[clamp(2.15rem,3.4vw,3.3rem)] leading-[1.08]',
    heroSub: 'text-slate-300',
    heroBadge: 'border-emerald-400/40 bg-emerald-500/10 text-emerald-300 font-mono',
    heroStatBorder: 'border-emerald-500/20',
    heroStatVal: 'text-emerald-300 font-mono',
    heroStatLbl: 'text-slate-400 font-mono uppercase text-[10px] tracking-wider',
    primaryBtn: 'bg-emerald-500 text-slate-950 hover:bg-emerald-400 font-bold',
    secondaryBtn:
      'border border-emerald-400/40 text-emerald-200 hover:bg-emerald-500/15',
    runwaySecondaryBtn:
      'border border-emerald-400/40 text-emerald-200 hover:bg-emerald-500/15',
    switcherBar: 'bg-[#050a08] border-b border-emerald-500/20',
    switcherLabel: 'text-emerald-400/80 font-mono',
    tabIdle:
      'text-slate-300 border-transparent hover:bg-emerald-950/60 hover:text-emerald-200',
    tabActive: 'bg-emerald-500 text-slate-950 border-emerald-300 font-bold',
    sectionAlt: 'bg-[#0a1410] border-y border-emerald-500/20',
    sectionMain: 'bg-[#070d0b]',
    kicker: 'text-emerald-400 font-mono',
    h2: 'font-mono font-bold tracking-tight text-emerald-50',
    body: 'text-slate-300',
    muted: 'text-slate-400',
    card: 'bg-[#0c1612] border border-emerald-500/25 rounded-xl',
    cardHighlight: 'border-2 border-emerald-400 shadow-[0_0_28px_rgba(16,185,129,0.16)]',
    cardTitle: 'font-mono text-emerald-50',
    cardPrice: 'font-mono font-bold text-emerald-300',
    cardBadge: 'bg-emerald-950 text-emerald-300 border-emerald-500/35 font-mono',
    cardBadgeHighlight: 'bg-emerald-500 text-slate-950 border-emerald-400 font-mono',
    cardBtn: 'border border-emerald-500/40 bg-emerald-950/70 text-emerald-200 hover:bg-emerald-900 font-mono',
    checkIcon: 'text-emerald-400',
    iconBox: 'bg-emerald-950 border border-emerald-500/30 rounded-lg',
    iconColor: 'text-emerald-400',
    runwayBg: 'bg-[#0a1410] border-y border-emerald-500/25 text-emerald-50',
    runwayBadge: 'bg-emerald-500/15 border-emerald-400/40 text-emerald-300 font-mono',
    runwayTitle: 'font-mono font-bold text-emerald-50',
    runwayBody: 'text-slate-300',
    faqRow: 'bg-[#0c1612] border border-emerald-500/25 rounded-xl',
    faqBtn: 'text-emerald-50 hover:bg-emerald-950/60',
    faqIcon: 'text-emerald-400',
  },
  novahorizon: {
    root: 'edgelab-theme-novahorizon bg-[#f8f7f4] text-slate-800',
    heroBg: 'edgelab-bg-novahorizon text-indigo-950 border-b border-indigo-200/70',
    heroHeading: 'font-display text-indigo-950 text-[clamp(2.35rem,3.8vw,3.6rem)] leading-[1.07]',
    heroSub: 'text-slate-700',
    heroBadge: 'border-indigo-300 bg-indigo-100 text-indigo-900',
    heroStatBorder: 'border-indigo-200',
    heroStatVal: 'text-indigo-900',
    heroStatLbl: 'text-slate-600',
    primaryBtn: 'bg-indigo-700 text-white hover:bg-indigo-600 shadow-elevated',
    secondaryBtn:
      'border border-indigo-300 bg-white text-indigo-900 hover:bg-indigo-50',
    runwaySecondaryBtn:
      'border border-indigo-300/40 text-indigo-100 hover:bg-white/10',
    switcherBar: 'bg-[#efeee9] border-b border-indigo-200/70',
    switcherLabel: 'text-indigo-900/70',
    tabIdle:
      'text-slate-700 border-transparent hover:bg-white hover:text-indigo-950',
    tabActive: 'bg-indigo-700 text-white border-indigo-800',
    sectionAlt: 'bg-[#f1efe9] border-y border-indigo-200/60',
    sectionMain: 'bg-[#f8f7f4]',
    kicker: 'text-indigo-700',
    h2: 'font-display text-indigo-950',
    body: 'text-slate-700',
    muted: 'text-slate-600',
    card: 'bg-[#fffefb] border border-indigo-200/80 shadow-card rounded-3xl',
    cardHighlight: 'border-2 border-indigo-700 shadow-elevated',
    cardTitle: 'font-heading text-indigo-950',
    cardPrice: 'font-display text-indigo-900',
    cardBadge: 'bg-amber-50 text-amber-800 border-amber-300',
    cardBadgeHighlight: 'bg-indigo-700 text-white border-indigo-700',
    cardBtn: 'border border-indigo-200 bg-indigo-50 text-indigo-900 hover:bg-indigo-100 hover:border-indigo-300',
    checkIcon: 'text-indigo-700',
    iconBox: 'bg-indigo-50 border border-indigo-200 rounded-2xl',
    iconColor: 'text-indigo-700',
    runwayBg: 'bg-indigo-950 text-indigo-50',
    runwayBadge: 'bg-amber-400/15 border-amber-300/40 text-amber-200',
    runwayTitle: 'font-display text-white',
    runwayBody: 'text-indigo-100',
    faqRow: 'bg-[#fffefb] border border-indigo-200/80 rounded-2xl',
    faqBtn: 'text-indigo-950 hover:bg-indigo-50/60',
    faqIcon: 'text-indigo-700',
  },
  nodeandbench: {
    root: 'edgelab-theme-nodeandbench bg-[#111113] text-zinc-100',
    heroBg: 'edgelab-bg-nodeandbench text-amber-50 border-b border-amber-500/30',
    heroHeading:
      'font-heading font-black uppercase tracking-tight text-white text-[clamp(2.1rem,3.35vw,3.2rem)] leading-[1.05]',
    heroSub: 'text-zinc-300',
    heroBadge: 'border-amber-400/50 bg-amber-400 text-slate-950 font-extrabold',
    heroStatBorder: 'border-amber-500/30',
    heroStatVal: 'text-amber-400 font-mono font-bold',
    heroStatLbl: 'text-zinc-400 font-mono uppercase text-[10px] tracking-wider',
    primaryBtn: 'bg-amber-400 text-slate-950 hover:bg-amber-300 font-extrabold',
    secondaryBtn:
      'border border-amber-400/50 text-amber-200 hover:bg-amber-400/15 font-bold',
    runwaySecondaryBtn:
      'border border-amber-400/50 text-amber-200 hover:bg-amber-400/15 font-bold',
    switcherBar: 'bg-[#09090b] border-b border-amber-500/25',
    switcherLabel: 'text-amber-400 font-mono',
    tabIdle:
      'text-zinc-300 border-transparent hover:bg-zinc-800 hover:text-amber-200',
    tabActive: 'bg-amber-400 text-slate-950 border-amber-300 font-extrabold',
    sectionAlt: 'bg-[#18181b] border-y border-amber-500/20',
    sectionMain: 'bg-[#111113]',
    kicker: 'text-amber-400 font-mono',
    h2: 'font-heading font-black uppercase tracking-tight text-white',
    body: 'text-zinc-300',
    muted: 'text-zinc-400',
    card: 'bg-[#18181b] border border-zinc-700 rounded-lg',
    cardHighlight:
      'border-2 border-amber-400 shadow-[0_0_28px_rgba(245,158,11,0.16)]',
    cardTitle: 'font-heading font-bold uppercase tracking-wide text-white',
    cardPrice: 'font-mono font-extrabold text-amber-400',
    cardBadge: 'bg-zinc-800 text-amber-300 border-amber-500/35 font-mono',
    cardBadgeHighlight: 'bg-amber-400 text-slate-950 border-amber-300 font-mono font-extrabold',
    cardBtn: 'border border-amber-400/40 bg-zinc-800 text-amber-200 hover:bg-zinc-700 hover:border-amber-400 font-mono font-bold',
    checkIcon: 'text-amber-400',
    iconBox: 'bg-amber-400/10 border border-amber-400/35 rounded-md',
    iconColor: 'text-amber-400',
    runwayBg: 'bg-[#18181b] border-y border-amber-500/30 text-white',
    runwayBadge: 'bg-amber-400/15 border-amber-400/40 text-amber-300 font-mono',
    runwayTitle: 'font-heading font-black uppercase text-white',
    runwayBody: 'text-zinc-300',
    faqRow: 'bg-[#18181b] border border-zinc-700 rounded-lg',
    faqBtn: 'text-white hover:bg-zinc-800',
    faqIcon: 'text-amber-400',
  },
};

/* ----- Variant-Specific Hero Visual Panels ----- */

function HorizonVlanPanel() {
  return (
    <div
      aria-label="Isolated tenant VLAN diagram"
      className="rounded-2xl border border-blue-400/25 bg-slate-900/80 backdrop-blur p-6 shadow-2xl"
    >
      <div className="flex items-center justify-between text-xs font-mono text-blue-200 mb-4 pb-3 border-b border-white/10">
        <span>TOPOLOGY · PER-TENANT VLAN</span>
        <span className="inline-flex items-center gap-1.5 text-emerald-300">
          <CheckCircle2 size={13} /> ISOLATED
        </span>
      </div>
      <div className="space-y-3 text-xs font-mono">
        <div className="rounded-lg border border-blue-400/30 bg-blue-500/10 px-3.5 py-2.5 flex items-center justify-between">
          <span className="text-white">GitHub Actions (Private Repo)</span>
          <span className="text-blue-300">HTTPS :443</span>
        </div>
        <div className="flex justify-center text-blue-400">↓ outbound only</div>
        <div className="rounded-lg border border-slate-600 bg-slate-800/80 p-3.5 space-y-2">
          <div className="text-[11px] uppercase tracking-wider text-slate-300">
            Best-Effort Lab VLAN + IPv4/IPv6 FW
          </div>
          <div className="grid grid-cols-2 gap-2">
            <div className="rounded border border-blue-400/30 bg-slate-900 px-2.5 py-2 text-blue-100">
              Orin Nano Super
              <div className="text-[10px] text-slate-400">19V PDU · luksFormat</div>
            </div>
            <div className="rounded border border-blue-400/30 bg-slate-900 px-2.5 py-2 text-blue-100">
              Pi 5 + AI HAT+ 2
              <div className="text-[10px] text-slate-400">Hailo-10H · 40T INT4</div>
            </div>
          </div>
        </div>
        <div className="rounded-lg border border-red-400/35 bg-red-500/10 px-3.5 py-2 flex items-center justify-between text-red-200">
          <span className="inline-flex items-center gap-1.5">
            <Ban size={13} /> Home LAN / Live Cameras / Peers
          </span>
          <span>DROP</span>
        </div>
      </div>
    </div>
  );
}

function SentinelTerminalPanel() {
  return (
    <div
      aria-label="Sentinel RTX 5060 real_model CI output"
      className="rounded-xl border border-emerald-500/40 bg-[#040907] shadow-[0_0_50px_rgba(16,185,129,0.12)] overflow-hidden"
    >
      <div className="flex items-center justify-between px-4 py-2.5 bg-emerald-950/60 border-b border-emerald-500/30 text-[11px] font-mono text-emerald-300">
        <span className="inline-flex items-center gap-2">
          <Terminal size={13} /> homeserv · RTX 5060 · sentinel-inference:4.5.0
        </span>
        <span>exit 0</span>
      </div>
      <div className="p-5 font-mono text-[11px] sm:text-xs leading-relaxed space-y-1.5 text-slate-200">
        <p className="text-emerald-400">$ SENTINEL_REQUIRE_REAL_MODEL=1 pytest -m real_model</p>
        <p className="text-slate-400">collecting ... 12 selected (torch 2.14.1+cu130)</p>
        <p>
          <span className="text-emerald-400">PASS</span> test_cuda_provider_and_input_shape
        </p>
        <p>
          <span className="text-emerald-400">PASS</span> test_rtmpose_cuda_golden_parity
        </p>
        <p>
          <span className="text-emerald-400">PASS</span> test_gpu_tensor_bus_iobinding_cuda
        </p>
        <p>
          <span className="text-emerald-400">PASS</span> test_train_voi_bandit_router_cuda
        </p>
        <p>
          <span className="text-emerald-400">PASS</span> test_enet_cuda_training_vram_budget
        </p>
        <p>
          <span className="text-emerald-400">PASS</span> test_gop_forensics_ort_cuda_auc
        </p>
        <p className="pt-2 border-t border-emerald-500/20 text-emerald-300 font-semibold">
          6 passed, 6 skipped (awaiting face images) in 14.62s
        </p>
      </div>
    </div>
  );
}

function NovaCapexComparePanel() {
  return (
    <div
      aria-label="Late-2026 CapEx versus EdgeLab pilot comparison"
      className="max-w-3xl mx-auto mt-7 grid sm:grid-cols-2 gap-4 text-left"
    >
      <div className="rounded-2xl border border-indigo-200 bg-white/90 p-5 shadow-card">
        <div className="text-[11px] font-heading font-semibold uppercase tracking-widest text-slate-500 mb-1">
          Buy &amp; Maintain Yourself (2026)
        </div>
        <div className="font-display text-3xl text-slate-900 mb-2">
          $399–$650+ <span className="text-sm font-body text-slate-500">per board</span>
        </div>
        <ul className="space-y-1.5 text-xs text-slate-600">
          <li>• Peak DRAM pricing before NVMe, cooling &amp; PDU</li>
          <li>• Engineer time wasted on hung dev kits &amp; re-flashing</li>
          <li>• Sunk hardware if roadmap pivots next quarter</li>
        </ul>
      </div>
      <div className="rounded-2xl border-2 border-indigo-700 bg-indigo-950 p-5 text-white shadow-elevated">
        <div className="text-[11px] font-heading font-semibold uppercase tracking-widest text-amber-300 mb-1">
          EdgeLab CI Turnkey Pilot
        </div>
        <div className="font-display text-3xl text-white mb-2">
          $0 <span className="text-sm font-body text-indigo-200">upfront CapEx</span>
        </div>
        <ul className="space-y-1.5 text-xs text-indigo-100">
          <li>• 3 founding seats · 3-mo prepay + $250 setup (cheaper than $150/hr eng setup)</li>
          <li>• Upstream IPv4/IPv6 firewall, PDU recovery &amp; synthetic RTSP replay</li>
          <li>• Full luksFormat + verified unmap teardown (single-tenant beta)</li>
        </ul>
      </div>
    </div>
  );
}

function NodeAndBenchBroadcastPanel() {
  return (
    <div
      aria-label="Node and Bench Episode 1 showdown card"
      className="rounded-lg border-2 border-amber-400/70 bg-[#18181b] overflow-hidden shadow-[0_0_50px_rgba(245,158,11,0.16)]"
    >
      <div className="edgelab-bench-stripe" />
      <div className="p-5">
        <div className="flex items-center justify-between text-[11px] font-mono uppercase tracking-wider text-amber-400 mb-3">
          <span className="inline-flex items-center gap-1.5">
            <Play size={12} fill="currentColor" /> Up Next · Ep 1
          </span>
          <span>NODE &amp; BENCH</span>
        </div>
        <h2 className="font-heading font-black text-xl text-white leading-tight mb-4">
          Bare 16 GB Pi 5 ($385) vs. 8 GB + AI HAT+ 2 ($375) vs. Orin Super
        </h2>
        <div className="space-y-2.5 text-xs font-mono">
          {LATE_2026_PRICE_SHOWDOWN.map((row, idx) => {
            const pct = idx === 2 ? '100%' : idx === 0 ? '68%' : '64%';
            return (
              <div key={row.board}>
                <div className="flex justify-between text-zinc-200 mb-1">
                  <span>{row.board}</span>
                  <span className="text-amber-400 font-bold">{row.boardPrice}</span>
                </div>
                <div className="h-2 rounded-sm bg-zinc-800 overflow-hidden">
                  <div
                    className="h-full bg-amber-400"
                    style={{ width: pct }}
                  />
                </div>
              </div>
            );
          })}
        </div>
        <p className="text-[11px] text-zinc-400 mt-4 font-mono">
          Real street prices · Watts · FPS · Zero sponsored fluff
        </p>
      </div>
    </div>
  );
}

export function EdgeLab({ defaultVariant = 'horizonsvc' }: EdgeLabProps) {
  const location = useLocation();
  const hostname =
    typeof window !== 'undefined' ? window.location.hostname : '';

  const variantKey = useMemo(
    () => resolveEdgeLabVariant(location.search, hostname, defaultVariant),
    [location.search, hostname, defaultVariant],
  );
  const variant = EDGELAB_VARIANTS[variantKey];
  const s = THEME_STYLES[variantKey];
  const sourceTag = useMemo(
    () => sanitizeRefSource(location.search, variantKey),
    [location.search, variantKey],
  );

  const initialSku = useMemo(() => {
    const skuParam = new URLSearchParams(location.search).get('sku');
    if (skuParam && EDGELAB_SKUS.some((item) => item.id === skuParam)) {
      return skuParam;
    }
    return EDGELAB_SKUS[0]!.id;
  }, [location.search]);

  const [selectedSku, setSelectedSku] = useState(initialSku);
  const [openFaq, setOpenFaq] = useState<number | null>(null);

  function handleSelectSku(skuId: string) {
    setSelectedSku(skuId);
    document
      .getElementById('pilot-form')
      ?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  const isEditorial = variantKey === 'novahorizon';

  return (
    <div data-edgelab-theme={variantKey} className={s.root}>
      <SEO
        title={variant.seoTitle}
        description={variant.seoDescription}
        path="/edgelab"
      />
      <FAQSchema faqs={EDGELAB_FAQS} />

      {/* Top Edition Switcher (clear visual indicator + 1-click view preview) */}
      <div className={cn('pt-[62px]', s.switcherBar)}>
        <div className="max-w-7xl mx-auto px-5 py-2.5 flex flex-wrap items-center justify-between gap-2">
          <span className={cn('text-[11px] font-semibold uppercase tracking-widest', s.switcherLabel)}>
            EdgeLab Edition
          </span>
          <nav aria-label="EdgeLab visual editions" className="flex flex-wrap gap-1.5">
            {EDITION_TABS.map(({ key, label, to, icon: Icon }) => {
              const active = key === variantKey;
              return (
                <Link
                  key={key}
                  to={to}
                  aria-current={active ? 'page' : undefined}
                  className={cn(
                    'inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-heading font-semibold border transition-colors no-underline',
                    active ? s.tabActive : s.tabIdle,
                  )}
                >
                  <Icon size={13} aria-hidden="true" />
                  <span>{label}</span>
                </Link>
              );
            })}
          </nav>
        </div>
      </div>

      {/* Node & Bench Top Tape Stripe */}
      {variantKey === 'nodeandbench' && <div className="edgelab-bench-stripe" />}

      {/* Hero — genuinely distinct layout per edition */}
      <section className={cn('relative py-10 md:py-14 overflow-hidden', s.heroBg)}>
        <div className="relative z-10 max-w-7xl mx-auto px-5">
          {isEditorial ? (
            <div className="text-center max-w-3xl mx-auto">
              <span
                className={cn(
                  'inline-flex items-center gap-2 px-3.5 py-1 rounded-full text-xs font-heading font-semibold uppercase tracking-wide border mb-4',
                  s.heroBadge,
                )}
              >
                {variant.badge}
              </span>
              <h1 className={cn('mb-4 text-balance', s.heroHeading)}>
                {variant.headline}
              </h1>
              <p className={cn('text-base md:text-lg max-w-2xl mx-auto mb-6 leading-relaxed', s.heroSub)}>
                {variant.subheadline}
              </p>
              <div className="flex flex-wrap justify-center gap-4">
                <button
                  type="button"
                  onClick={() =>
                    document
                      .getElementById('pilot-form')
                      ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                  }
                  className={cn(
                    'inline-flex items-center gap-2 px-7 py-3.5 rounded-xl font-heading font-semibold text-base transition-all cursor-pointer',
                    s.primaryBtn,
                  )}
                >
                  {variant.primaryCtaLabel} <ArrowRight size={18} />
                </button>
                <Link
                  to={variant.secondaryCtaHref}
                  className={cn(
                    'inline-flex items-center gap-2 px-7 py-3.5 rounded-xl font-heading font-semibold text-base transition-all no-underline',
                    s.secondaryBtn,
                  )}
                >
                  {variant.secondaryCtaLabel}
                </Link>
              </div>
              <NovaCapexComparePanel />
            </div>
          ) : (
            <div className="grid lg:grid-cols-12 gap-10 lg:gap-12 items-center">
              <div className="lg:col-span-7">
                <span
                  className={cn(
                    'inline-flex items-center gap-2 px-3.5 py-1 rounded-full text-xs font-semibold uppercase tracking-wide border mb-6',
                    s.heroBadge,
                  )}
                >
                  {variant.badge}
                </span>

                <h1 className={cn('mb-5', s.heroHeading)}>
                  {variant.headline}
                </h1>

                <p className={cn('text-base md:text-lg max-w-2xl mb-6 leading-relaxed', s.heroSub)}>
                  {variant.subheadline}
                </p>

                <div className="flex flex-wrap gap-4">
                  <button
                    type="button"
                    onClick={() =>
                      document
                        .getElementById('pilot-form')
                        ?.scrollIntoView({ behavior: 'smooth', block: 'start' })
                    }
                    className={cn(
                      'inline-flex items-center gap-2 px-7 py-3.5 rounded-xl font-heading font-semibold text-base transition-all cursor-pointer',
                      s.primaryBtn,
                    )}
                  >
                    {variant.primaryCtaLabel} <ArrowRight size={18} />
                  </button>
                  {variant.secondaryCtaExternal ? (
                    <a
                      href={variant.secondaryCtaHref}
                      target="_blank"
                      rel="noopener noreferrer"
                      className={cn(
                        'inline-flex items-center gap-2 px-7 py-3.5 rounded-xl font-heading font-semibold text-base transition-all no-underline',
                        s.secondaryBtn,
                      )}
                    >
                      {variant.secondaryCtaLabel} <ExternalLink size={16} />
                    </a>
                  ) : (
                    <Link
                      to={variant.secondaryCtaHref}
                      className={cn(
                        'inline-flex items-center gap-2 px-7 py-3.5 rounded-xl font-heading font-semibold text-base transition-all no-underline',
                        s.secondaryBtn,
                      )}
                    >
                      {variant.secondaryCtaLabel}
                    </Link>
                  )}
                </div>

                <div className={cn('grid grid-cols-2 sm:grid-cols-4 gap-5 mt-8 pt-6 border-t', s.heroStatBorder)}>
                  {variant.stats.map((stat) => (
                    <div key={stat.label}>
                      <div className={cn('text-xl md:text-2xl font-bold', s.heroStatVal)}>
                        {stat.value}
                      </div>
                      <div className={cn('text-xs mt-1 leading-snug', s.heroStatLbl)}>
                        {stat.label.replace('Hailo-10H', 'Hailo\u201110H')}
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div className="lg:col-span-5">
                {variantKey === 'horizonsvc' && <HorizonVlanPanel />}
                {variantKey === 'sentinel' && <SentinelTerminalPanel />}
                {variantKey === 'nodeandbench' && <NodeAndBenchBroadcastPanel />}
              </div>
            </div>
          )}
        </div>
      </section>

      {/* Spotlight */}
      <section className={cn('py-20', s.sectionAlt)}>
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl mb-10">
            <span className={cn('text-xs font-semibold uppercase tracking-[0.18em]', s.kicker)}>
              {variantKey === 'nodeandbench'
                ? 'On the Bench'
                : variantKey === 'sentinel'
                  ? 'Dogfood Proof'
                  : variantKey === 'novahorizon'
                    ? 'Executive Summary'
                    : 'Why EdgeLab CI'}
            </span>
            <h2 className={cn('text-section mt-2 mb-4', s.h2)}>
              {variant.spotlightTitle}
            </h2>
            <p className={cn('text-base leading-relaxed', s.body)}>
              {variant.spotlightSubtitle}
            </p>
          </div>

          {variantKey === 'nodeandbench' ? (
            <div className="space-y-6">
              <div className="grid md:grid-cols-3 gap-6">
                {NODE_AND_BENCH_EPISODES.map((ep) => (
                  <div key={ep.ep} className={cn('p-6 flex flex-col', s.card)}>
                    <div className="flex items-center justify-between mb-3">
                      <span className="font-mono text-xs font-bold uppercase px-2 py-0.5 rounded bg-amber-400 text-slate-950">
                        {ep.ep}
                      </span>
                      <span className="font-mono text-[11px] uppercase text-zinc-400">
                        {ep.status}
                      </span>
                    </div>
                    <h3 className="font-heading font-bold text-base text-white mb-2 leading-snug">
                      {ep.title}
                    </h3>
                    <p className="text-xs text-zinc-300 leading-relaxed flex-1">
                      {ep.angle}
                    </p>
                  </div>
                ))}
              </div>
              <div className="rounded-lg border border-amber-500/35 bg-[#111113] p-5">
                <div className="font-mono text-[11px] font-bold uppercase tracking-widest text-amber-400 mb-3">
                  Bench Notes &amp; Real Hardware Gotchas
                </div>
                <ul className="grid md:grid-cols-3 gap-4 text-xs text-zinc-300 leading-relaxed">
                  {BENCH_HARDWARE_NOTES.map((note) => (
                    <li key={note} className="border-l-2 border-amber-400/60 pl-3">
                      {note}
                    </li>
                  ))}
                </ul>
              </div>
            </div>
          ) : (
            <div className="space-y-6">
              <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-4">
                {SENTINEL_RTX_PROOF.map((item) => (
                  <div key={item.label} className={cn('p-6', s.card)}>
                    <div className={cn('text-3xl mb-1', s.cardPrice)}>
                      {item.value}
                    </div>
                    <p className={cn('text-xs', s.muted)}>{item.label}</p>
                  </div>
                ))}
              </div>
              {variantKey === 'horizonsvc' && (
                <div className="rounded-2xl border border-slate-200 bg-white p-6">
                  <div className="text-[11px] font-heading font-semibold uppercase tracking-widest text-blue-700 mb-4">
                    Pilot Onboarding &amp; Procurement Flow
                  </div>
                  <div className="grid sm:grid-cols-2 lg:grid-cols-4 gap-5">
                    {PROCUREMENT_STEPS.map((item) => (
                      <div key={item.step} className="border-l-2 border-blue-600 pl-3.5">
                        <div className="font-mono text-xs font-bold text-blue-700">
                          STEP {item.step}
                        </div>
                        <div className="font-heading text-sm font-bold text-slate-900 mt-0.5">
                          {item.title}
                        </div>
                        <p className="text-xs text-slate-600 mt-1 leading-relaxed">
                          {item.body}
                        </p>
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      </section>

      {/* Hardware SKUs — structural layout adapts per edition */}
      <section className={cn('py-20', s.sectionMain)}>
        <div className="max-w-7xl mx-auto px-5">
          <div className={cn('mb-12', isEditorial ? 'max-w-2xl mx-auto text-center' : 'max-w-2xl')}>
            <span className={cn('text-xs font-semibold uppercase tracking-[0.18em]', s.kicker)}>
              Beta Pilot Hardware
            </span>
            <h2 className={cn('text-section mt-2 mb-3', s.h2)}>
              Dedicated boards, transparent 2026 pricing.
            </h2>
            <p className={cn('text-sm leading-relaxed', s.body)}>
              Billing starts only once your dedicated board is provisioned and
              verified online. Founding pilot slots are limited; cancel anytime.
            </p>
          </div>

          {variantKey === 'sentinel' ? (
            <div className="overflow-x-auto rounded-xl border border-emerald-500/30 bg-[#0c1612]">
              <table className="w-full text-left border-collapse min-w-[680px]">
                <thead>
                  <tr className="border-b border-emerald-500/25 bg-emerald-950/50 font-mono text-[11px] uppercase tracking-wider text-emerald-300">
                    <th className="px-5 py-3.5">Runner Target</th>
                    <th className="px-5 py-3.5">Hardware Spec</th>
                    <th className="px-5 py-3.5">Pilot Rate</th>
                    <th className="px-5 py-3.5">2026 Street Anchor</th>
                    <th className="px-5 py-3.5 text-right">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-emerald-500/15 text-xs">
                  {EDGELAB_SKUS.map((sku) => (
                    <tr
                      key={sku.id}
                      className={cn(
                        'hover:bg-emerald-950/35 transition-colors',
                        sku.highlight && 'bg-emerald-500/5',
                      )}
                    >
                      <td className="px-5 py-4 align-top">
                        <div className="font-mono font-bold text-emerald-50">
                          {sku.name}
                        </div>
                        {sku.badge && (
                          <span
                            className={cn(
                              'mt-1.5 inline-block whitespace-nowrap px-2 py-0.5 rounded text-[9px] font-semibold uppercase tracking-wide border',
                              sku.highlight ? s.cardBadgeHighlight : s.cardBadge,
                            )}
                          >
                            {sku.badge}
                          </span>
                        )}
                      </td>
                      <td className="px-5 py-4 align-top font-mono text-slate-300">
                        <div>{sku.hardware}</div>
                        <div className="text-[11px] text-slate-400 mt-1">
                          {sku.bullets[0]} · {sku.bullets[1]}
                        </div>
                      </td>
                      <td className="px-5 py-4 align-top whitespace-nowrap">
                        <span className="font-mono font-bold text-base text-emerald-300">
                          {sku.priceRange}
                        </span>
                        <span className="text-slate-400 font-mono">/{sku.period}</span>
                      </td>
                      <td className="px-5 py-4 align-top text-slate-400">
                        {sku.retailAnchor}
                      </td>
                      <td className="px-5 py-4 align-top text-right whitespace-nowrap">
                        <button
                          type="button"
                          onClick={() => handleSelectSku(sku.id)}
                          className={cn(
                            'inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg text-xs font-semibold transition-all cursor-pointer',
                            sku.highlight ? s.primaryBtn : s.cardBtn,
                          )}
                        >
                          Reserve {sku.name.split(' ')[0]} <ArrowRight size={13} />
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : (
            <div
              className={cn(
                'grid gap-6',
                isEditorial
                  ? 'md:grid-cols-2 max-w-5xl mx-auto'
                  : 'md:grid-cols-2 lg:grid-cols-4',
              )}
            >
              {EDGELAB_SKUS.map((sku) => (
                <div
                  key={sku.id}
                  className={cn(
                    'relative flex flex-col overflow-hidden',
                    s.card,
                    sku.highlight && s.cardHighlight,
                  )}
                >
                  {variantKey === 'nodeandbench' && sku.highlight && (
                    <div className="edgelab-bench-stripe" />
                  )}
                  <div className="p-7 flex flex-col flex-1">
                    <div className="min-h-[26px] mb-3">
                      {sku.badge && (
                        <span
                          className={cn(
                            'inline-block px-2.5 py-0.5 rounded-full text-[10px] font-semibold uppercase tracking-wide border',
                            sku.highlight ? s.cardBadgeHighlight : s.cardBadge,
                          )}
                        >
                          {sku.badge}
                        </span>
                      )}
                    </div>

                    <div className="mb-5">
                      <h3 className={cn('text-base font-bold', s.cardTitle)}>
                        {sku.name}
                      </h3>
                      <p className={cn('text-xs mt-1', s.muted)}>{sku.hardware}</p>
                      <div className="flex items-baseline gap-1 mt-4">
                        <span className={cn('text-3xl', s.cardPrice)}>
                          {sku.priceRange}
                        </span>
                        <span className={cn('text-xs', s.muted)}>/{sku.period}</span>
                      </div>
                      <p className={cn('text-[11px] mt-1.5', s.muted)}>
                        {sku.retailAnchor}
                      </p>
                    </div>

                    <ul className={cn('space-y-2.5 text-xs flex-1 mb-6', s.body)}>
                      {sku.bullets.map((b) => (
                        <li key={b} className="flex items-start gap-2">
                          <Check
                            size={14}
                            className={cn('mt-0.5 flex-shrink-0', s.checkIcon)}
                          />
                          <span>{b}</span>
                        </li>
                      ))}
                    </ul>

                    <button
                      type="button"
                      onClick={() => handleSelectSku(sku.id)}
                      className={cn(
                        'w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-lg text-xs font-heading font-semibold transition-all cursor-pointer',
                        sku.highlight ? s.primaryBtn : s.cardBtn,
                      )}
                    >
                      Reserve {sku.name.split(' ')[0]} <ArrowRight size={14} />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* Security & Isolation — structural layout adapts per edition */}
      <section className={cn('py-20', s.sectionAlt)}>
        <div className="max-w-7xl mx-auto px-5">
          <div className={cn('mb-12', isEditorial ? 'max-w-2xl mx-auto text-center' : 'max-w-2xl')}>
            <span className={cn('text-xs font-semibold uppercase tracking-[0.18em]', s.kicker)}>
              Security &amp; Isolation
            </span>
            <h2 className={cn('text-section mt-2 mb-3', s.h2)}>
              Built for private repos and clean teardowns.
            </h2>
            <p className={cn('text-sm leading-relaxed', s.body)}>
              Every customer board is isolated from our home LAN, from other
              tenants, and from any live physical cameras.
            </p>
          </div>

          {variantKey === 'sentinel' ? (
            <div className="grid md:grid-cols-2 gap-4">
              {ISOLATION_GUARANTEES.map(({ icon: Icon, title, body }, idx) => (
                <div
                  key={title}
                  className={cn('p-5 flex items-start gap-4', s.card)}
                >
                  <div className="flex flex-col items-center gap-1.5 flex-shrink-0">
                    <span className="font-mono text-[10px] font-bold text-emerald-400">
                      CTRL-0{idx + 1}
                    </span>
                    <div className={cn('w-9 h-9 flex items-center justify-center', s.iconBox)}>
                      <Icon size={18} className={s.iconColor} />
                    </div>
                  </div>
                  <div>
                    <h3 className={cn('text-sm font-semibold mb-1', s.cardTitle)}>
                      {title}
                    </h3>
                    <p className={cn('text-xs leading-relaxed', s.body)}>{body}</p>
                  </div>
                </div>
              ))}
            </div>
          ) : isEditorial ? (
            <div className="grid md:grid-cols-2 gap-5 max-w-5xl mx-auto">
              {ISOLATION_GUARANTEES.map(({ icon: Icon, title, body }) => (
                <div
                  key={title}
                  className={cn('p-6 flex items-start gap-4', s.card)}
                >
                  <div className={cn('w-11 h-11 flex items-center justify-center flex-shrink-0', s.iconBox)}>
                    <Icon size={20} className={s.iconColor} />
                  </div>
                  <div>
                    <h3 className={cn('text-sm font-semibold mb-1.5', s.cardTitle)}>
                      {title}
                    </h3>
                    <p className={cn('text-xs leading-relaxed', s.body)}>{body}</p>
                  </div>
                </div>
              ))}
            </div>
          ) : (
            <div className="grid md:grid-cols-2 lg:grid-cols-3 gap-6">
              {ISOLATION_GUARANTEES.map(({ icon: Icon, title, body }) => (
                <div key={title} className={cn('p-6', s.card)}>
                  <div className={cn('w-10 h-10 flex items-center justify-center mb-4', s.iconBox)}>
                    <Icon size={20} className={s.iconColor} />
                  </div>
                  <h3 className={cn('text-sm font-semibold mb-2', s.cardTitle)}>
                    {title}
                  </h3>
                  <p className={cn('text-xs leading-relaxed', s.body)}>{body}</p>
                </div>
              ))}
            </div>
          )}
        </div>
      </section>

      {/* Sentinel Runway */}
      <section className={cn('py-16', s.runwayBg)}>
        <div className="max-w-5xl mx-auto px-5 flex flex-col md:flex-row items-start md:items-center justify-between gap-8">
          <div className="max-w-2xl">
            <span
              className={cn(
                'inline-block px-3 py-1 rounded-full text-[11px] font-semibold uppercase tracking-wide border mb-3',
                s.runwayBadge,
              )}
            >
              Dogfood Showcase #1
            </span>
            <h2 className={cn('text-2xl md:text-3xl mb-3', s.runwayTitle)}>
              {variant.runwayTitle}
            </h2>
            <p className={cn('text-sm leading-relaxed', s.runwayBody)}>
              {variant.runwayBody}
            </p>
          </div>
          <div className="flex flex-wrap gap-3 flex-shrink-0">
            <Link
              to={variant.runwayPrimaryHref}
              className={cn(
                'inline-flex items-center gap-2 px-5 py-3 rounded-xl font-heading font-semibold text-sm transition-all no-underline',
                s.primaryBtn,
              )}
            >
              {variant.runwayPrimaryLabel} <ArrowRight size={16} />
            </Link>
            <a
              href={SENTINEL_GITHUB_URL}
              target="_blank"
              rel="noopener noreferrer"
              className={cn(
                'inline-flex items-center gap-2 px-5 py-3 rounded-xl font-heading font-semibold text-sm transition-all no-underline',
                s.runwaySecondaryBtn,
              )}
            >
              GitHub <ExternalLink size={14} />
            </a>
          </div>
        </div>
      </section>

      {/* Pilot Form */}
      <section id="pilot-form" className={cn('py-20 scroll-mt-24', s.sectionMain)}>
        <div className="max-w-3xl mx-auto px-5">
          <EdgeLabPilotForm
            selectedSku={selectedSku}
            onSkuChange={setSelectedSku}
            sourceTag={sourceTag}
            title={variant.formTitle}
            subtitle={variant.formSubtitle}
            variantKey={variantKey}
          />
        </div>
      </section>

      {/* FAQ */}
      <section className={cn('py-16', s.sectionAlt)}>
        <div className="max-w-3xl mx-auto px-5">
          <span className={cn('text-xs font-semibold uppercase tracking-[0.18em]', s.kicker)}>
            FAQ
          </span>
          <h2 className={cn('text-section mt-2 mb-8', s.h2)}>
            Common pilot questions
          </h2>
          <div className="space-y-3">
            {EDGELAB_FAQS.map((faq, idx) => {
              const isOpen = openFaq === idx;
              return (
                <div key={faq.question} className={cn('overflow-hidden', s.faqRow)}>
                  <button
                    type="button"
                    aria-expanded={isOpen}
                    onClick={() => setOpenFaq(isOpen ? null : idx)}
                    className={cn(
                      'w-full flex items-center justify-between gap-4 px-5 py-4 text-left font-heading text-sm font-semibold transition-colors',
                      s.faqBtn,
                    )}
                  >
                    <span>{faq.question}</span>
                    {isOpen ? (
                      <Minus size={16} className={cn('flex-shrink-0', s.faqIcon)} />
                    ) : (
                      <Plus size={16} className={cn('flex-shrink-0', s.muted)} />
                    )}
                  </button>
                  {isOpen && (
                    <div className={cn('px-5 pb-4 text-sm leading-relaxed', s.body)}>
                      {faq.answer}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </section>
    </div>
  );
}
