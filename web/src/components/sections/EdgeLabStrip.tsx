import { ArrowRight, Cpu, ExternalLink } from 'lucide-react';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { SENTINEL_GITHUB_URL } from '@/data/edgelabVariants';

export function EdgeLabStrip() {
  return (
    <section className="py-16 bg-surface-alt border-y border-border">
      <div className="max-w-7xl mx-auto px-5">
        <div className="rounded-2xl border border-border bg-surface-card p-8 md:p-10 shadow-card flex flex-col lg:flex-row items-start lg:items-center justify-between gap-8">
          <div className="max-w-2xl">
            <Badge variant="blue" dot className="mb-3">
              EdgeLab CI · Hardware Verification
            </Badge>
            <h2 className="font-display text-2xl md:text-3xl text-content mb-3 flex items-center gap-2.5">
              <Cpu size={24} className="text-accent-blue flex-shrink-0" />
              Verified on real edge silicon — not mock GPUs.
            </h2>
            <p className="text-sm text-content-body leading-relaxed">
              Sentinel 4.5 runs CUDA{' '}
              <code className="rounded bg-surface-alt border border-border px-1.5 py-0.5 text-xs font-mono text-content">
                real_model
              </code>{' '}
              gates on physical RTX hardware and is expanding onto dedicated
              Jetson Orin Nano Super and Raspberry Pi 5 + AI HAT+ 2 (Hailo-10H)
              runners. Want that exact isolated CI harness for your own Edge-AI
              team?
            </p>
          </div>
          <div className="flex flex-wrap gap-3 flex-shrink-0">
            <Button href="/sentinel/edgelab?ref=sentinel" size="md">
              Explore Hardware Lab <ArrowRight size={16} />
            </Button>
            <Button
              href={SENTINEL_GITHUB_URL}
              target="_blank"
              rel="noopener noreferrer"
              variant="secondary"
              size="md"
            >
              GitHub <ExternalLink size={14} />
            </Button>
          </div>
        </div>
      </div>
    </section>
  );
}
