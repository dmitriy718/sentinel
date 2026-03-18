import { SEO } from '@/components/SEO';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { CtaBlock } from '@/components/sections/CtaBlock';
import {
  BellRing, Lock, Cpu, WifiOff, Layers, MonitorSmartphone, Zap, ArrowRight, Sparkles, Video,
} from 'lucide-react';

/** Top buyer priorities — largest visual treatment */
const spotlights = [
  {
    icon: BellRing,
    title: 'Real-Time Alerts & Clips',
    desc: 'YOLOv8 + TensorRT on every frame. Weapons, loitering, trespass, smoke & fire, queue length, and plate reads — with confidence scores and video clips. Notify via Telegram, email, SMS (Twilio), or WhatsApp.',
    accent: 'from-red-500/10 to-orange-500/5 border-red-200',
    iconBg: 'bg-red-100 text-red-600',
  },
  {
    icon: Lock,
    title: 'Nothing Leaves Your Building',
    desc: 'Full edge deployment on NVIDIA Jetson. No mandatory cloud. No per-camera SaaS tax. Works offline. Regulated industries and privacy-conscious teams stay compliant by design.',
    accent: 'from-emerald-500/10 to-teal-500/5 border-emerald-200',
    iconBg: 'bg-emerald-100 text-emerald-700',
  },
  {
    icon: Sparkles,
    title: 'Find Anything — Fast',
    desc: 'AI Video Search: ask in plain English (“delivery truck Tuesday afternoon”). Smart Search: filter by time, camera, object type. Stop scrubbing DVRs for hours.',
    accent: 'from-violet-500/10 to-blue-500/5 border-violet-200',
    iconBg: 'bg-violet-100 text-violet-700',
  },
];

const dashboardModules: { category: string; items: { title: string; desc: string }[] }[] = [
  {
    category: 'Overview',
    items: [
      { title: 'Dashboard', desc: 'Live snapshot: cameras online, people inside, parking, alerts, system health.' },
      { title: 'Live View', desc: 'Multi-camera feeds with detection overlays and stream access.' },
      { title: 'Daily Digest', desc: 'Scheduled email or Telegram summary of alerts, traffic, and health.' },
    ],
  },
  {
    category: 'Intelligence',
    items: [
      { title: 'Alerts', desc: 'Timeline of every detection with clips, acknowledge/dismiss, severity.' },
      { title: 'Incidents', desc: 'Group related alerts into cases — timelines, status, export for investigations.' },
      { title: 'Smart Search', desc: 'Structured search across recorded events and metadata.' },
      { title: 'AI Video Search', desc: 'CLIP-style natural-language search over video history.' },
      { title: 'Analytics', desc: 'People counting, entries/exits, occupancy, peak hours, trends.' },
      { title: 'Heat Map', desc: 'Spatial activity density — where people actually spend time per camera.' },
    ],
  },
  {
    category: 'Operations',
    items: [
      { title: 'Parking', desc: 'Lot occupancy, dwell, vehicle presence — no in-ground sensors.' },
      { title: 'License Plates (ALPR)', desc: 'Reads, search, vehicle watch lists with instant alerts.' },
      { title: 'Face Recognition', desc: 'Galleries, matches, and review workflow.' },
      { title: 'Schedules', desc: 'Auto-switch detection profiles by time and day of week.' },
      { title: 'Hotkey Profiles', desc: 'Keyboard shortcuts to jump to any screen instantly.' },
      { title: 'ROI Calculator', desc: 'Compare Sentinel total cost vs. typical cloud per-camera pricing.' },
    ],
  },
  {
    category: 'Detection & zones',
    items: [
      { title: 'Profile templates', desc: 'Including queue monitor, smoke & fire, license plate reader, and more.' },
      { title: 'Zone editor', desc: 'Queue zones, ALPR zones, smoke/fire regions, privacy masks — per camera profile.' },
      { title: 'After-hours timelapse', desc: 'Compress long periods into quick visual review.' },
    ],
  },
];

const techSpecs = [
  { label: 'Processor', value: 'NVIDIA Jetson Orin Nano' },
  { label: 'AI Framework', value: 'YOLOv8 + TensorRT' },
  { label: 'Cameras Supported', value: 'Up to 4 (USB, CSI, RTSP)' },
  { label: 'Detection Speed', value: '<1 second per frame' },
  { label: 'Storage', value: 'Local NVMe/SD (7-90 day retention)' },
  { label: 'Connectivity', value: 'Ethernet + WiFi (optional)' },
  { label: 'Power', value: '15W typical draw' },
  { label: 'Dimensions', value: '100mm x 79mm x 21mm' },
  { label: 'Backend', value: 'FastAPI (Python 3.13)' },
  { label: 'Database', value: 'SQLite + Redis' },
];

export function Platform() {
  return (
    <>
      <SEO title="Platform" description="Complete edge AI surveillance platform. Real-time alerts, people counting, parking management, smart search, and dashboard — all on NVIDIA Jetson." path="/platform" />
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl">
            <Badge variant="blue" dot className="mb-4">Edge AI Platform</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              The full AI surveillance stack — in one palm-sized appliance.
            </h1>
            <p className="text-lg text-content-body leading-relaxed mb-8">
              Sentinel is not a single feature. It is the same modules enterprises ask for in RFPs:
              live alerting, smart and AI search, people and heat analytics, parking and ALPR, incidents,
              digests, face matching, schedules, and safety detection — all running locally on hardware you own.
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
            What buyers prioritize most
          </p>
          <div className="grid md:grid-cols-3 gap-6">
            {spotlights.map(({ icon: Icon, title, desc, accent, iconBg }) => (
              <Card
                key={title}
                padding="lg"
                className={`scroll-reveal bg-gradient-to-br ${accent} border-2`}
                hover={false}
              >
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
              { icon: Video, label: 'Cameras', sub: 'USB / CSI / RTSP' },
              { icon: Zap, label: '', sub: '→' },
              { icon: Cpu, label: 'Sentinel Device', sub: 'AI Processing' },
              { icon: Zap, label: '', sub: '→' },
              { icon: MonitorSmartphone, label: 'Dashboard', sub: '20+ modules' },
            ].map(({ icon: Icon, label, sub }, i) => (
              <div key={i} className={`flex flex-col items-center ${!label ? 'text-content-subtle' : ''}`}>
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
                Core analytics and search work without sending video to the internet
              </span>
            </div>
          </div>
        </div>
      </section>

      {dashboardModules.map((section, idx) => (
        <section key={section.category} className={`py-16 ${idx % 2 === 0 ? 'bg-surface' : 'bg-surface-alt'}`}>
          <div className="max-w-7xl mx-auto px-5">
            <div className="scroll-reveal mb-8 flex items-center gap-3">
              <SectionLabel className="mb-0">{section.category}</SectionLabel>
              <span className="text-xs text-content-muted hidden sm:inline">— in your Sentinel dashboard</span>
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
            <SectionLabel className="text-blue-400">Technical Specifications</SectionLabel>
            <h2 className="font-display text-section text-white">Built on NVIDIA Jetson.</h2>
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
