import { SEO } from '@/components/SEO';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { CtaBlock } from '@/components/sections/CtaBlock';
import {
  Store, Warehouse, Building2, ShieldAlert, Users, Search, BellRing,
  Eye, ArrowRight, Flame, FileStack, FileText,
} from 'lucide-react';

const verticals = [
  {
    id: 'retail',
    icon: Store,
    title: 'Retail & Shops',
    tagline: 'Understand traffic and review exceptions faster.',
    description: 'Sentinel gives store teams local people counts, heat maps, zone events, and searchable evidence without making internet access part of the core video path.',
    features: [
      { icon: ShieldAlert, text: 'Supported object and restricted-zone alerts with event clips' },
      { icon: Users, text: 'People counting, occupancy, and peak-period analytics' },
      { icon: Flame, text: 'Activity heat maps for monitored spaces' },
      { icon: Search, text: 'Structured search by camera, time, object, and severity' },
      { icon: BellRing, text: 'After-hours profiles and scheduled operational digests' },
    ],
    emphasis: { value: 'Local', label: 'Core video inference and event storage' },
  },
  {
    id: 'warehouse',
    icon: Warehouse,
    title: 'Warehouses & Logistics',
    tagline: 'Watch access points and preserve investigation context.',
    description: 'Large sites need reliable camera health, clear zone rules, and durable evidence. Sentinel centralizes those workflows while keeping workloads bounded for the installed edge hardware.',
    features: [
      { icon: Eye, text: 'Perimeter and restricted-zone object detection' },
      { icon: ShieldAlert, text: 'Severity, acknowledgement, and review workflows' },
      { icon: Search, text: 'Bounded event search across authorized cameras' },
      { icon: FileStack, text: 'Incident cases that protect linked evidence from cleanup' },
      { icon: BellRing, text: 'Camera, service, storage, GPU, and thermal health visibility' },
    ],
    emphasis: { value: 'Durable', label: 'Clip finalization and incident evidence handling' },
  },
  {
    id: 'corporate',
    icon: Building2,
    title: 'Offices & Facilities',
    tagline: 'Useful operations data with explicit privacy controls.',
    description: 'Facilities teams can monitor entrances and restricted spaces, measure occupancy trends, mask private regions, and set retention without handing the core video workload to a mandatory cloud service.',
    features: [
      { icon: ShieldAlert, text: 'Entrance, server-room, and after-hours zone rules' },
      { icon: Users, text: 'Occupancy and traffic analytics for space planning' },
      { icon: Search, text: 'Structured investigation search with tenant isolation' },
      { icon: FileText, text: 'Scheduled summaries through configured channels' },
      { icon: Eye, text: 'GPU-pipeline/API privacy masking and operator-managed evidence retention' },
    ],
    emphasis: { value: 'Explicit', label: 'Local and optional external data paths' },
  },
];

export function Solutions() {
  return (
    <>
      <SEO
        title="Solutions by Industry"
        description="Edge-first camera operations for retail, warehouses, and facilities using local alerts, people analytics, structured search, and incident evidence."
        path="/solutions"
      />
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl">
            <Badge variant="blue" dot className="mb-4">Solutions</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              A simple operating layer for cameras your team already understands.
            </h1>
            <p className="text-lg text-content-body leading-relaxed">
              Deploy only the capabilities your site needs. Sentinel uses the same guarded camera,
              alert, search, incident, analytics, and health workflows across supported edge hardware,
              while each installation retains control of its configuration and data paths.
            </p>
          </div>
        </div>
      </section>

      {verticals.map((vertical, index) => (
        <section key={vertical.id} id={vertical.id} className={`py-20 ${index % 2 === 0 ? 'bg-surface-alt' : 'bg-surface'}`}>
          <div className="max-w-7xl mx-auto px-5">
            <div className="grid lg:grid-cols-2 gap-12 items-start">
              <div className="scroll-reveal">
                <div className="flex items-center gap-3 mb-4">
                  <div className="w-10 h-10 rounded-xl bg-accent-blue-pale flex items-center justify-center">
                    <vertical.icon size={20} className="text-accent-blue" />
                  </div>
                  <SectionLabel className="mb-0">{vertical.title}</SectionLabel>
                </div>
                <h2 className="font-display text-section text-content mb-4">{vertical.tagline}</h2>
                <p className="text-content-body leading-relaxed mb-8">{vertical.description}</p>
                <Button href="/demo" size="sm">
                  Request a Demo <ArrowRight size={14} />
                </Button>
              </div>

              <div className="scroll-reveal space-y-4">
                {vertical.features.map(({ icon: Icon, text }) => (
                  <Card key={text} hover={false} padding="sm" className="flex items-center gap-4">
                    <div className="w-9 h-9 rounded-lg bg-accent-blue-pale flex items-center justify-center flex-shrink-0">
                      <Icon size={16} className="text-accent-blue" />
                    </div>
                    <p className="text-sm text-content-body">{text}</p>
                  </Card>
                ))}
                <div className="mt-6 p-4 rounded-xl bg-accent-blue-pale border border-blue-100">
                  <span className="font-heading text-2xl font-bold text-accent-blue">{vertical.emphasis.value}</span>
                  <p className="text-xs text-content-muted mt-1">{vertical.emphasis.label}</p>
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
