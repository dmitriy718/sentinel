import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Star } from 'lucide-react';

const testimonials = [
  {
    quote: 'We caught a break-in attempt at 2am because Sentinel alerted us in real-time. Our old cameras would\'ve just recorded it for nobody to find until Monday morning.',
    name: 'Carlos M.',
    role: 'Owner, Auto Parts Warehouse',
    industry: 'Warehousing',
  },
  {
    quote: 'The people counting data changed how we schedule staff. We discovered our busiest window was Tuesday 11am-1pm, not Saturday afternoons like we assumed for years.',
    name: 'Rachel T.',
    role: 'General Manager, Retail Boutique',
    industry: 'Retail',
  },
  {
    quote: 'I was paying $400 a month to a cloud camera company. Sentinel does more, processes faster, and my footage stays on my property. The math was a no-brainer.',
    name: 'Derek W.',
    role: 'Property Manager',
    industry: 'Commercial Real Estate',
  },
];

export function Testimonials() {
  return (
    <section className="py-24 bg-surface-alt">
      <div className="max-w-7xl mx-auto px-5">
        <div className="text-center mb-16 scroll-reveal">
          <SectionLabel center>What Businesses Say</SectionLabel>
          <h2 className="font-display text-section text-content max-w-2xl mx-auto">
            Real results from real businesses.
          </h2>
        </div>

        <div className="grid md:grid-cols-3 gap-6">
          {testimonials.map((t) => (
            <Card key={t.name} className="scroll-reveal flex flex-col" padding="lg">
              <div className="flex gap-1 mb-4">
                {[1, 2, 3, 4, 5].map((s) => (
                  <Star key={s} size={14} className="text-amber-400 fill-amber-400" />
                ))}
              </div>
              <blockquote className="text-sm text-content-body leading-relaxed flex-1 mb-6">
                "{t.quote}"
              </blockquote>
              <div className="border-t border-border pt-4">
                <p className="font-heading text-sm font-semibold text-content">{t.name}</p>
                <p className="text-xs text-content-muted">{t.role}</p>
                <span className="inline-block mt-2 text-[10px] font-heading font-semibold tracking-wider uppercase text-accent-blue bg-accent-blue-pale px-2 py-0.5 rounded-full">
                  {t.industry}
                </span>
              </div>
            </Card>
          ))}
        </div>
      </div>
    </section>
  );
}
