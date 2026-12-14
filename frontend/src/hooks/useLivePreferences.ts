import { useCallback, useEffect, useState } from 'react';
import { live, type LiveMode, type LivePreferences } from '@/lib/api';

const CACHE_KEY = 'sentinel-live-mode';

/**
 * The caller's live overlay mode. Guard is the default for every role; the
 * choice is stored per user on the server (Analyst is owner/admin only).
 */
export function useLivePreferences() {
  const [prefs, setPrefs] = useState<LivePreferences>(() => {
    const cached = localStorage.getItem(CACHE_KEY) as LiveMode | null;
    return {
      mode: cached === 'cinematic' ? 'cinematic' : 'guard',
      allowed_modes: ['guard', 'cinematic'],
      role: 'viewer',
      names_visible: false,
    };
  });

  useEffect(() => {
    let active = true;
    live
      .preferences()
      .then(({ data }) => {
        if (!active) return;
        setPrefs(data);
        localStorage.setItem(CACHE_KEY, data.mode);
      })
      .catch(() => {
        /* keep the safe default (Guard) when preferences are unavailable */
      });
    return () => {
      active = false;
    };
  }, []);

  const setMode = useCallback(
    async (mode: LiveMode) => {
      if (!prefs.allowed_modes.includes(mode)) return;
      setPrefs((current) => ({ ...current, mode }));
      localStorage.setItem(CACHE_KEY, mode);
      try {
        const { data } = await live.setMode(mode);
        setPrefs(data);
      } catch {
        /* the socket still switches; persistence retries on the next change */
      }
    },
    [prefs.allowed_modes],
  );

  return { ...prefs, setMode };
}
