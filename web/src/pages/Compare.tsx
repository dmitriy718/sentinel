import { SEO } from '@/components/SEO';
import { Badge } from '@/components/ui/Badge';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Button } from '@/components/ui/Button';
import { CtaBlock } from '@/components/sections/CtaBlock';
import { ArrowRight, Shield, Wifi, Server, SlidersHorizontal } from 'lucide-react';

const rows = [
  { question: 'Where does core video inference run?', cloud: 'Usually provider-managed infrastructure or hardware', sentinel: 'On the installed edge device' },
  { question: 'Can local detection continue without internet?', cloud: 'Product and contract dependent', sentinel: 'Yes, on the local network' },
  { question: 'Who selects the camera hardware?', cloud: 'Often tied to a provider catalog', sentinel: 'Operator-selected supported USB or RTSP cameras' },
  { question: 'How is video retention controlled?', cloud: 'Provider tier or appliance dependent', sentinel: 'Local policy with incident evidence protection' },
  { question: 'Are outbound notifications required?', cloud: 'Product dependent', sentinel: 'No; integrations are optional' },
  { question: 'How is capacity determined?', cloud: 'Subscription and provider limits', sentinel: 'License, model, sources, and installed hardware' },
  { question: 'What should be priced?', cloud: 'Hardware, licenses, storage, bandwidth, support', sentinel: 'Hardware, installation, support, storage, and optional services' },
];

const advantages = [
  {
    icon: Shield,
    title: 'Know the data path',
    desc: 'Core video capture and inference remain on the installed device. Configured external notification providers may receive only the alert content an operator enables.',
    stat: 'Explicit integrations',
  },
  {
    icon: Wifi,
    title: 'Keep the local workflow available',
    desc: 'Internet loss does not stop local capture, inference, storage, or LAN dashboard access. Internet-based notifications pause until connectivity returns.',
    stat: 'LAN-first operation',
  },
  {
    icon: Server,
    title: 'Choose suitable edge hardware',
    desc: 'Use a supported ARM64 Jetson for compact installations or a supported x86 CUDA workstation when more resources are appropriate.',
    stat: 'ARM64 + x86',
  },
  {
    icon: SlidersHorizontal,
    title: 'Size before promising',
    desc: 'Camera count, source resolution, model size, thermal mode, storage, and retention are assessed together instead of relying on a universal performance claim.',
    stat: 'Measured deployment',
  },
];

export function Compare() {
  return (
    <>
      <SEO
        title="Compare Edge and Cloud Camera Architectures"
        description="A practical checklist for comparing Sentinel's edge-first camera operations with cloud-centric products, without invented vendor prices or guarantees."
        path="/compare"
      />
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl mb-16">
            <Badge variant="blue" dot className="mb-4">Comparison</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              Compare deployment models using questions you can verify.
            </h1>
            <p className="text-lg text-content-body leading-relaxed">
              Products, contracts, and prices change. This checklist describes Sentinel's current
              architecture and identifies the same questions you should ask any provider during a
              proof of concept.
            </p>
          </div>

          <div className="scroll-reveal overflow-x-auto mb-20">
            <table className="w-full text-sm border-collapse min-w-[700px]">
              <thead>
                <tr className="border-b-2 border-border">
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Evaluation question</th>
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Cloud-centric product</th>
                  <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-accent-blue">Sentinel</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.question} className="border-b border-border hover:bg-surface-alt transition-colors">
                    <td className="py-3 px-4 font-heading font-semibold text-content">{row.question}</td>
                    <td className="py-3 px-4 text-content-body">{row.cloud}</td>
                    <td className="py-3 px-4 text-accent-blue font-semibold">{row.sentinel}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="text-xs text-content-subtle mt-3 italic">
              Obtain written architecture, retention, security, support, and pricing terms from each
              vendor for your exact camera count and operating requirements.
            </p>
          </div>

          <SectionLabel>Sentinel's Edge Approach</SectionLabel>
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
              Validate It in a Demo <ArrowRight size={16} />
            </Button>
          </div>
        </div>
      </section>

      <CtaBlock />
    </>
  );
}
