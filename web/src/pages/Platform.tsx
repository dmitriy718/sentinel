import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { CtaBlock } from '@/components/sections/CtaBlock';
import {
  ShieldAlert, Users, Car, Search, BellRing, Lock, Cpu, Wifi, WifiOff,
  Eye, Activity, BarChart3, Layers, MonitorSmartphone, Zap, ArrowRight,
} from 'lucide-react';

const capabilities = [
  {
    category: 'Detection & Intelligence',
    items: [
      { icon: ShieldAlert, title: 'Threat Detection', desc: 'Person, vehicle, weapon, and anomaly detection using YOLOv8 optimized with NVIDIA TensorRT. Sub-second inference on every frame.' },
      { icon: Eye, title: 'Behavior Analysis', desc: 'Loitering, trespassing, fighting, vandalism — the AI understands context, not just objects. After-hours motion triggers different responses than daytime activity.' },
      { icon: Search, title: 'AI Video Search', desc: 'Natural language search across all cameras and all time. "Show me the delivery truck from Tuesday afternoon" returns results in seconds.' },
    ],
  },
  {
    category: 'Business Analytics',
    items: [
      { icon: Users, title: 'People Counting', desc: 'Real-time occupancy tracking with directional counting. Know who entered, who exited, and how many are inside right now.' },
      { icon: Car, title: 'Parking Management', desc: 'Per-spot occupancy tracking with duration monitoring. Identify vehicles that have been parked without corresponding store visits.' },
      { icon: BarChart3, title: 'Traffic Analytics', desc: 'Weekly heatmaps, peak hour identification, foot traffic trends, and dwell time analysis. Data that drives staffing and operations decisions.' },
    ],
  },
  {
    category: 'Alerting & Integration',
    items: [
      { icon: BellRing, title: 'Multi-Channel Alerts', desc: 'Telegram, email, SMS via Twilio, and WhatsApp. Each alert includes a video clip, confidence score, and one-tap review.' },
      { icon: Activity, title: 'System Health Monitoring', desc: 'CPU, GPU, memory, disk, and temperature monitoring. Proactive alerts before hardware issues become outages.' },
      { icon: MonitorSmartphone, title: 'Web Dashboard', desc: 'Full-featured responsive dashboard accessible from any device. Live feeds, alert timeline, analytics, and system management from one interface.' },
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
      {/* Hero */}
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl">
            <Badge variant="blue" dot className="mb-4">Edge AI Platform</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              The complete AI surveillance platform that fits in your palm.
            </h1>
            <p className="text-lg text-content-body leading-relaxed mb-8">
              Sentinel combines real-time computer vision, business analytics, and intelligent alerting
              into a single edge device. Every detection, every alert, every frame of footage is processed
              locally on hardware you own. Nothing leaves your building.
            </p>
            <div className="flex flex-wrap gap-4">
              <Button href="/demo" glow>Request a Demo <ArrowRight size={16} /></Button>
              <Button href="/pricing" variant="secondary">View Pricing</Button>
            </div>
          </div>
        </div>
      </section>

      {/* Architecture visual */}
      <section className="py-16 bg-surface-alt border-y border-border">
        <div className="max-w-7xl mx-auto px-5">
          <div className="flex flex-wrap items-center justify-center gap-4 md:gap-8">
            {[
              { icon: Eye, label: 'Cameras', sub: 'USB / CSI / RTSP' },
              { icon: Zap, label: '', sub: '→' },
              { icon: Cpu, label: 'Sentinel Device', sub: 'AI Processing' },
              { icon: Zap, label: '', sub: '→' },
              { icon: BellRing, label: 'Alerts', sub: 'Telegram / SMS / Email' },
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
              <span className="text-xs font-heading font-semibold text-emerald-700">No internet required — everything processed on-site</span>
            </div>
          </div>
        </div>
      </section>

      {/* Capabilities */}
      {capabilities.map((section) => (
        <section key={section.category} className="py-20 odd:bg-surface even:bg-surface-alt">
          <div className="max-w-7xl mx-auto px-5">
            <div className="scroll-reveal mb-10">
              <SectionLabel>{section.category}</SectionLabel>
            </div>
            <div className="grid md:grid-cols-3 gap-6">
              {section.items.map(({ icon: Icon, title, desc }) => (
                <Card key={title} className="scroll-reveal" padding="lg">
                  <div className="w-11 h-11 rounded-xl bg-accent-blue-pale flex items-center justify-center mb-4">
                    <Icon size={20} className="text-accent-blue" />
                  </div>
                  <h3 className="font-heading text-base font-semibold text-content mb-2">{title}</h3>
                  <p className="text-sm text-content-body leading-relaxed">{desc}</p>
                </Card>
              ))}
            </div>
          </div>
        </section>
      ))}

      {/* Tech Specs */}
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
