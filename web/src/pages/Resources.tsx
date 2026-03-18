import { SEO } from '@/components/SEO';
import { Badge } from '@/components/ui/Badge';
import { Card } from '@/components/ui/Card';
import { CtaBlock } from '@/components/sections/CtaBlock';
import { ArrowRight, Clock, BookOpen } from 'lucide-react';

const articles = [
  {
    slug: 'why-local-ai',
    title: 'Why Your Security Cameras Should Process AI Locally, Not in the Cloud',
    excerpt: 'Cloud-based AI surveillance sends every frame of your footage to third-party servers for processing. For businesses handling sensitive operations, customer data, or simply wanting control over their own footage, this creates unnecessary risk. Edge AI processes everything on a local device — your footage never leaves your building.',
    readTime: '5 min read',
    category: 'Privacy',
    content: [
      'The average cloud surveillance camera uploads 15-30 GB of video data per day to remote servers. For a 4-camera deployment, that\'s 60-120 GB daily — roughly 2-3 TB per month of your footage sitting on someone else\'s infrastructure.',
      'This creates three problems that most businesses don\'t consider until it\'s too late:',
      'First, data sovereignty. The moment footage leaves your premises, you\'ve lost physical control over it. Cloud providers promise encryption and access controls, but the reality is that your footage is stored alongside data from thousands of other customers. Verkada\'s 2021 breach exposed footage from over 150,000 cameras across hospitals, schools, and businesses — a stark reminder that cloud security is only as strong as the provider\'s weakest point.',
      'Second, bandwidth costs. Continuously uploading high-resolution video consumes significant bandwidth. For businesses with limited internet connections or metered plans, this translates to real dollars — often more than the camera subscription itself.',
      'Third, latency. Cloud-based detection introduces a round-trip delay: footage is uploaded, processed remotely, and alerts are sent back. This can take 5-30 seconds depending on network conditions. In a break-in scenario, 30 seconds is the difference between prevention and evidence collection.',
      'Edge AI eliminates all three problems. By running neural network inference directly on local hardware (like NVIDIA Jetson), every frame is analyzed on-site in under one second. No upload, no third-party storage, no round-trip latency. The footage never leaves the building, and the AI responds in real-time.',
      'This isn\'t a theoretical advantage. It\'s the difference between a security system that watches your business and one that watches your data.',
    ],
  },
  {
    slug: 'true-cost-cloud',
    title: 'The True Cost of Cloud Surveillance: A 5-Year Breakdown',
    excerpt: 'Cloud surveillance platforms advertise per-camera pricing that looks affordable. But when you factor in mandatory annual licenses, hardware lock-in, bandwidth costs, and 5-year total cost of ownership, the numbers tell a different story.',
    readTime: '7 min read',
    category: 'Cost Analysis',
    content: [
      'Let\'s break down the actual 5-year cost of a 4-camera deployment with three different approaches: traditional cameras, cloud-based AI (using Verkada as the benchmark), and edge AI (using Sentinel).',
      'Traditional cameras (DVR-based): Hardware costs around $1,500-$3,000 for 4 cameras and a DVR unit. Annual maintenance runs $200-$500. Five-year total: roughly $4,000-$5,500. The catch? No AI capabilities whatsoever — just recording.',
      'Cloud-based AI (Verkada Standard tier): Camera hardware: $2,000-$4,000 for 4 units. Annual software licenses: $199-$599 per camera per year, so $796-$2,396 per year for 4 cameras. Over 5 years, that\'s $3,980-$11,980 in licenses alone. Add the hardware: $5,980-$15,980 total. And if you cancel, the cameras stop working entirely because they require active licenses to function.',
      'Edge AI (Sentinel Premium): Setup: $2,499 (hardware + professional installation + 4 cameras). Monthly subscription: $499/month ($5,988/year). Five-year total: $32,439. This includes software updates, support, all AI features, and hardware that you own. Cancel the subscription and the core system continues working.',
      'The key insight isn\'t just the dollar comparison — it\'s what happens when you stop paying. With cloud providers, you lose everything. With edge AI, you keep a functioning system.',
      'There\'s also a hidden cost that rarely appears in cloud vendor pricing: bandwidth. Uploading 4K video from 4 cameras requires substantial internet bandwidth. For businesses on metered connections, this can add $50-$200/month to their ISP bill. Edge AI uses zero internet bandwidth for processing.',
      'When a cloud vendor says their camera costs "$29/month," ask what the total cost looks like in year three. The answer is usually very different from the advertising.',
    ],
  },
  {
    slug: 'edge-ai-explained',
    title: 'Edge AI Explained: How a Device the Size of a Deck of Cards Outthinks Cloud Cameras',
    excerpt: 'Edge AI means running artificial intelligence directly on a local device instead of sending data to remote servers. For surveillance, this means faster detection, complete privacy, and zero cloud dependency. Here\'s how it works in plain English.',
    readTime: '6 min read',
    category: 'Technology',
    content: [
      'When most people hear "AI security camera," they picture a camera that\'s somehow smart on its own. The reality is different. Most "AI cameras" are regular cameras connected to cloud servers where the actual intelligence runs. The camera records, the cloud thinks, and then the cloud tells you what it found.',
      'Edge AI flips this model. Instead of sending video to the cloud for processing, a small computer sitting next to your cameras runs the same neural network models locally. This computer — in Sentinel\'s case, an NVIDIA Jetson Orin Nano — is about the size of a deck of cards but contains a GPU capable of processing multiple video streams simultaneously.',
      'The technical foundation is a neural network architecture called YOLO (You Only Look Once), which can identify objects in video frames in a single pass. Sentinel uses YOLOv8, the latest version, optimized with NVIDIA\'s TensorRT framework to run at maximum speed on the Jetson\'s GPU. The result: sub-second detection of people, vehicles, and specific behaviors across all connected cameras.',
      'What makes edge AI powerful for surveillance isn\'t just speed — it\'s the privacy architecture. In a cloud model, every frame of video must travel from your camera → through your network → across the internet → to a data center → through processing → and back. At every hop, your footage exists on infrastructure you don\'t control.',
      'In the edge model, video travels from your camera → through a cable → to a device sitting in your server closet. That\'s it. The AI analyzes the frame, decides if it\'s noteworthy, and either logs it locally or sends you an alert. The footage never leaves the physical building.',
      'This isn\'t just a privacy feature — it\'s an architectural guarantee. There is no cloud server to breach, no API to exploit, no third-party employee who could access your footage. The attack surface is limited to physical access to a device inside your building.',
      'The NVIDIA Jetson Orin Nano that powers Sentinel draws about 15 watts — less than a laptop charger. It runs silently, has no moving parts, and fits anywhere you can run an Ethernet cable. Despite its size, it processes up to 4 camera feeds simultaneously with the same AI models that cloud providers run on server farms.',
      'Edge AI isn\'t the future — it\'s the present. And for businesses that value their privacy, it\'s the only approach that makes sense.',
    ],
  },
];

