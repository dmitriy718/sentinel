import type { TimelineTick } from '@/lib/live/engine';
import type { RibbonBucket } from '@/lib/live/overlayMath';
import { LIVE_COPY } from '@/lib/live/copy';

const WINDOW_S = 300;

/** Last 5 minutes of activity: people in view per 5 s plus alert/enrollment ticks. */
export default function TimelineRibbon({
  buckets,
  ticks,
  now,
  showCounts,
}: {
  buckets: RibbonBucket[];
  ticks: TimelineTick[];
  now: number;
  showCounts: boolean;
}) {
  const max = Math.max(1, ...buckets.map((b) => b.people));
  const start = now - WINDOW_S;
  const x = (ts: number) => Math.max(0, Math.min(300, ((ts - start) / WINDOW_S) * 300));
  const peak = buckets.reduce((acc, b) => Math.max(acc, b.people), 0);
  const label = showCounts
    ? `${LIVE_COPY.timeline}. Peak ${peak} ${peak === 1 ? 'person' : 'people'}; ${ticks.filter((t) => t.kind === 'alert').length} alerts; ${ticks.filter((t) => t.kind === 'enroll').length} enrollments.`
    : LIVE_COPY.timeline;
  return (
    <figure className="m-0 border-t border-white/5 bg-slate-950/80 px-2 py-1" aria-label={label}>
      <svg viewBox="0 0 300 24" preserveAspectRatio="none" className="block h-6 w-full" role="img" aria-label={label}>
        {buckets.map((bucket) => (
          <rect
            key={bucket.start}
            x={x(bucket.start)}
            y={22 - (bucket.people / max) * 20}
            width={Math.max(1, (5 / WINDOW_S) * 300 - 0.4)}
            height={(bucket.people / max) * 20}
            className="fill-sky-400/60"
          />
        ))}
        {ticks.map((tick, index) => (
          <rect
            key={`${tick.kind}-${tick.ts}-${index}`}
            x={x(tick.ts)}
            y={0}
            width={1.2}
            height={24}
            className={tick.kind === 'alert' ? 'fill-red-500' : 'fill-fuchsia-300'}
          />
        ))}
      </svg>
    </figure>
  );
}
