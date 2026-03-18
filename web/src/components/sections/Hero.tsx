import { useEffect, useState } from 'react';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { Shield, ArrowRight } from 'lucide-react';

const headline = 'AI that watches your business. Not your data.';

export function Hero() {
  const [mounted, setMounted] = useState(false);
  useEffect(() => { setMounted(true); }, []);

  return (
    <section className="relative min-h-[100vh] flex items-center hero-gradient grain-overlay-dark overflow-hidden">
      {/* Ambient glow orbs */}
      <div className="absolute top-[20%] left-[15%] w-[500px] h-[400px] bg-accent-blue/[0.07] rounded-full blur-[120px] pointer-events-none" />
      <div className="absolute bottom-[10%] right-[10%] w-[400px] h-[350px] bg-accent-amber/[0.05] rounded-full blur-[100px] pointer-events-none" />

      {/* Floating shield */}
      <svg
        className="absolute right-[-2%] top-1/2 -translate-y-1/2 w-[380px] h-[380px] opacity-[0.04] animate-float pointer-events-none"
        viewBox="0 0 48 48" fill="none"
      >
        <path d="M24 4L6 12v12c0 11.1 7.7 21.5 18 24 10.3-2.5 18-12.9 18-24V12L24 4z" stroke="#3B82F6" strokeWidth="0.3" />
        <ellipse cx="24" cy="20" rx="7" ry="5" stroke="#3B82F6" strokeWidth="0.3" />
        <circle cx="24" cy="20" r="2.5" fill="#3B82F6" opacity="0.3" />
      </svg>

      <div className="relative z-10 max-w-7xl mx-auto px-5 py-32 md:py-0">
        <div className="max-w-2xl">
          {/* Badge */}
          <div className={`transition-all duration-700 ${mounted ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-4'}`}>
            <Badge variant="blue" dot className="mb-6 border-blue-400/30 bg-blue-500/10 text-blue-300">
              Now accepting installations in Greenville and Spartanburg, SC
            </Badge>
          </div>

          {/* Headline with kinetic reveal */}
          <h1 className="font-display text-hero text-white mb-6">
            {headline.split(' ').map((word, i) => (
              <span
                key={i}
                className="kinetic-letter mr-[0.3em]"
                style={{ animationDelay: `${0.3 + i * 0.06}s` }}
              >
                {word}
              </span>
            ))}
          </h1>

          {/* Subheadline */}
          <p
            className={`text-lg text-slate-300 max-w-xl mb-8 leading-relaxed transition-all duration-700 delay-700 ${mounted ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-4'}`}
          >
            Sentinel AI turns your security cameras into an intelligent monitoring system that detects threats,
            counts customers, and manages parking &mdash; all on a device the size of a deck of cards.
            No cloud. No monthly data fees. No third party ever sees your footage.
          </p>

          {/* CTAs */}
          <div
            className={`flex flex-wrap gap-4 transition-all duration-700 delay-1000 ${mounted ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-4'}`}
          >
            <Button href="/demo" size="lg" glow>
              Request a Demo <ArrowRight size={18} />
            </Button>
            <Button href="/platform" variant="ghost" size="lg" className="!border !border-white/20 !text-white hover:!bg-white/10 hover:!border-white/40">
              <Shield size={18} /> See the Platform
            </Button>
          </div>

          {/* Trust micro-stats */}
          <div
            className={`flex flex-wrap gap-8 mt-12 transition-all duration-700 delay-[1200ms] ${mounted ? 'opacity-100 translate-y-0' : 'opacity-0 translate-y-4'}`}
          >
            {[
              { value: '<1s', label: 'Detection speed' },
              { value: '100%', label: 'Local processing' },
              { value: '$0', label: 'Monthly data fees' },
            ].map((stat) => (
              <div key={stat.label}>
                <div className="font-heading text-2xl font-bold text-white">{stat.value}</div>
                <div className="text-xs text-slate-400">{stat.label}</div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </section>
  );
}
