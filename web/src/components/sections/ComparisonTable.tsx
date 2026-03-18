import { SectionLabel } from '@/components/ui/SectionLabel';
import { Check, X } from 'lucide-react';

const rows = [
  { feature: 'Real-time AI detection & clips', traditional: false, cloud: true, sentinel: true },
  { feature: 'Live multi-camera view', traditional: 'Limited', cloud: true, sentinel: true },
  { feature: 'People counting & traffic analytics', traditional: false, cloud: 'Limited', sentinel: true },
  { feature: 'Heat map / dwell visualization', traditional: false, cloud: 'Add-on', sentinel: true },
  { feature: 'Parking + license plate (ALPR)', traditional: false, cloud: false, sentinel: true },
  { feature: 'AI video search (natural language)', traditional: false, cloud: true, sentinel: true },
  { feature: 'Structured smart search', traditional: false, cloud: true, sentinel: true },
  { feature: 'Incident / case builder', traditional: false, cloud: 'Varies', sentinel: true },
  { feature: 'Daily digest (email / Telegram)', traditional: false, cloud: 'Varies', sentinel: true },
  { feature: 'Face recognition workflow', traditional: false, cloud: true, sentinel: true },
  { feature: 'Queue & smoke/fire detection profiles', traditional: false, cloud: 'Add-on', sentinel: true },
  { feature: 'Scheduled detection profiles', traditional: false, cloud: 'Varies', sentinel: true },
  { feature: '100% on-premise processing', traditional: 'Sometimes', cloud: false, sentinel: true },
  { feature: 'Works without internet', traditional: 'Maybe', cloud: false, sentinel: true },
  { feature: 'Monthly per-camera data fees', traditional: '$0-50', cloud: '$199+/cam', sentinel: '$0' },
  { feature: '5-year total cost (4 cams)', traditional: '$2,000', cloud: '$60,000+', sentinel: '$32,400' },
];

function CellValue({ value }: { value: boolean | string }) {
  if (value === true) return <Check size={16} className="text-emerald-500" />;
  if (value === false) return <X size={16} className="text-red-400 opacity-60" />;
  return <span>{value}</span>;
}

export function ComparisonTable() {
  return (
    <section className="py-24 bg-surface">
      <div className="max-w-7xl mx-auto px-5">
        <div className="scroll-reveal mb-12">
          <SectionLabel>How We Compare</SectionLabel>
          <h2 className="font-display text-section text-content max-w-2xl">
            Traditional cameras vs. cloud vs. Sentinel.
          </h2>
          <p className="text-sm text-content-muted mt-3 max-w-2xl">
            Rows reflect what buyers most often compare: alerting, analytics, search, parking, incidents,
            and total cost of ownership.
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
                  Traditional
                </th>
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">
                  Cloud (Verkada, etc.)
                </th>
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-accent-blue">
                  Sentinel AI
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ feature, traditional, cloud, sentinel }) => (
                <tr
                  key={feature}
                  className="border-b border-border hover:bg-accent-blue-pale/30 transition-colors"
                >
                  <td className="py-3 px-4 text-content-body font-medium">{feature}</td>
                  <td className="py-3 px-4 text-content-muted">
                    <CellValue value={traditional} />
                  </td>
                  <td className="py-3 px-4 text-content-muted">
                    <CellValue value={cloud} />
                  </td>
                  <td className="py-3 px-4 text-accent-blue font-semibold">
                    <CellValue value={sentinel} />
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
