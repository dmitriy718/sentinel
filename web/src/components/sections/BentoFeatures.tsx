import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import {
  ShieldAlert, Users, Car, Search, BellRing, Lock, Flame, Sparkles,
  FileStack, FileText, UserCheck, Calculator, Video,
} from 'lucide-react';

/** Larger bento cells = highest buyer demand (alerts, privacy, AI search, people analytics). */
const features = [
  {
    icon: ShieldAlert,
    title: 'Real-Time AI Alerts',
    description:
      'Weapons, loitering, intrusion, smoke & fire, queue wait times, and plate reads — with video clips. Telegram, email, SMS, and WhatsApp. Your rules, your thresholds.',
    className: 'bento-wide',
    color: 'text-red-500',
    bg: 'bg-red-50',
  },
  {
    icon: Lock,
    title: 'Zero Cloud. Zero Data Fees.',
    description:
      'Everything runs on your NVIDIA Jetson. No footage leaves the building. Works without internet. Full privacy for regulated and security-conscious teams.',
    className: 'bento-wide',
    color: 'text-emerald-600',
    bg: 'bg-emerald-50',
  },
  {
    icon: Sparkles,
    title: 'AI Video Search + Smart Search',
    description:
      'Plain English: “person in red jacket at the back door.” Plus structured smart search by time, camera, and object type — find incidents in seconds, not hours.',
    className: 'bento-wide',
    color: 'text-violet-600',
    bg: 'bg-violet-50',
  },
  {
    icon: Users,
    title: 'People Counting & Analytics',
    description:
      'Live occupancy, entries/exits, peak hours, and foot-traffic trends. Data for staffing, layout, and operations — not guesswork.',
    color: 'text-violet-500',
    bg: 'bg-violet-50',
  },
  {
    icon: Flame,
    title: 'Heat Maps & Dwell',
    description:
      'See where people actually go. Color-coded activity density per camera to optimize layout, displays, and high-traffic zones.',
    color: 'text-orange-500',
    bg: 'bg-orange-50',
  },
  {
    icon: Car,
    title: 'Parking & License Plates',
    description:
      'Per-spot occupancy, duration, and ALPR — log plates, search reads, and watch lists with instant alerts. No in-pavement sensors.',
    color: 'text-teal-500',
    bg: 'bg-teal-50',
  },
  {
    icon: FileStack,
    title: 'Incidents & Daily Digest',
    description:
      'Build cases from related alerts with timelines and export. Automated daily or weekly email/Telegram summaries of activity and health.',
    color: 'text-indigo-500',
    bg: 'bg-indigo-50',
  },
  {
    icon: UserCheck,
    title: 'Face Recognition & Schedules',
    description:
      'Known-face galleries and match history. Auto-switch detection profiles by time and day — retail by day, hardened security by night.',
    color: 'text-sky-600',
    bg: 'bg-sky-50',
  },
  {
    icon: Video,
    title: 'Live View · Zones · Timelapse',
    description:
      'Multi-camera live feeds with overlays. Draw detection zones (queue, ALPR, smoke/fire). Compress overnight footage into quick timelapses.',
    className: 'bento-wide',
    color: 'text-cyan-600',
    bg: 'bg-cyan-50',
  },
  {
    icon: Calculator,
    title: 'ROI Calculator & Hotkeys',
    description:
      'Model savings vs. cloud per-camera fees. Power users jump to any screen with custom keyboard shortcuts.',
    color: 'text-slate-600',
    bg: 'bg-slate-100',
  },
  {
    icon: BellRing,
    title: 'System Health',
    description:
      'GPU, disk, thermals, and service status in the dashboard — know before hardware becomes an outage.',
    color: 'text-blue-500',
    bg: 'bg-blue-50',
  },
  {
    icon: FileText,
    title: 'Settings & Compliance',
    description:
      'Privacy zones, retention, notification preferences, and audit-friendly controls — IT stays in charge.',
    color: 'text-slate-500',
    bg: 'bg-slate-50',
  },
];

export function BentoFeatures() {
  return (
    <section className="py-24 bg-surface-alt">
      <div className="max-w-7xl mx-auto px-5">
        <div className="scroll-reveal mb-12">
          <SectionLabel>Capabilities</SectionLabel>
          <h2 className="font-display text-section text-content max-w-3xl">
            One dashboard. Every module your team expects from a modern AI VMS — without the cloud bill.
          </h2>
        </div>

        <div className="bento-grid">
          {features.map(({ icon: Icon, title, description, className, color, bg }) => (
            <Card
              key={title}
              className={`scroll-reveal group ${className ?? ''}`}
              padding="lg"
            >
              <div
                className={`w-12 h-12 rounded-xl ${bg} flex items-center justify-center mb-5 transition-transform duration-300 group-hover:scale-110`}
              >
                <Icon size={22} className={color} />
              </div>
              <h3 className="font-heading text-lg font-semibold text-content mb-2">{title}</h3>
              <p className="text-sm text-content-body leading-relaxed">{description}</p>
            </Card>
          ))}
        </div>
      </div>
    </section>
  );
}
