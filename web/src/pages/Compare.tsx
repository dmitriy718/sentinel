import { SEO } from '@/components/SEO';
import { Badge } from '@/components/ui/Badge';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { CtaBlock } from '@/components/sections/CtaBlock';
import { Check, X, ArrowRight, DollarSign, Shield, Wifi, Cloud, Server } from 'lucide-react';

const competitors = [
  { name: 'Verkada', type: 'Cloud', camerasCost: '$500-$4,700', licenseCost: '$199-$1,799/yr/cam', fiveYearCost: '$60,000+', privacy: 'Low — 2021 breach', local: false },
  { name: 'Rhombus', type: 'Cloud-Edge', camerasCost: '$399-$3,299', licenseCost: '$149+/yr/cam', fiveYearCost: '$45,000+', privacy: 'Medium', local: false },
  { name: 'Spot AI', type: 'Cloud', camerasCost: 'Free cameras', licenseCost: '~$50/mo/cam', fiveYearCost: '$48,000+', privacy: 'Low', local: false },
  { name: 'Eagle Eye', type: 'Cloud', camerasCost: 'Varies', licenseCost: '$5-30/mo/cam', fiveYearCost: '$30,000+', privacy: 'Medium', local: false },
  { name: 'Sentinel AI', type: 'Edge (Local)', camerasCost: 'Included in setup', licenseCost: '$0 cloud fees', fiveYearCost: '$32,400', privacy: '100% Local', local: true },
];

const advantages = [
  {
    icon: Shield,
    title: 'Your data never leaves your building',
    desc: 'Cloud competitors upload every frame to their servers for processing. Sentinel processes everything on a local device — footage never touches the internet.',
    stat: '0 bytes uploaded',
  },
  {
    icon: DollarSign,
    title: 'No recurring cloud fees',
    desc: 'Verkada charges up to $1,799 per camera per year for cloud processing licenses. Sentinel\'s subscription covers software updates and support — not cloud compute you don\'t need.',
    stat: '$0/month data fees',
  },
  {
    icon: Wifi,
    title: 'Works without internet',
    desc: 'Cloud cameras become expensive paperweights when the internet goes down. Sentinel\'s detection, recording, and local alerting all continue uninterrupted.',
    stat: '100% offline capable',
  },
  {
    icon: Server,
    title: 'No vendor lock-in',
    desc: 'Cancel Verkada\'s license and your cameras stop working. Sentinel hardware is yours to keep and the core system continues functioning after subscription ends.',
    stat: 'You own the hardware',
  },
];

export function Compare() {
  return (
    <>
      <SEO title="Compare Sentinel AI vs Cloud Surveillance" description="See how Sentinel AI compares to Verkada, Rhombus, Spot AI, and Eagle Eye. 100% local processing, no cloud fees, lower total cost." path="/compare" />
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl mb-16">
            <Badge variant="blue" dot className="mb-4">Comparison</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              How Sentinel compares to cloud surveillance.
            </h1>
            <p className="text-lg text-content-body leading-relaxed">
              The AI surveillance market is dominated by cloud-first platforms that charge per-camera license fees
              and require your footage to leave your premises. Here's how Sentinel's edge AI approach compares.
            </p>
          </div>

          {/* Comparison table */}
          <div className="scroll-reveal overflow-x-auto mb-20">
            <table className="w-full text-sm border-collapse min-w-[700px]">
              <thead>
                <tr className="border-b-2 border-border">
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Provider</th>
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Model</th>
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Camera Cost</th>
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">License Cost</th>
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">5-Year (4 cams)</th>
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Data Privacy</th>
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Offline?</th>
                </tr>
              </thead>
              <tbody>
                {competitors.map((c) => (
                  <tr key={c.name} className={`border-b border-border ${c.local ? 'bg-accent-blue-pale' : 'hover:bg-surface-alt'} transition-colors`}>
                    <td className={`py-3 px-4 font-heading font-semibold ${c.local ? 'text-accent-blue' : 'text-content'}`}>{c.name}</td>
                    <td className="py-3 px-4 text-content-body">{c.type}</td>
                    <td className="py-3 px-4 text-content-body">{c.camerasCost}</td>
                    <td className={`py-3 px-4 ${c.local ? 'text-accent-blue font-semibold' : 'text-content-body'}`}>{c.licenseCost}</td>
                    <td className={`py-3 px-4 font-medium ${c.local ? 'text-accent-blue' : 'text-content-body'}`}>{c.fiveYearCost}</td>
                    <td className={`py-3 px-4 ${c.local ? 'text-accent-blue font-semibold' : 'text-content-body'}`}>{c.privacy}</td>
                    <td className="py-3 px-4">
                      {c.local ? <Check size={16} className="text-emerald-500" /> : <X size={16} className="text-red-400 opacity-60" />}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="text-xs text-content-subtle mt-3 italic">
              Pricing data sourced from publicly available information and third-party reviews as of March 2026.
              5-year costs assume Premium/Standard tier with 4 cameras including hardware, installation, and all recurring fees.
            </p>
          </div>

          {/* Advantages */}
          <SectionLabel>Why Edge AI Wins</SectionLabel>
          <div className="grid md:grid-cols-2 gap-6 mt-8">
            {advantages.map(({ icon: Icon, title, desc, stat }) => (
              <Card key={title} className="scroll-reveal" padding="lg">
                <div className="flex items-start gap-4">
                  <div className="w-11 h-11 rounded-xl bg-accent-blue-pale flex items-center justify-center flex-shrink-0">
                    <Icon size={20} className="text-accent-blue" />
                  </div>
                  <div>
                    <h3 className="font-heading text-base font-semibold text-content mb-1">{title}</h3>
                    <p className="text-sm text-content-body leading-relaxed mb-3">{desc}</p>
                    <span className="inline-block text-xs font-heading font-semibold text-accent-blue bg-accent-blue-pale px-2.5 py-1 rounded-full">
                      {stat}
                    </span>
                  </div>
                </div>
              </Card>
            ))}
          </div>

          <div className="text-center mt-12 scroll-reveal">
            <Button href="/demo" size="lg" glow>
              See the Difference Live <ArrowRight size={16} />
            </Button>
          </div>
        </div>
      </section>

      <CtaBlock />
    </>
  );
}
