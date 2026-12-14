import { createContext, useContext } from 'react';
import type { LiveModeName } from '@/lib/live/protocol';

export interface WatchedTrack {
  id: number;
  cls: string;
  dwell: number;
  zones: string[];
  identity: string | null;
  identityNote: string | null;
  predicted: boolean;
}

export interface LiveLinkValue {
  hoveredTrack: number | null;
  setHoveredTrack: (trackId: number | null) => void;
  watching: WatchedTrack[];
  setWatching: (tracks: WatchedTrack[]) => void;
  mode: LiveModeName;
  reducedMotion: boolean;
}

/** Links the AI Vision overlay with the model trace (hover, colors, "Now watching"). */
export const LiveLinkContext = createContext<LiveLinkValue | null>(null);

export function useLiveLink(): LiveLinkValue | null {
  return useContext(LiveLinkContext);
}
