import { SectionLabel } from '@/components/ui/SectionLabel';
import { Check } from 'lucide-react';

const rows = [
  { feature: 'Core video inference location', cloud: 'Provider-dependent', sentinel: 'On the installed device' },
  { feature: 'Internet needed for local detection', cloud: 'Often', sentinel: 'No' },
  { feature: 'USB and RTSP camera discovery', cloud: 'Varies', sentinel: 'Included' },
  { feature: 'Object and zone event clips', cloud: 'Varies', sentinel: 'Included' },
  { feature: 'Structured event search', cloud: 'Varies', sentinel: 'Included' },
  { feature: 'People counts and heat maps', cloud: 'Varies', sentinel: 'Included' },
  { feature: 'Incident evidence protection', cloud: 'Varies', sentinel: 'Included' },
  { feature: 'Retention and GPU-pipeline/API privacy-mask controls', cloud: 'Varies', sentinel: 'Included' },
  { feature: 'Supported deployment architecture', cloud: 'Provider hardware', sentinel: 'ARM64 Jetson or x86 CUDA' },
  { feature: 'Recurring service and notification cost', cloud: 'Contract-dependent', sentinel: 'Deployment-dependent' },
];

function SentinelValue({ value }: { value: string }) {
  return (
    <span className="inline-flex items-center gap-2">
      <Check size={16} className="text-emerald-500 flex-shrink-0" />
      {value}
    </span>
  );
}

export function ComparisonTable() {
  return (
    <section className="py-24 bg-surface">
      <div className="max-w-7xl mx-auto px-5">
        <div className="scroll-reveal mb-12">
          <SectionLabel>Deployment Checklist</SectionLabel>
          <h2 className="font-display text-section text-content max-w-2xl">
            Compare the architecture, not a fabricated price chart.
          </h2>
          <p className="text-sm text-content-muted mt-3 max-w-2xl">
            Cloud offerings and contracts vary. Sentinel states what this build provides and leaves
            vendor-specific cost and capability verification to your procurement review.
          </p>
        </div>

        <div className="scroll-reveal overflow-x-auto">
          <table className="w-full text-sm border-collapse min-w-[640px]">
            <thead>
              <tr className="border-b-2 border-border">
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">
                  Feature
                </th>
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">
                  Cloud-centric products
                </th>
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-accent-blue">
                  Sentinel AI
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ feature, cloud, sentinel }) => (
                <tr
                  key={feature}
                  className="border-b border-border hover:bg-accent-blue-pale/30 transition-colors"
                >
                  <td className="py-3 px-4 text-content-body font-medium">{feature}</td>
                  <td className="py-3 px-4 text-content-muted">
                    {cloud}
                  </td>
                  <td className="py-3 px-4 text-accent-blue font-semibold">
                    <SentinelValue value={sentinel} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
