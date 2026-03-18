import { SEO } from '@/components/SEO';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { CtaBlock } from '@/components/sections/CtaBlock';
import {
  Store, Warehouse, ParkingSquare, Building2, ShieldAlert,
  Users, Car, Search, BellRing, BarChart3, Eye, ArrowRight,
  Flame, Sparkles, FileStack, FileText,
} from 'lucide-react';

const verticals = [
  {
    id: 'retail',
    icon: Store,
    title: 'Retail & Shops',
    tagline: 'Stop shrinkage. Understand traffic. Staff smarter.',
    description: 'Retail theft costs US businesses $112 billion annually. Sentinel detects shoplifting in progress, counts every customer through the door, and identifies your true peak hours — so you can staff based on data instead of guesses.',
    features: [
      { icon: ShieldAlert, text: 'Real-time theft, loitering, and queue-wait alerts with video clips' },
      { icon: Users, text: 'People counting, occupancy, and peak-hour analytics' },
      { icon: Flame, text: 'Heat maps — see where shoppers actually linger in the aisle' },
      { icon: Sparkles, text: 'AI video search: “red jacket at checkout” without scrubbing DVR' },
      { icon: BellRing, text: 'After-hours motion + daily digest to email or Telegram' },
    ],
    stat: { value: '$112B', label: 'Annual US retail shrinkage (NRF, 2025)' },
  },
  {
    id: 'warehouse',
    icon: Warehouse,
    title: 'Warehouses & Logistics',
    tagline: 'Secure your inventory. Monitor your docks. Protect your team.',
    description: 'Warehouses face unique security challenges: large perimeters, multiple access points, high-value inventory, and safety compliance requirements. Sentinel monitors it all with AI that understands the difference between a forklift operator and an unauthorized person in a restricted zone.',
    features: [
      { icon: Eye, text: 'Perimeter and restricted-zone detection with instant alerts' },
      { icon: ShieldAlert, text: 'Smoke & fire awareness for early visual warning in large spaces' },
      { icon: Sparkles, text: 'AI + smart search to reconstruct incidents in minutes' },
      { icon: FileStack, text: 'Incident cases — group related alerts with timeline export' },
      { icon: Car, text: 'Dock and yard vehicle visibility with ALPR where needed' },
    ],
    stat: { value: '23%', label: 'Of inventory shrinkage is from theft (NSI, 2025)' },
  },
  {
    id: 'parking',
    icon: ParkingSquare,
    title: 'Parking Management',
    tagline: 'Every spot tracked. Every vehicle identified. Every hour accounted for.',
    description: 'Whether you manage a retail parking lot, office garage, or multi-use facility, Sentinel tracks occupancy at the individual spot level. Know which vehicles belong to your customers and which have been sitting there for days. No gate hardware, no tickets, no sensors in the pavement.',
    features: [
      { icon: Car, text: 'Full ALPR: reads, search, and vehicle-of-interest watch lists' },
      { icon: Eye, text: 'Per-spot occupancy and duration — no pavement sensors' },
      { icon: BarChart3, text: 'Utilization trends and peak lot hours' },
      { icon: BellRing, text: 'Alerts when stays exceed policy; multi-channel notify' },
      { icon: Search, text: 'Smart search by plate or time range across cameras' },
    ],
    stat: { value: '30%', label: 'Average parking utilization improvement with data' },
  },
  {
    id: 'corporate',
    icon: Building2,
    title: 'Offices & Corporate',
    tagline: 'Professional security that respects privacy.',
    description: 'Corporate environments need security that doesn\'t feel intrusive. Sentinel monitors lobbies, server rooms, and restricted areas without sending footage to third-party clouds. All processing stays on-premises — your IT team controls the data, and your privacy policy remains bulletproof.',
    features: [
      { icon: ShieldAlert, text: 'Lobby, server room, and after-hours intrusion alerts' },
      { icon: Users, text: 'Occupancy and traffic analytics for space planning' },
      { icon: Sparkles, text: 'Investigations: natural-language search across all cameras' },
      { icon: FileText, text: 'Daily digest for facilities — no need to log in every morning' },
      { icon: Eye, text: '100% on-prem — your IT policy and privacy posture stay intact' },
    ],
    stat: { value: '100%', label: 'Data stays on your premises — guaranteed' },
  },
];

export function Solutions() {
  return (
    <>
      <SEO title="Solutions by Industry" description="Edge AI surveillance solutions for retail, warehouses, parking lots, and corporate facilities. Industry-specific features and ROI." path="/solutions" />
      {/* Hero */}
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl">
            <Badge variant="blue" dot className="mb-4">Solutions</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              Built for the businesses that can't afford to miss a thing.
            </h1>
            <p className="text-lg text-content-body leading-relaxed">
              Every business is different. A retail store needs people counting. A warehouse needs perimeter detection.
              A parking lot needs occupancy tracking. Sentinel handles all of it — with the same hardware,
              the same dashboard, and zero cloud dependency.
            </p>
          </div>
        </div>
      </section>

      {/* Verticals */}
      {verticals.map((v, i) => (
        <section key={v.id} id={v.id} className={`py-20 ${i % 2 === 0 ? 'bg-surface-alt' : 'bg-surface'}`}>
          <div className="max-w-7xl mx-auto px-5">
            <div className="grid lg:grid-cols-2 gap-12 items-start">
              <div className="scroll-reveal">
                <div className="flex items-center gap-3 mb-4">
                  <div className="w-10 h-10 rounded-xl bg-accent-blue-pale flex items-center justify-center">
                    <v.icon size={20} className="text-accent-blue" />
                  </div>
                  <SectionLabel className="mb-0">{v.title}</SectionLabel>
                </div>
                <h2 className="font-display text-section text-content mb-4">{v.tagline}</h2>
                <p className="text-content-body leading-relaxed mb-8">{v.description}</p>
                <Button href="/demo" size="sm">
                  Request a Demo <ArrowRight size={14} />
                </Button>
              </div>

              <div className="scroll-reveal space-y-4">
                {v.features.map(({ icon: Icon, text }) => (
                  <Card key={text} hover={false} padding="sm" className="flex items-center gap-4">
                    <div className="w-9 h-9 rounded-lg bg-accent-blue-pale flex items-center justify-center flex-shrink-0">
                      <Icon size={16} className="text-accent-blue" />
                    </div>
                    <p className="text-sm text-content-body">{text}</p>
                  </Card>
                ))}
                <div className="mt-6 p-4 rounded-xl bg-accent-blue-pale border border-blue-100">
                  <span className="font-heading text-2xl font-bold text-accent-blue">{v.stat.value}</span>
                  <p className="text-xs text-content-muted mt-1">{v.stat.label}</p>
                </div>
              </div>
            </div>
          </div>
        </section>
      ))}

      <CtaBlock />
    </>
  );
}
