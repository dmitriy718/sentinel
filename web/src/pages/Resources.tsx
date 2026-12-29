import { SEO } from '@/components/SEO';
import { Badge } from '@/components/ui/Badge';
import { Card } from '@/components/ui/Card';
import { CtaBlock } from '@/components/sections/CtaBlock';
import { EdgeLabStrip } from '@/components/sections/EdgeLabStrip';
import { ArrowRight, Clock, BookOpen } from 'lucide-react';

const articles = [
  {
    slug: 'map-the-data-path',
    title: 'Map the Camera Data Path Before You Buy',
    excerpt: '“Edge” and “cloud” are not complete security answers. A useful review traces camera streams, evidence, notifications, updates, backups, and remote access separately.',
    readTime: '4 min read',
    category: 'Security',
    content: [
      'Start with a simple diagram. For every camera, identify where the stream is captured, where inference runs, where clips are written, who can retrieve them, and how long they are retained.',
      'Then document every optional outbound path. Email, messaging, remote access, DNS, software updates, and support tooling can all involve external infrastructure even when inference itself is local.',
      'Sentinel keeps core capture, inference, event storage, and LAN dashboard access on the installed device. Administrators still need to review enabled notification integrations, network-camera credentials, remote access, backups, and update procedures.',
      'Ask each provider for the same written answers. Specific, testable data paths are more useful than an absolute privacy slogan.',
    ],
  },
  {
    slug: 'size-an-edge-installation',
    title: 'How to Size an Edge Camera Installation',
    excerpt: 'Camera count alone does not determine capacity. Resolution, frame rate, model size, GPU memory, thermal mode, retention, and concurrent users all matter.',
    readTime: '5 min read',
    category: 'Operations',
    content: [
      'Begin with camera source details: protocol, codec, resolution, frame rate, network reliability, and the scenes each camera covers. A stable lower-resolution inference stream can be more valuable than an oversized source that causes thermal throttling or dropped work.',
      'Next choose the model and hardware together. A compact ARM64 Jetson suits constrained installations, while a supported x86 CUDA workstation can provide more memory and compute. Performance should be measured with the exact model artifact and intended camera mix.',
      'Storage planning must include event frequency, clip duration, thumbnails, retention, filesystem headroom, incident evidence, and backups. Sentinel bounds retention work and protects evidence linked to incidents, but the operator still provisions sufficient local media.',
      'Finally, test degraded conditions: unplug a camera, interrupt the network, fill a test volume, restart services, and raise device temperature. A proof of concept is successful when failure is visible and recovery is predictable.',
    ],
  },
  {
    slug: 'jetson-and-workstation',
    title: 'Jetson or CUDA Workstation?',
    excerpt: 'Sentinel supports an ARM64 Jetson deployment and a split x86 CUDA deployment. The right choice depends on workload, environment, power, storage, and serviceability.',
    readTime: '4 min read',
    category: 'Technology',
    content: [
      'Jetson Orin hardware combines ARM64 CPU cores and NVIDIA acceleration in a compact, power-conscious platform. It is a strong fit when camera count and model workload have been validated within its memory and thermal envelope.',
      'A supported x86 CUDA workstation is useful when the installation needs more GPU memory, storage, expansion, or concurrent camera processing. Sentinel reports the hardware it actually discovers instead of labeling every installation as a Jetson.',
      'The software separates the portable control plane from GPU inference. The Jetson image uses the NVIDIA JetPack-compatible framework stack, while the generic deployment uses an independent inference image and a smaller non-GPU API image.',
      'Do not assume equal throughput across architectures. Pin the model artifact, run the same test sources, observe latency and thermals, and select conservative operating limits for the site.',
    ],
  },
];

export function Resources() {
  return (
    <>
      <SEO
        title="Resources & Knowledge Base"
        description="Practical guidance for mapping camera data paths, sizing edge workloads, and choosing between ARM64 Jetson and x86 CUDA deployments."
        path="/resources"
      />
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl mb-16">
            <Badge variant="blue" dot className="mb-4">Resources</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              Make edge-camera decisions you can test.
            </h1>
            <p className="text-lg text-content-body">
              Short guides for understanding data paths, hardware limits, storage, failure modes, and
              the questions worth asking during a proof of concept.
            </p>
          </div>

          <div className="grid md:grid-cols-2 lg:grid-cols-3 gap-6">
            {articles.map((article) => (
              <Card key={article.slug} className="scroll-reveal flex flex-col" padding="lg">
                <div className="flex items-center gap-3 mb-4">
                  <Badge variant="outline" className="text-[10px]">{article.category}</Badge>
                  <span className="flex items-center gap-1 text-xs text-content-subtle">
                    <Clock size={12} /> {article.readTime}
                  </span>
                </div>
                <h3 className="font-heading text-base font-semibold text-content mb-3 leading-snug">{article.title}</h3>
                <p className="text-sm text-content-body leading-relaxed flex-1 mb-4">{article.excerpt}</p>
                <button
                  onClick={() => document.getElementById(`article-${article.slug}`)?.scrollIntoView({ behavior: 'smooth' })}
                  className="flex items-center gap-1 text-sm font-heading font-semibold text-accent-blue hover:text-accent-blue-light transition-colors"
                >
                  Read article <ArrowRight size={14} />
                </button>
              </Card>
            ))}
          </div>
        </div>
      </section>

      {articles.map((article) => (
        <section key={article.slug} id={`article-${article.slug}`} className="py-20 border-t border-border bg-surface">
          <div className="max-w-3xl mx-auto px-5">
            <div className="flex items-center gap-3 mb-4">
              <Badge variant="outline">{article.category}</Badge>
              <span className="flex items-center gap-1 text-xs text-content-subtle">
                <Clock size={12} /> {article.readTime}
              </span>
            </div>
            <h2 className="font-display text-3xl text-content mb-2 leading-tight">{article.title}</h2>
            <p className="text-sm text-content-muted mb-8">
              <BookOpen size={14} className="inline mr-1" /> Published by Horizon Services &middot; July 2026
            </p>
            <div className="space-y-4 text-content-body leading-relaxed">
              {article.content.map((paragraph) => <p key={paragraph}>{paragraph}</p>)}
            </div>
          </div>
        </section>
      ))}

      <EdgeLabStrip />

      <CtaBlock
        title="Validate Sentinel on your actual cameras"
        subtitle="A useful demo measures the intended sources, model, hardware, storage, and network conditions instead of relying on a generic performance claim."
      />
    </>
  );
}
