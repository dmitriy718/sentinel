import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import {
  ShieldAlert, Users, Search, BellRing, Lock, Flame,
  FileStack, FileText, CalendarClock, Video,
} from 'lucide-react';

const features = [
  {
    icon: ShieldAlert,
    title: 'Object & Zone Alerts',
    description:
      'Detect supported object classes in operator-drawn areas and preserve the matching event clip. Tune each camera to the rules that matter at that location.',
    className: 'bento-wide',
    color: 'text-red-500',
    bg: 'bg-red-50',
  },
  {
    icon: Lock,
    title: 'Edge-First Processing',
    description:
      'Core capture and inference run on hardware you control. Remote notifications are optional, explicit, and configurable instead of being required for operation.',
    className: 'bento-wide',
    color: 'text-emerald-600',
    bg: 'bg-emerald-50',
  },
  {
    icon: Search,
    title: 'Structured Event Search',
    description:
      'Filter recorded events by time, camera, object type, and severity so operators can reach the relevant evidence without scrubbing an entire day.',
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
    title: 'Activity Heat Maps',
    description:
      'Aggregate on-frame activity into color-coded density views that help teams understand how monitored spaces are being used.',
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
    icon: CalendarClock,
    title: 'Profiles & Schedules',
    description:
      'Save detection settings and activate them on a schedule, while rejecting profiles that depend on capabilities unavailable on the installed device.',
    color: 'text-sky-600',
    bg: 'bg-sky-50',
  },
  {
    icon: Video,
    title: 'Live View · Zones · Timelapse',
    description:
      'View connected cameras, draw detection zones (with privacy masking in the GPU pipeline/API), and create compact timelapse summaries from locally managed footage.',
    className: 'bento-wide',
    color: 'text-cyan-600',
    bg: 'bg-cyan-50',
  },
  {
    icon: BellRing,
    title: 'Health & Resource Limits',
    description:
      'Track camera, storage, service, GPU, memory, and thermal health with bounded workloads designed for edge hardware.',
    color: 'text-slate-600',
    bg: 'bg-slate-100',
  },
  {
    icon: FileText,
    title: 'Retention & Privacy Controls',
    description:
      'Set footage retention, mask private areas, and keep incident evidence protected from routine cleanup.',
    color: 'text-blue-500',
    bg: 'bg-blue-50',
  },
];

export function BentoFeatures() {
  return (
    <section className="py-24 bg-surface-alt">
      <div className="max-w-7xl mx-auto px-5">
        <div className="scroll-reveal mb-12">
          <SectionLabel>Capabilities</SectionLabel>
          <h2 className="font-display text-section text-content max-w-3xl">
            Practical camera operations in one dashboard, sized for hardware at the edge.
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
