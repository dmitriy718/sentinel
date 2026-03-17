import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import {
  ShieldAlert, Users, Car, Search, BellRing, Lock,
} from 'lucide-react';

const features = [
  {
    icon: ShieldAlert,
    title: 'Instant Threat Detection',
    description: 'Intrusions, weapons, theft, and suspicious behavior detected in real-time. You get an alert with a video clip before the event is even over.',
    className: 'bento-wide',
    color: 'text-red-500',
    bg: 'bg-red-50',
  },
  {
    icon: Users,
    title: 'People Counting',
    description: 'Know exactly how many customers are inside right now. Track peak hours, measure foot traffic, and make staffing decisions based on data.',
    color: 'text-violet-500',
    bg: 'bg-violet-50',
  },
  {
    icon: Car,
    title: 'Parking Intelligence',
    description: 'See every spot at a glance. Know which cars belong to customers and which have been sitting there for hours without anyone coming inside.',
    color: 'text-teal-500',
    bg: 'bg-teal-50',
  },
  {
    icon: Search,
    title: 'AI Video Search',
    description: '"Show me the person in a red jacket near the back door" — search your footage with plain English instead of scrubbing through hours of video.',
    color: 'text-amber-500',
    bg: 'bg-amber-50',
  },
  {
    icon: BellRing,
    title: 'Alerts That Matter',
    description: 'Telegram, email, SMS, or WhatsApp. The system learns your patterns and stops crying wolf — unusual after-hours activity gets flagged, rush hour doesn\'t.',
    className: 'bento-wide',
    color: 'text-blue-500',
    bg: 'bg-blue-50',
  },
  {
    icon: Lock,
    title: 'Your Data Stays Yours',
    description: 'Everything runs on-premises. No cloud dependency. No internet required. No third party ever sees your footage. Full privacy, zero data fees.',
    color: 'text-emerald-500',
    bg: 'bg-emerald-50',
  },
];

export function BentoFeatures() {
  return (
    <section className="py-24 bg-surface-alt">
      <div className="max-w-7xl mx-auto px-5">
        <div className="scroll-reveal mb-12">
          <SectionLabel>Capabilities</SectionLabel>
          <h2 className="font-display text-section text-content max-w-2xl">
            Everything your cameras should have been doing all along.
          </h2>
        </div>

        <div className="bento-grid">
          {features.map(({ icon: Icon, title, description, className, color, bg }) => (
            <Card
              key={title}
              className={`scroll-reveal group ${className ?? ''}`}
              padding="lg"
            >
              <div className={`w-12 h-12 rounded-xl ${bg} flex items-center justify-center mb-5 transition-transform duration-300 group-hover:scale-110`}>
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
