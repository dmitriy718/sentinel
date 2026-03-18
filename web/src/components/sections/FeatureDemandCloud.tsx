import { SectionLabel } from '@/components/ui/SectionLabel';

/**
 * Phrase sizes reflect buyer research: real-time alerts, live access, privacy,
 * search, people analytics, heat maps, parking/LPR rank highest for commercial buyers.
 */
const CLOUD_ITEMS: { text: string; demand: 1 | 2 | 3 | 4 | 5 }[] = [
  { text: 'Real-Time AI Alerts', demand: 5 },
  { text: 'Live Video', demand: 5 },
  { text: '100% On-Premise', demand: 5 },
  { text: 'Smart Footage Search', demand: 5 },
  { text: 'AI Video Search', demand: 5 },
  { text: 'People Counting', demand: 5 },
  { text: 'Instant Notifications', demand: 4 },
  { text: 'Heat Maps', demand: 4 },
  { text: 'Parking Intelligence', demand: 4 },
  { text: 'License Plates (ALPR)', demand: 4 },
  { text: 'Privacy-First', demand: 4 },
  { text: 'Incident Cases', demand: 3 },
  { text: 'Daily Digest', demand: 3 },
  { text: 'Face Recognition', demand: 3 },
  { text: 'Queue & Wait Times', demand: 3 },
  { text: 'Smoke & Fire Detection', demand: 3 },
  { text: 'Foot Traffic Analytics', demand: 3 },
  { text: 'Scheduled Profiles', demand: 2 },
  { text: 'ROI Calculator', demand: 2 },
  { text: 'Keyboard Hotkeys', demand: 2 },
  { text: 'After-Hours Timelapse', demand: 2 },
  { text: 'Detection Zones', demand: 2 },
  { text: 'Telegram · Email · SMS · WhatsApp', demand: 2 },
  { text: 'System Health', demand: 2 },
  { text: 'Multi-Camera', demand: 1 },
  { text: 'Web Dashboard', demand: 1 },
];

const demandClass: Record<number, string> = {
  5: 'text-[1.35rem] sm:text-2xl md:text-3xl lg:text-4xl font-bold text-slate-900 tracking-tight',
  4: 'text-lg sm:text-xl md:text-2xl font-semibold text-slate-800',
  3: 'text-base sm:text-lg md:text-xl font-semibold text-slate-700',
  2: 'text-sm sm:text-base font-medium text-slate-600',
  1: 'text-xs sm:text-sm text-slate-500',
};

export function FeatureDemandCloud() {
  const sorted = [...CLOUD_ITEMS].sort((a, b) => b.demand - a.demand);

  return (
    <section
      className="py-20 md:py-28 bg-surface border-y border-border"
      aria-labelledby="feature-cloud-heading"
    >
      <div className="max-w-6xl mx-auto px-5">
        <div className="text-center mb-10 md:mb-14 scroll-reveal">
          <SectionLabel center>What teams ask for most</SectionLabel>
          <h2
            id="feature-cloud-heading"
            className="font-display text-section text-content mt-3 max-w-2xl mx-auto"
          >
            The bigger the phrase, the more buyers demand it — and Sentinel delivers.
          </h2>
          <p className="text-sm text-content-muted mt-4 max-w-xl mx-auto">
            Sized by how often businesses prioritize each capability in AI surveillance and
            video analytics RFPs and buying guides (alerts, live view, privacy, search, traffic
            analytics, heat maps, parking, and more).
          </p>
        </div>

        <div
          className="scroll-reveal flex flex-wrap justify-center items-baseline gap-x-3 gap-y-2 md:gap-x-5 md:gap-y-3 px-2 md:px-6 py-8 rounded-3xl bg-gradient-to-b from-slate-50 to-white border border-border shadow-sm"
          role="list"
          aria-label="Product capabilities by buyer demand"
        >
          {sorted.map(({ text, demand }) => (
            <span
              key={text}
              role="listitem"
              className={`inline-block px-1.5 py-0.5 leading-tight ${demandClass[demand]}`}
            >
              {text}
            </span>
          ))}
        </div>
      </div>
    </section>
  );
}
