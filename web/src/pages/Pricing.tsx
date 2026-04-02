import { SEO } from '@/components/SEO';
import { useState } from 'react';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { PLANS, createCheckoutSession } from '@/lib/stripe';
import { COMPANY, formatPrice } from '@/lib/utils';
import { Check, ArrowRight, HelpCircle, Minus, Plus } from 'lucide-react';

const faqs = [
  {
    q: 'What\'s included in the setup fee?',
    a: 'The setup fee covers the NVIDIA Jetson Orin Nano hardware, cameras (quantity depends on your plan), on-site professional installation, initial camera positioning and calibration, AI model configuration for your specific environment, and a walkthrough of the dashboard with your team.',
  },
  {
    q: 'Is there really a free trial?',
    a: 'Yes. We bring the complete system to your location, install it, and let you use it for 7 full days with the Standard tier features. If you\'re not convinced, we remove the hardware at no charge. No credit card needed to start the trial.',
  },
  {
    q: 'What happens if I cancel?',
    a: 'You keep the hardware. The software subscription covers ongoing updates, support, and new feature releases. If you cancel, the system continues to function with the features available at cancellation, but you won\'t receive future updates or support.',
  },
  {
    q: 'Do I need internet for Sentinel to work?',
    a: 'No. All AI processing, recording, and local alerting works completely offline. Internet is only needed if you want to receive Telegram, SMS, or email alerts, or access the dashboard remotely. The core surveillance and detection system is fully independent.',
  },
  {
    q: 'Can I add more cameras later?',
    a: 'Yes. You can upgrade your plan at any time. Additional cameras are added during a scheduled on-site visit. Upgrading prorates the remaining time on your current billing cycle.',
  },
  {
    q: 'How does Sentinel compare to cloud camera costs?',
    a: 'Cloud-based systems like Verkada charge $199-$1,799 per camera per year in recurring license fees on top of hardware costs. Over 5 years with 4 cameras, a typical cloud setup costs $60,000+. Sentinel\'s total 5-year cost for the Premium tier is $32,400 — with no data leaving your building.',
  },
];

