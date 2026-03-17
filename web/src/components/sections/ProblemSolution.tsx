import { SectionLabel } from '@/components/ui/SectionLabel';
import { AlertTriangle, Eye, Clock, DollarSign, Search, BellRing } from 'lucide-react';

const problems = [
  { icon: AlertTriangle, text: 'You only check footage after something bad already happened' },
  { icon: Clock, text: 'Scrubbing through hours of video to find a 30-second incident' },
  { icon: DollarSign, text: 'Paying $200+/month per camera for cloud processing you don\'t need' },
];

const solutions = [
  { icon: Eye, text: 'AI detects threats in real-time and alerts you before the event is over' },
  { icon: Search, text: '"Show me the person in a red jacket near the back door" — plain English search' },
  { icon: BellRing, text: 'Smart alerts that learn your patterns and stop crying wolf' },
];

export function ProblemSolution() {
  return (
    <section className="py-24 bg-surface">
      <div className="max-w-7xl mx-auto px-5">
        <div className="text-center mb-16 scroll-reveal">
          <SectionLabel center>The Problem</SectionLabel>
          <h2 className="font-display text-section text-content max-w-3xl mx-auto text-balance">
            Most security cameras are{' '}
            <span className="text-content-muted italic">expensive paperweights</span>.
            They record everything and tell you nothing.
          </h2>
        </div>

        <div className="grid md:grid-cols-2 gap-12 lg:gap-20">
          {/* Problems */}
          <div className="scroll-reveal-left">
            <h3 className="font-heading text-sm font-semibold text-red-500 tracking-wide uppercase mb-6">
              Without Sentinel
            </h3>
            <div className="space-y-5">
              {problems.map(({ icon: Icon, text }) => (
                <div key={text} className="flex items-start gap-4 p-4 rounded-xl bg-red-50 border border-red-100">
                  <div className="w-9 h-9 rounded-lg bg-red-100 flex items-center justify-center flex-shrink-0">
                    <Icon size={18} className="text-red-500" />
                  </div>
                  <p className="text-sm text-content-body leading-relaxed pt-1">{text}</p>
                </div>
              ))}
            </div>
          </div>

          {/* Solutions */}
          <div className="scroll-reveal-right">
            <h3 className="font-heading text-sm font-semibold text-accent-blue tracking-wide uppercase mb-6">
              With Sentinel
            </h3>
            <div className="space-y-5">
              {solutions.map(({ icon: Icon, text }) => (
                <div key={text} className="flex items-start gap-4 p-4 rounded-xl bg-accent-blue-pale border border-blue-100">
                  <div className="w-9 h-9 rounded-lg bg-blue-100 flex items-center justify-center flex-shrink-0">
                    <Icon size={18} className="text-accent-blue" />
                  </div>
                  <p className="text-sm text-content-body leading-relaxed pt-1">{text}</p>
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </section>
  );
}
