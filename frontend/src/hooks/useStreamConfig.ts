import { useEffect, useState } from 'react';
import { getStreamConfig, type StreamConfig } from '@/lib/api';

export const DEFAULT_STREAM_CONFIG: StreamConfig = {
  live_transport: 'websocket',
  live_path: '/ws/live/{camera_id}',
  whep_enabled: false,
  whep_path: '/whep',
  whep_ice_servers: [],
  max_viewers_per_camera: 4,
  max_sockets_per_user: 6,
  max_fps: 15,
  session_max_hours: 12,
};

let cachedConfig: StreamConfig | null = null;
let inFlightConfig: Promise<StreamConfig> | null = null;

/** Clear the module-level stream config cache (primarily for tests). */
export function resetStreamConfigCache(): void {
  cachedConfig = null;
  inFlightConfig = null;
}

function loadStreamConfig(): Promise<StreamConfig> {
  if (cachedConfig) return Promise.resolve(cachedConfig);
  if (!inFlightConfig) {
    inFlightConfig = getStreamConfig()
      .then(({ data }) => {
        const whepEnabled = Boolean(data?.whep_enabled);
        const normalized: StreamConfig = {
          ...DEFAULT_STREAM_CONFIG,
          ...data,
          whep_enabled: whepEnabled,
          whep_path: data?.whep_path ?? (whepEnabled ? '/whep/cam_{camera_id}' : '/whep'),
          whep_ice_servers: Array.isArray(data?.whep_ice_servers) ? data.whep_ice_servers : [],
        };
        cachedConfig = normalized;
        return normalized;
      })
      .catch(() => DEFAULT_STREAM_CONFIG)
      .finally(() => {
        inFlightConfig = null;
      });
  }
  return inFlightConfig;
}

/**
 * Fetch and cache GET /api/stream/config once across the dashboard and live
 * views, falling back safely to WebSocket-only defaults on network error.
 */
export function useStreamConfig(): StreamConfig {
  const [config, setConfig] = useState<StreamConfig>(() => cachedConfig ?? DEFAULT_STREAM_CONFIG);

  useEffect(() => {
    let active = true;
    void loadStreamConfig().then((next) => {
      if (active) {
        setConfig((current) => (current === next ? current : next));
      }
    });
    return () => {
      active = false;
    };
  }, []);

  return config;
}
