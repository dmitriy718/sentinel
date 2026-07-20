import { SectionLabel } from '@/components/ui/SectionLabel';
import { Check, Cpu } from 'lucide-react';

const points = [
  {
    title: 'Local response path',
    desc: 'Capture and inference do not require a video round-trip to a cloud service. Actual latency depends on the camera, model, hardware, and configuration.',
  },
  {
    title: 'Works without internet',
    desc: 'Local capture, inference, event storage, and dashboard access can continue on the LAN. Internet-based notification providers naturally require connectivity.',
  },
  {
    title: 'No mandatory video-processing cloud',
    desc: 'Core inference runs on installed hardware. Any support, notification, networking, or third-party service costs remain visible deployment choices.',
  },
  {
    title: 'Explicit data paths',
    desc: 'Local video stays local by default. Operators decide whether configured notification channels may transmit alert metadata or evidence.',
  },
];

export function EdgeAdvantage() {
  return (
    <section className="py-24 bg-surface">
      <div className="max-w-7xl mx-auto px-5">
        <div className="scroll-reveal mb-12">
          <SectionLabel>The Edge Advantage</SectionLabel>
          <h2 className="font-display text-section text-content max-w-2xl">
            Edge software that scales from a compact Jetson to a CUDA workstation.
          </h2>
        </div>

        <div className="grid lg:grid-cols-2 gap-16 items-center">
          {/* Device mockup */}
          <div className="scroll-reveal-left flex justify-center">
            <div className="relative">
              {/* Pulse ring */}
              <div className="absolute inset-[-24px] border border-border rounded-3xl animate-pulse-slow opacity-40" />
              <div className="absolute inset-[-48px] border border-border/50 rounded-[32px] animate-pulse-slow opacity-20" style={{ animationDelay: '1s' }} />

              {/* Device */}
              <div className="w-[280px] h-[180px] bg-gradient-to-br from-slate-50 to-slate-100 border-2 border-border-strong rounded-2xl flex flex-col items-center justify-center shadow-elevated relative overflow-hidden">
                {/* Top accent line */}
                <div className="absolute top-0 left-0 right-0 h-1 bg-gradient-to-r from-accent-blue via-accent-blue to-accent-amber" />

                {/* LED */}
                <div className="absolute top-3 right-3 w-2 h-2 bg-emerald-500 rounded-full shadow-[0_0_8px_rgba(16,185,129,0.6)] animate-pulse-slow" />

                <Cpu size={28} className="text-accent-blue mb-2" />
                <span className="font-heading text-[10px] tracking-[0.15em] uppercase text-content-muted font-semibold">
                  Sentinel &middot; Processing
                </span>
                <span className="font-mono text-[9px] text-content-subtle mt-1">ARM64 Jetson · x86 CUDA</span>
              </div>
            </div>
          </div>

          {/* Points */}
          <div className="scroll-reveal-right">
            <ul className="space-y-1">
              {points.map(({ title, desc }) => (
                <li key={title} className="flex items-start gap-4 py-5 border-b border-border last:border-0">
                  <div className="w-7 h-7 rounded-lg bg-accent-blue-pale border border-blue-200 flex items-center justify-center flex-shrink-0 mt-0.5">
                    <Check size={14} className="text-accent-blue" />
                  </div>
                  <div>
                    <h4 className="font-heading text-base font-semibold text-content">{title}</h4>
                    <p className="text-sm text-content-body mt-1">{desc}</p>
                  </div>
                </li>
              ))}
            </ul>
          </div>
        </div>
      </div>
    </section>
  );
}
