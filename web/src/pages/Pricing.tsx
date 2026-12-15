import { SEO, FAQSchema } from '@/components/SEO';
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { PLANS } from '@/lib/plans';
import { COMPANY, formatPrice } from '@/lib/utils';
import { Check, ArrowRight, HelpCircle, Minus, Plus } from 'lucide-react';

const faqs = [
  {
    q: 'What\'s included in the setup fee?',
    a: 'The setup fee covers the selected edge appliance, cameras (quantity depends on your plan), on-site professional installation, initial camera positioning and calibration, model configuration for your environment, and a dashboard walkthrough, as detailed in your written proposal.',
  },
  {
    q: 'Is there really a free trial?',
    a: 'Yes. After a brief site qualification and written 7-day trial authorization, we bring the complete system to your location, install it, and let you evaluate it for 7 full days with Standard-tier capabilities. If you decide not to proceed, we remove the trial hardware at no charge (subject to normal care while on site). No credit card is needed to start.',
  },
  {
    q: 'What happens if I cancel?',
    a: 'Under a standard paid-setup purchase deployment, once the setup fee is paid in full you own the installed hardware. The monthly software subscription covers ongoing updates, support, and new feature releases; if you cancel after completing purchase, local features licensed on the installed release continue to operate on-device without future updates or support. Trial or leased equipment follows the applicable written trial or lease agreement.',
  },
  {
    q: 'Do I need internet for Sentinel to work?',
    a: 'Core detection, recording, and the local dashboard continue on the edge when internet access is unavailable. Outbound email, Telegram, SMS, WhatsApp, remote support, and software updates require network connectivity.',
  },
  {
    q: 'Can I add more cameras later?',
    a: 'Yes. You can upgrade your plan at any time. Additional cameras are added during a scheduled on-site visit. Upgrading prorates the remaining time on your current billing cycle.',
  },
  {
    q: 'How does Sentinel compare to cloud camera costs?',
    a: 'Sentinel performs core inference locally, so it does not require a per-camera cloud video-processing plan. We provide a deployment-specific total-cost comparison during your consultation.',
  },
];

export function Pricing() {
  const navigate = useNavigate();
  const [openFaq, setOpenFaq] = useState<number | null>(null);
  const [loading, setLoading] = useState<string | null>(null);

  function handleCheckout(planId: string) {
    setLoading(planId);
    navigate(`/demo?plan=${encodeURIComponent(planId)}`);
  }

  return (
    <>
      <SEO title="Pricing" description="Transparent pricing for Sentinel AI edge surveillance. Three tiers starting at $149/month. Free 7-day trial, no credit card required." path="/pricing" />
      <FAQSchema faqs={faqs.map((f) => ({ question: f.q, answer: f.a }))} />
      {/* Hero */}
      <section className="pt-32 pb-8 bg-surface">
        <div className="max-w-7xl mx-auto px-5 text-center">
          <Badge variant="blue" dot className="mb-4">Pricing</Badge>
          <h1 className="font-display text-hero text-content mb-4 mx-auto max-w-2xl">
            Simple pricing. No surprises.
          </h1>
          <p className="text-lg text-content-body max-w-xl mx-auto">
            Edge hardware and installation included. No mandatory cloud video-processing plan.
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

      {/* Deployment-cost callout */}
      <section className="py-16 bg-accent-blue-pale border-y border-blue-100">
        <div className="max-w-3xl mx-auto px-5 text-center scroll-reveal">
          <h2 className="font-display text-2xl text-content mb-3">Price the whole deployment.</h2>
          <p className="text-content-body">
            Sentinel does not require a cloud video-processing plan for core inference. Your written
            proposal identifies hardware, installation, software, support, storage, networking, and any
            optional third-party notification costs for your actual site.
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
                  type="button"
                  aria-expanded={openFaq === i}
                  aria-controls={`pricing-faq-panel-${i}`}
                  onClick={() => setOpenFaq(openFaq === i ? null : i)}
                  className="w-full flex items-center justify-between gap-4 p-5 text-left hover:bg-surface-alt transition-colors"
                >
                  <span className="font-heading text-sm font-semibold text-content">{faq.q}</span>
                  {openFaq === i ? <Minus size={18} className="text-content-muted flex-shrink-0" /> : <Plus size={18} className="text-content-muted flex-shrink-0" />}
                </button>
                {openFaq === i && (
                  <div
                    id={`pricing-faq-panel-${i}`}
                    className="px-5 pb-5 text-sm text-content-body leading-relaxed border-t border-border pt-4"
                  >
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
