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
    desc: 'Core video operations stay on installed hardware, while any outbound integration is explicit and controlled by the operator.',
  },
  {
    icon: Target,
    title: 'Simplicity Over Complexity',
    desc: 'Camera setup, capability discovery, health checks, and guarded defaults reduce routine complexity while leaving deployment choices visible.',
  },
  {
    icon: Lightbulb,
    title: 'Honest Technology',
    desc: 'The product and this website distinguish supported features from unavailable capabilities, and performance is measured on the actual installation.',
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
              Horizon Services started with a practical question: could useful camera intelligence run
              close to the cameras, with clear data paths and hardware the operator understands? Sentinel
              is our answer to that deployment problem.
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
                  Sentinel began as an edge prototype on an NVIDIA Jetson Orin Nano. That constraint shaped
                  the product: shared inference resources, bounded queues, local storage policies, and an
                  interface that stays approachable on a compact appliance.
                </p>
                <p>
                  The runtime now supports both ARM64 Jetson deployments and supported x86 CUDA workstations.
                  It summarizes the hardware it is actually running on instead of presenting the development
                  board as a permanent product identity.
                </p>
                <p>
                  Core camera capture, inference, event storage, and dashboard access are local. Notifications
                  and other external integrations remain optional, and their data paths are documented rather
                  than being hidden behind an absolute privacy claim.
                </p>
                <p>
                  We are developing Sentinel for straightforward installations in Greenville, Spartanburg,
                  and the surrounding Upstate SC area, with deployment sizing and validation performed against
                  each site's cameras, network, storage, and hardware.
                </p>
              </div>
            </div>
            <div className="scroll-reveal">
              <Card hover={false} padding="lg" className="bg-surface-dark border-slate-700">
                <div className="space-y-6">
                  {[
                    { icon: Cpu, stat: 'ARM64 Jetson · x86 CUDA', label: 'Supported deployment classes' },
                    { icon: Eye, stat: 'Provisioned model artifact', label: 'Explicit inference dependency' },
                    { icon: Shield, stat: 'Edge-first', label: 'Core data processing' },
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
