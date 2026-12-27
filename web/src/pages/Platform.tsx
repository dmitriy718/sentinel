import { SEO } from '@/components/SEO';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { CtaBlock } from '@/components/sections/CtaBlock';
import {
  BellRing, Lock, Cpu, WifiOff, Layers, MonitorSmartphone, Zap, ArrowRight,
  Search, Video,
} from 'lucide-react';

const spotlights = [
  {
    icon: BellRing,
    title: 'Alerts with Durable Evidence',
    desc: 'Supported object and zone detections become tenant-scoped events. Clips are marked ready only after encoding succeeds, and incident evidence is protected from routine retention cleanup.',
    accent: 'from-red-500/10 to-orange-500/5 border-red-200',
    iconBg: 'bg-red-100 text-red-600',
  },
  {
    icon: Lock,
    title: 'Explicit Data Boundaries',
    desc: 'Core capture, inference, and storage run locally. Optional notification integrations are configured separately so operators can choose what leaves the device.',
    accent: 'from-emerald-500/10 to-teal-500/5 border-emerald-200',
    iconBg: 'bg-emerald-100 text-emerald-700',
  },
  {
    icon: Search,
    title: 'Fast, Structured Retrieval',
    desc: 'Filter event history by time, camera, object type, severity, and status. Reach relevant evidence without relying on an unsupported natural-language promise.',
    accent: 'from-violet-500/10 to-blue-500/5 border-violet-200',
    iconBg: 'bg-violet-100 text-violet-700',
  },
];

const dashboardModules = [
  {
    category: 'Observe',
    items: [
      { title: 'Dashboard', desc: 'Camera, alert, occupancy, service, storage, GPU, and thermal status.' },
      { title: 'Live View', desc: 'Tenant-scoped camera feeds with short-lived media authorization.' },
      { title: 'Daily Digest', desc: 'Scheduled operational summaries through configured notification channels.' },
    ],
  },
  {
    category: 'Investigate',
    items: [
      { title: 'Alerts', desc: 'Detection history with evidence readiness, severity, and review state.' },
      { title: 'Incidents', desc: 'Group related alerts into managed cases and preserve their evidence.' },
      { title: 'Structured Search', desc: 'Filter recorded events and metadata using bounded queries.' },
      { title: 'Analytics', desc: 'People counts, occupancy, peak periods, and trends.' },
      { title: 'Heat Maps', desc: 'Per-camera spatial activity density computed through bounded workloads.' },
    ],
  },
  {
    category: 'Configure',
    items: [
      { title: 'Camera Discovery', desc: 'Scan local USB devices or enter an RTSP source with safe validation.' },
      { title: 'Zones', desc: 'Draw detection zones in the dashboard; privacy masking is supported via the GPU pipeline and API.' },
      { title: 'Profiles & Schedules', desc: 'Save supported settings and activate them by time and day.' },
      { title: 'Timelapse', desc: 'Create compact visual summaries from locally managed footage.' },
      { title: 'Retention', desc: 'Bound storage use while preserving evidence linked to incidents.' },
    ],
  },
];

const techSpecs = [
  { label: 'Deployment CPU', value: 'ARM64 Jetson Orin or supported x86_64 workstation' },
  { label: 'GPU Runtime', value: 'JetPack/TensorRT on Jetson; CUDA on supported workstations' },
  { label: 'Model', value: 'Explicitly provisioned, checksummed YOLO-compatible artifact' },
  { label: 'Cameras', value: 'USB or RTSP; capacity depends on license, model, and hardware' },
  { label: 'Performance', value: 'Depends on source resolution, model, power mode, and hardware' },
  { label: 'Storage', value: 'Operator-managed local storage with bounded retention' },
  { label: 'Connectivity', value: 'LAN required for network cameras; internet optional for local operation' },
  { label: 'Backend', value: 'FastAPI on Python 3.12' },
  { label: 'State', value: 'SQLite and Redis with durable event delivery' },
];

