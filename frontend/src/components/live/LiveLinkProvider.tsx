import { useMemo, useState, type ReactNode } from 'react';
import type { LiveModeName } from '@/lib/live/protocol';
import { LiveLinkContext, type WatchedTrack } from './liveLinkContext';

export default function LiveLinkProvider({
  mode,
  reducedMotion,
  children,
}: {
  mode: LiveModeName;
  reducedMotion: boolean;
  children: ReactNode;
}) {
  const [hoveredTrack, setHoveredTrack] = useState<number | null>(null);
  const [watching, setWatching] = useState<WatchedTrack[]>([]);
  const value = useMemo(
    () => ({ hoveredTrack, setHoveredTrack, watching, setWatching, mode, reducedMotion }),
    [hoveredTrack, watching, mode, reducedMotion],
  );
  return <LiveLinkContext.Provider value={value}>{children}</LiveLinkContext.Provider>;
}