export function Pricing() {
  const [openFaq, setOpenFaq] = useState<number | null>(null);
  const [loading, setLoading] = useState<string | null>(null);

  async function handleCheckout(planId: string) {
    setLoading(planId);
    const url = await createCheckoutSession(planId);
    if (url) {
      window.location.href = url;
    } else {
      window.location.href = '/demo';
    }
    setLoading(null);
  }

  return (
    <>
      <SEO title="Pricing" description="Transparent pricing for Sentinel AI edge surveillance. Three tiers starting at $149/month. Free 7-day trial, no credit card required." path="/pricing" />
      {/* Hero */}
      <section className="pt-32 pb-8 bg-surface">
        <div className="max-w-7xl mx-auto px-5 text-center">
          <Badge variant="blue" dot className="mb-4">Pricing</Badge>
          <h1 className="font-display text-hero text-content mb-4 mx-auto max-w-2xl">
            Simple pricing. No surprises.
          </h1>
          <p className="text-lg text-content-body max-w-xl mx-auto">
            Hardware included. Installation included. No cloud fees. Cancel anytime.
          </p>
        </div>
      </section>

      {/* Pricing cards */}
      <section className="py-16 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="grid md:grid-cols-3 gap-6 max-w-5xl mx-auto">
            {PLANS.map((plan) => (
              <Card
                key={plan.id}
                className={`scroll-reveal relative flex flex-col ${plan.popular ? 'border-accent-blue border-2 shadow-glow-blue' : ''}`}
                padding="lg"
              >
                {plan.popular && (
                  <div className="absolute -top-3 left-1/2 -translate-x-1/2">
                    <Badge variant="blue">Most Popular</Badge>
                  </div>
                )}

                <div className="mb-6">
                  <h3 className="font-heading text-xs font-semibold tracking-[0.15em] uppercase text-content-muted mb-2">
                    {plan.name}
                  </h3>
                  <div className="flex items-baseline gap-1">
                    <span className="font-display text-4xl text-content">{formatPrice(plan.price)}</span>
                    <span className="text-sm text-content-muted">/{plan.period}</span>
                  </div>
                  <p className="text-xs text-content-muted mt-2">
                    {formatPrice(plan.setup)} setup (hardware + installation)
                  </p>
                </div>

                <div className="text-xs text-content-body font-medium pb-4 border-b border-border mb-4">
                  {plan.cameras} camera{plan.cameras > 1 ? 's' : ''} included
                </div>

                <ul className="space-y-3 flex-1 mb-8">
                  {plan.features.map((feature) => (
                    <li key={feature} className="flex items-start gap-2.5 text-sm text-content-body">
                      <Check size={16} className="text-accent-blue flex-shrink-0 mt-0.5" />
                      <span>{feature}</span>
                    </li>
                  ))}
                </ul>

                <Button
                  variant={plan.popular ? 'primary' : 'secondary'}
                  className="w-full"
                  glow={plan.popular}
                  onClick={() => handleCheckout(plan.id)}
                  disabled={loading === plan.id}
                >
                  {loading === plan.id ? 'Loading...' : 'Start Free Trial'} <ArrowRight size={14} />
                </Button>
              </Card>
            ))}
          </div>

          {/* Custom */}
          <div className="max-w-5xl mx-auto mt-8 scroll-reveal">
            <Card hover={false} className="flex flex-col sm:flex-row items-center justify-between gap-4 bg-surface-alt" padding="md">
              <div>
                <h3 className="font-heading text-base font-semibold text-content">Need more than 4 cameras?</h3>
                <p className="text-sm text-content-body">
                  Contact us for a custom deployment plan with volume pricing, or call {COMPANY.phone} to talk through scope.
                </p>
              </div>
              <Button href="/contact" variant="secondary" size="sm" className="whitespace-nowrap">
                Get Custom Quote
              </Button>
            </Card>
          </div>
        </div>
      </section>

      {/* Zero cloud fees callout */}
      <section className="py-16 bg-accent-blue-pale border-y border-blue-100">
        <div className="max-w-3xl mx-auto px-5 text-center scroll-reveal">
          <h2 className="font-display text-2xl text-content mb-3">$0 monthly cloud fees. Forever.</h2>
          <p className="text-content-body">
            Unlike Verkada ($199-$1,799/camera/year), Rhombus ($149/camera/year), and other cloud providers,
            Sentinel processes everything locally. Your subscription covers software updates, support, and new features —
            never cloud processing or data storage fees.
          </p>
        </div>
      </section>

      {/* FAQ */}
      <section className="py-20 bg-surface">
        <div className="max-w-3xl mx-auto px-5">
          <div className="text-center mb-12 scroll-reveal">
            <SectionLabel center>Frequently Asked Questions</SectionLabel>
            <h2 className="font-display text-section text-content">Common questions, straight answers.</h2>
          </div>

          <div className="space-y-3">
            {faqs.map((faq, i) => (
              <div key={i} className="scroll-reveal border border-border rounded-xl overflow-hidden">
                <button
                  onClick={() => setOpenFaq(openFaq === i ? null : i)}
                  className="w-full flex items-center justify-between gap-4 p-5 text-left hover:bg-surface-alt transition-colors"
                >
                  <span className="font-heading text-sm font-semibold text-content">{faq.q}</span>
                  {openFaq === i ? <Minus size={18} className="text-content-muted flex-shrink-0" /> : <Plus size={18} className="text-content-muted flex-shrink-0" />}
                </button>
                {openFaq === i && (
                  <div className="px-5 pb-5 text-sm text-content-body leading-relaxed border-t border-border pt-4">
                    {faq.a}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      </section>

      {/* CTA */}
      <section className="py-20 bg-surface-alt">
        <div className="max-w-3xl mx-auto px-5 text-center scroll-reveal">
          <HelpCircle size={32} className="text-accent-blue mx-auto mb-4" />
          <h2 className="font-display text-2xl text-content mb-3">Still have questions?</h2>
          <p className="text-content-body mb-6">
            Talk to a real person. No sales pressure, no chatbots. Call {COMPANY.phone} or send us a note.
          </p>
          <div className="flex flex-wrap justify-center gap-4">
            <Button href="/demo">Request a Demo</Button>
            <Button href="/contact" variant="secondary">Contact Us</Button>
          </div>
        </div>
      </section>
    </>
  );
}
