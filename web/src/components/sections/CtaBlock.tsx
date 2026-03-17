import { Button } from '@/components/ui/Button';
import { ArrowRight, Shield } from 'lucide-react';

interface CtaBlockProps {
  title?: string;
  subtitle?: string;
  dark?: boolean;
}

export function CtaBlock({
  title = 'Ready to see what your cameras are missing?',
  subtitle = 'Book a free on-site demo. We bring the hardware, set it up in your space, and let you see the AI in action. Not impressed? We take it back. No obligations.',
  dark = true,
}: CtaBlockProps) {
  return (
    <section className={`py-24 relative overflow-hidden ${dark ? 'bg-surface-dark grain-overlay-dark' : 'bg-surface'}`}>
      {/* Gradient orbs */}
      {dark && (
        <>
          <div className="absolute top-0 left-[20%] w-[400px] h-[300px] bg-accent-blue/[0.08] rounded-full blur-[100px] pointer-events-none" />
          <div className="absolute bottom-0 right-[20%] w-[300px] h-[250px] bg-accent-amber/[0.05] rounded-full blur-[80px] pointer-events-none" />
        </>
      )}

      <div className="relative z-10 max-w-3xl mx-auto px-5 text-center">
        <div className="scroll-reveal">
          <div className="w-14 h-14 rounded-2xl bg-accent-blue/10 flex items-center justify-center mx-auto mb-6">
            <Shield size={28} className="text-accent-blue" />
          </div>
          <h2 className={`font-display text-section mb-4 ${dark ? 'text-white' : 'text-content'}`}>
            {title}
          </h2>
          <p className={`text-base mb-8 max-w-xl mx-auto leading-relaxed ${dark ? 'text-slate-300' : 'text-content-body'}`}>
            {subtitle}
          </p>
          <div className="flex flex-wrap justify-center gap-4">
            <Button href="/demo" size="lg" glow>
              Request a Demo <ArrowRight size={18} />
            </Button>
            <Button href="/pricing" size="lg" variant={dark ? 'secondary' : 'secondary'} className={dark ? 'border-white/15 text-white hover:bg-white/5 hover:border-white/30 hover:text-white' : ''}>
              See Pricing
            </Button>
          </div>
          <p className={`text-xs mt-6 ${dark ? 'text-slate-500' : 'text-content-subtle'}`}>
            No credit card required. 7-day free trial included.
          </p>
        </div>
      </div>
    </section>
  );
}
