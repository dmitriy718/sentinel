import { SEO } from '@/components/SEO';
import { Badge } from '@/components/ui/Badge';
import { SectionLabel } from '@/components/ui/SectionLabel';
import { Card } from '@/components/ui/Card';
import { CtaBlock } from '@/components/sections/CtaBlock';
import { Shield, Eye, Lock, Cpu, Heart, Target, Lightbulb, MapPin } from 'lucide-react';

const values = [
  {
    icon: Lock,
    title: 'Privacy by Design',
    desc: 'We built Sentinel because we believe businesses deserve security without surveillance of their own data. Your footage is yours. Period.',
  },
  {
    icon: Target,
    title: 'Simplicity Over Complexity',
    desc: 'Enterprise-grade AI shouldn\'t require an enterprise IT department. Sentinel works out of the box with zero cloud configuration, zero network architecture, and zero ongoing maintenance.',
  },
  {
    icon: Lightbulb,
    title: 'Honest Technology',
    desc: 'No buzzwords, no vaporware. Every feature on our website is running in production today. If it\'s not built yet, we don\'t list it.',
  },
  {
    icon: Heart,
    title: 'Local Business, Local Support',
    desc: 'We\'re based in the Greenville / Spartanburg area and we install every system ourselves. When you call support, you talk to the people who built the product.',
  },
];

export function About() {
  return (
    <>
      <SEO title="About Horizon Services" description="Horizon Services builds privacy-first edge AI surveillance for businesses. Based in the Greenville/Spartanburg, SC area." path="/about" />
      {/* Hero */}
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl">
            <Badge variant="blue" dot className="mb-4">About Us</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              We built the security system we couldn't find anywhere else.
            </h1>
            <p className="text-lg text-content-body leading-relaxed">
              Horizon Services started with a simple frustration: every AI security camera on the market
              required sending footage to someone else's cloud. For businesses that handle sensitive
              operations, that's not security — it's a liability. So we built Sentinel.
            </p>
          </div>
        </div>
      </section>

      {/* Story */}
      <section className="py-20 bg-surface-alt">
        <div className="max-w-7xl mx-auto px-5">
          <div className="grid lg:grid-cols-2 gap-16 items-center">
            <div className="scroll-reveal">
              <SectionLabel>Our Story</SectionLabel>
              <h2 className="font-display text-section text-content mb-6">
                From frustration to a product that changes the game.
              </h2>
              <div className="space-y-4 text-content-body leading-relaxed">
                <p>
                  In 2024, a client asked us to recommend an AI camera system that would process footage locally —
                  no cloud uploads, no third-party data handling, no recurring cloud processing fees. We searched
                  the market and found nothing.
                </p>
                <p>
                  Every solution either required mandatory cloud subscriptions (Verkada charges up to $1,799/camera/year),
                  sent footage to third-party servers for processing, or locked you into proprietary hardware
                  that became useless if you stopped paying.
                </p>
                <p>
                  So we built what we couldn't buy. Sentinel runs on NVIDIA Jetson — a palm-sized AI computer that
                  processes video feeds locally with the same neural network models used by cloud providers,
                  but without ever sending a single frame off-premises.
                </p>
                <p>
                  Today, Sentinel protects businesses across Greenville, Spartanburg, and the Upstate SC area — from retail shops tracking foot traffic
                  to warehouses monitoring 24/7 perimeter security. Every deployment runs entirely on-site, and every
                  customer owns their data completely.
                </p>
              </div>
            </div>
            <div className="scroll-reveal">
              <Card hover={false} padding="lg" className="bg-surface-dark border-slate-700">
                <div className="space-y-6">
                  {[
                    { icon: Cpu, stat: 'NVIDIA Jetson Orin Nano', label: 'Edge AI processor' },
                    { icon: Eye, stat: 'YOLOv8 + TensorRT', label: 'Detection framework' },
                    { icon: Shield, stat: '100% On-Premise', label: 'Data processing' },
                    { icon: MapPin, stat: 'Greenville / Spartanburg, SC', label: 'Based and operated' },
                  ].map(({ icon: Icon, stat, label }) => (
                    <div key={stat} className="flex items-center gap-4">
                      <div className="w-10 h-10 rounded-xl bg-accent-blue/10 flex items-center justify-center flex-shrink-0">
                        <Icon size={18} className="text-accent-blue" />
                      </div>
                      <div>
                        <p className="font-heading text-sm font-semibold text-white">{stat}</p>
                        <p className="text-xs text-slate-400">{label}</p>
                      </div>
                    </div>
                  ))}
                </div>
              </Card>
            </div>
          </div>
        </div>
      </section>

      {/* Values */}
      <section className="py-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="text-center mb-12 scroll-reveal">
            <SectionLabel center>Our Values</SectionLabel>
            <h2 className="font-display text-section text-content mx-auto max-w-2xl">
              What we believe shapes what we build.
            </h2>
          </div>
          <div className="grid md:grid-cols-2 gap-6 max-w-4xl mx-auto">
            {values.map(({ icon: Icon, title, desc }) => (
              <Card key={title} className="scroll-reveal" padding="lg">
                <div className="w-11 h-11 rounded-xl bg-accent-blue-pale flex items-center justify-center mb-4">
                  <Icon size={20} className="text-accent-blue" />
                </div>
                <h3 className="font-heading text-base font-semibold text-content mb-2">{title}</h3>
                <p className="text-sm text-content-body leading-relaxed">{desc}</p>
              </Card>
            ))}
          </div>
        </div>
      </section>

      <CtaBlock
        title="Want to work with us?"
        subtitle="We're always looking for businesses in Greenville, Spartanburg, and the surrounding Upstate SC area that take security and privacy seriously. Let's talk about what Sentinel can do for your operation."
      />
    </>
  );
}