export function Resources() {
  return (
    <>
      <SEO title="Resources & Knowledge Base" description="Learn about edge AI surveillance, privacy-first security, and how Sentinel AI helps businesses protect what matters." path="/resources" />
      <section className="pt-32 pb-20 bg-surface">
        <div className="max-w-7xl mx-auto px-5">
          <div className="max-w-3xl mb-16">
            <Badge variant="blue" dot className="mb-4">Resources</Badge>
            <h1 className="font-display text-hero text-content mb-6">
              Learn about edge AI surveillance.
            </h1>
            <p className="text-lg text-content-body">
              Guides, analysis, and technical deep-dives to help you understand AI-powered security
              and make informed decisions for your business.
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
                <h3 className="font-heading text-base font-semibold text-content mb-3 leading-snug">
                  {article.title}
                </h3>
                <p className="text-sm text-content-body leading-relaxed flex-1 mb-4">
                  {article.excerpt}
                </p>
                <button
                  onClick={() => {
                    const el = document.getElementById(`article-${article.slug}`);
                    el?.scrollIntoView({ behavior: 'smooth' });
                  }}
                  className="flex items-center gap-1 text-sm font-heading font-semibold text-accent-blue hover:text-accent-blue-light transition-colors"
                >
                  Read article <ArrowRight size={14} />
                </button>
              </Card>
            ))}
          </div>
        </div>
      </section>

      {/* Full articles */}
      {articles.map((article) => (
        <section key={article.slug} id={`article-${article.slug}`} className="py-20 border-t border-border bg-surface">
          <div className="max-w-3xl mx-auto px-5">
            <div className="flex items-center gap-3 mb-4">
              <Badge variant="outline">{article.category}</Badge>
              <span className="flex items-center gap-1 text-xs text-content-subtle">
                <Clock size={12} /> {article.readTime}
              </span>
            </div>
            <h2 className="font-display text-3xl text-content mb-2 leading-tight">
              {article.title}
            </h2>
            <p className="text-sm text-content-muted mb-8">
              <BookOpen size={14} className="inline mr-1" /> Published by Horizon Services &middot; March 2026
            </p>
            <div className="space-y-4 text-content-body leading-relaxed">
              {article.content.map((paragraph, i) => (
                <p key={i}>{paragraph}</p>
              ))}
            </div>
          </div>
        </section>
      ))}

      <CtaBlock
        title="Ready to see edge AI in action?"
        subtitle="Reading about it is one thing. Seeing it detect threats in your actual space is another. Book a free demo and we'll show you."
      />
    </>
  );
}
