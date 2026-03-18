import { SEO } from '@/components/SEO';
import { Badge } from '@/components/ui/Badge';
import { Card } from '@/components/ui/Card';
import { DemoForm } from '@/components/forms/DemoForm';
import { Calendar, Truck, Play, ThumbsUp, Clock, CheckCircle } from 'lucide-react';

const steps = [
  { icon: Calendar, title: 'Request a demo', desc: 'Fill out the form and we\'ll reach out within 24 hours.' },
  { icon: Truck, title: 'We come to you', desc: 'Our team brings the Sentinel hardware to your location.' },
  { icon: Play, title: 'See it live', desc: 'We set up the system with your cameras and show you the AI in action — in your space, not a slideshow.' },
  { icon: ThumbsUp, title: '7 days free', desc: 'Keep it running for a full week. Not impressed? We take it back. No charge, no hassle.' },
];

export function Demo() {
  return (
    <>
      <SEO title="Request a Free Demo" description="Book a free on-site demo of Sentinel AI. We bring the hardware to your location, set it up with your cameras, and let you try it for 7 days free." path="/demo" />
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="grid lg:grid-cols-2 gap-16 items-start">
            {/* Left: context */}
            <div>
              <Badge variant="emerald" dot className="mb-4">Free Demo</Badge>
              <h1 className="font-display text-hero text-content mb-6">
                See Sentinel in your space. Not a slideshow.
              </h1>
              <p className="text-lg text-content-body leading-relaxed mb-10">
                We don't do generic product demos over Zoom. We bring the hardware to your location,
                connect it to your cameras, and let you see what the AI detects in your actual environment.
                If you're not convinced after 7 days, we take everything back. No cost, no obligation.
              </p>

              {/* How it works */}
              <h3 className="font-heading text-sm font-semibold tracking-wider uppercase text-accent-blue mb-6">
                How it works
              </h3>
              <div className="space-y-6">
                {steps.map(({ icon: Icon, title, desc }, i) => (
                  <div key={title} className="flex items-start gap-4">
                    <div className="w-10 h-10 rounded-xl bg-accent-blue-pale border border-blue-200 flex items-center justify-center flex-shrink-0">
                      <Icon size={18} className="text-accent-blue" />
                    </div>
                    <div>
                      <h4 className="font-heading text-sm font-semibold text-content">
                        <span className="text-accent-blue mr-1">{i + 1}.</span> {title}
                      </h4>
                      <p className="text-sm text-content-body mt-0.5">{desc}</p>
                    </div>
                  </div>
                ))}
              </div>

              <div className="mt-10 flex items-center gap-6 text-sm text-content-muted">
                <span className="flex items-center gap-1.5"><Clock size={14} /> 24hr response</span>
                <span className="flex items-center gap-1.5"><CheckCircle size={14} /> No credit card</span>
                <span className="flex items-center gap-1.5"><ThumbsUp size={14} /> Zero obligation</span>
              </div>
            </div>

            {/* Right: form */}
            <div className="lg:sticky lg:top-28">
              <Card padding="lg" className="shadow-elevated">
                <h3 className="font-heading text-lg font-semibold text-content mb-1">Book Your Demo</h3>
                <p className="text-sm text-content-muted mb-6">
                  We'll reach out within 24 hours to schedule your on-site demo.
                </p>
                <DemoForm />
              </Card>
            </div>
          </div>
        </div>
      </section>
    </>
  );
}