export function Platform() {
  return (
    <>
      <SEO
        title="Platform"
        description="Edge-first camera intelligence with local alerts, structured search, people analytics, heat maps, incidents, and device health on ARM64 Jetson or x86 CUDA hardware."
        path="/platform"
      />
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl">
            <Badge variant="blue" dot className="mb-4">Edge AI Platform</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              A focused camera operations stack for hardware at the edge.
            </h1>
            <p className="text-lg text-content-body leading-relaxed mb-8">
              Sentinel connects supported cameras, performs local object detection, records event evidence,
              and gives operators one place to search, investigate, measure activity, and monitor device health.
              The interface exposes only capabilities available to the installed runtime and license.
            </p>
            <div className="flex flex-wrap gap-4">
              <Button href="/demo" glow>Request a Demo <ArrowRight size={16} /></Button>
              <Button href="/pricing" variant="secondary">View Pricing</Button>
            </div>
          </div>
        </div>
      </section>

      <section className="py-12 bg-surface-alt border-y border-border">
        <div className="max-w-7xl mx-auto px-5">
          <p className="text-center text-sm font-heading font-semibold text-content-muted uppercase tracking-widest mb-8">
            What this build is designed to do well
          </p>
          <div className="grid md:grid-cols-3 gap-6">
            {spotlights.map(({ icon: Icon, title, desc, accent, iconBg }) => (
              <Card key={title} padding="lg" className={`scroll-reveal bg-gradient-to-br ${accent} border-2`} hover={false}>
                <div className={`w-12 h-12 rounded-xl ${iconBg} flex items-center justify-center mb-4`}>
                  <Icon size={22} />
                </div>
                <h2 className="font-heading text-lg font-bold text-content mb-3">{title}</h2>
                <p className="text-sm text-content-body leading-relaxed">{desc}</p>
              </Card>
            ))}
          </div>
        </div>
      </section>

      <section className="py-16 bg-surface-alt border-y border-border">
        <div className="max-w-7xl mx-auto px-5">
          <div className="flex flex-wrap items-center justify-center gap-4 md:gap-8">
            {[
              { icon: Video, label: 'Cameras', sub: 'USB / RTSP' },
              { icon: Zap, label: '', sub: '→' },
              { icon: Cpu, label: 'Edge Runtime', sub: 'Local inference' },
              { icon: Zap, label: '', sub: '→' },
              { icon: MonitorSmartphone, label: 'Dashboard', sub: 'Capability-aware' },
            ].map(({ icon: Icon, label, sub }, index) => (
              <div key={`${label}-${index}`} className={`flex flex-col items-center ${!label ? 'text-content-subtle' : ''}`}>
                {label ? (
                  <div className="w-16 h-16 rounded-2xl bg-white border border-border shadow-card flex items-center justify-center mb-2">
                    <Icon size={24} className="text-accent-blue" />
                  </div>
                ) : (
                  <span className="text-2xl text-content-subtle font-light mb-2 hidden md:block">{sub}</span>
                )}
                {label && <span className="font-heading text-sm font-semibold text-content">{label}</span>}
                {label && <span className="text-xs text-content-muted">{sub}</span>}
              </div>
            ))}
          </div>
          <div className="text-center mt-8">
            <div className="inline-flex items-center gap-2 px-4 py-2 rounded-full bg-emerald-50 border border-emerald-200">
              <WifiOff size={14} className="text-emerald-600" />
              <span className="text-xs font-heading font-semibold text-emerald-700">
                Local detection and stored-event search do not require internet access
              </span>
            </div>
          </div>
        </div>
      </section>

      {dashboardModules.map((section, index) => (
        <section key={section.category} className={`py-16 ${index % 2 === 0 ? 'bg-surface' : 'bg-surface-alt'}`}>
          <div className="max-w-7xl mx-auto px-5">
            <div className="scroll-reveal mb-8 flex items-center gap-3">
              <SectionLabel className="mb-0">{section.category}</SectionLabel>
              <span className="text-xs text-content-muted hidden sm:inline">— in the Sentinel dashboard</span>
            </div>
            <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4">
              {section.items.map(({ title, desc }) => (
                <Card key={title} className="scroll-reveal" padding="md" hover={false}>
                  <h3 className="font-heading text-sm font-semibold text-content mb-1.5">{title}</h3>
                  <p className="text-xs text-content-body leading-relaxed">{desc}</p>
                </Card>
              ))}
            </div>
          </div>
        </section>
      ))}

      <section className="py-20 bg-surface-dark grain-overlay-dark relative overflow-hidden">
        <div className="relative z-10 max-w-7xl mx-auto px-5">
          <div className="scroll-reveal mb-10">
            <SectionLabel className="text-blue-400">Technical Profile</SectionLabel>
            <h2 className="font-display text-section text-white">Built for ARM64 and x86 edge deployments.</h2>
          </div>
          <div className="grid sm:grid-cols-2 lg:grid-cols-3 gap-4 scroll-reveal">
            {techSpecs.map(({ label, value }) => (
              <div key={label} className="flex items-start gap-3 p-4 rounded-xl bg-white/5 border border-white/10">
                <Layers size={16} className="text-accent-blue mt-0.5 flex-shrink-0" />
                <div>
                  <span className="text-xs text-slate-400 font-heading uppercase tracking-wide">{label}</span>
                  <p className="text-sm text-white font-medium">{value}</p>
                </div>
              </div>
            ))}
          </div>
        </div>
      </section>

      <CtaBlock />
    </>
  );
}
