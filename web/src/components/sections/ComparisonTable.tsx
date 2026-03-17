import { SectionLabel } from '@/components/ui/SectionLabel';
import { Check, X } from 'lucide-react';

const rows = [
  { feature: 'Real-time AI detection', traditional: false, cloud: true, sentinel: true },
  { feature: 'People counting', traditional: false, cloud: 'Limited', sentinel: true },
  { feature: 'Parking management', traditional: false, cloud: false, sentinel: true },
  { feature: 'AI video search', traditional: false, cloud: true, sentinel: true },
  { feature: 'Cloud dependency', traditional: 'Some', cloud: 'Required', sentinel: 'None' },
  { feature: 'Monthly data fees', traditional: '$0-50', cloud: '$199+/cam', sentinel: '$0' },
  { feature: 'Your data stays local', traditional: 'Sometimes', cloud: false, sentinel: true },
  { feature: 'Works without internet', traditional: 'Maybe', cloud: false, sentinel: true },
  { feature: 'Setup time', traditional: 'Days', cloud: 'Hours', sentinel: '<1 hour' },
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
        </div>

        <div className="scroll-reveal overflow-x-auto">
          <table className="w-full text-sm border-collapse min-w-[600px]">
            <thead>
              <tr className="border-b-2 border-border">
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Feature</th>
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Traditional</th>
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-content-muted">Cloud (Verkada, etc.)</th>
                <th className="text-left py-3 px-4 font-heading text-xs tracking-wider uppercase text-accent-blue">Sentinel AI</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(({ feature, traditional, cloud, sentinel }) => (
                <tr key={feature} className="border-b border-border hover:bg-accent-blue-pale/30 transition-colors">
                  <td className="py-3 px-4 text-content-body font-medium">{feature}</td>
                  <td className="py-3 px-4 text-content-muted"><CellValue value={traditional} /></td>
                  <td className="py-3 px-4 text-content-muted"><CellValue value={cloud} /></td>
                  <td className="py-3 px-4 text-accent-blue font-semibold"><CellValue value={sentinel} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
