import { trackColor, formatDwell } from '@/lib/live/overlayMath';
import { classLabel, LIVE_COPY } from '@/lib/live/copy';
import type { WatchedTrack } from './liveLinkContext';
import { cn } from '@/lib/utils';

/** Text card for one tracked object (used in the "Now watching" strip). */
export default function IdentityCard({
  track,
  highlighted,
  showId,
  onHover,
}: {
  track: WatchedTrack;
  highlighted: boolean;
  showId: boolean;
  onHover: (trackId: number | null) => void;
}) {
  const color = trackColor(track.id);
  const title = showId ? `${classLabel(track.cls)} #${track.id}` : classLabel(track.cls);
  return (
    <li
      className={cn(
        'flex min-w-[7.5rem] shrink-0 flex-col gap-0.5 rounded-md border bg-slate-900/80 px-2 py-1',
        highlighted ? 'border-white/40' : 'border-slate-700/70',
      )}
      style={{ borderLeft: `3px solid ${color}` }}
      onMouseEnter={() => onHover(track.id)}
      onMouseLeave={() => onHover(null)}
      onFocus={() => onHover(track.id)}
      onBlur={() => onHover(null)}
      tabIndex={0}
      aria-label={[title, formatDwell(track.dwell), ...track.zones, track.identity, track.identityNote].filter(Boolean).join(', ')}
    >
      <span className="font-semibold text-slate-100">
        {title}
        {track.predicted && <span className="ml-1 font-normal text-slate-400">({LIVE_COPY.predicted})</span>}
      </span>
      <span className="text-slate-400">
        {formatDwell(track.dwell)}
        {track.zones.length > 0 && <> · {track.zones.join(', ')}</>}
      </span>
      {track.identity && <span className="text-fuchsia-200">{track.identity}</span>}
      {track.identityNote && <span className="text-slate-400">{track.identityNote}</span>}
    </li>
  );
}
