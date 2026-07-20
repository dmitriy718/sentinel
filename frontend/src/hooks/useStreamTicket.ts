import { useEffect, useState } from 'react';
import { stream } from '@/lib/api';

/**
 * Hook that manages a stream ticket for camera feeds.
 * Fetches a ticket on mount and refreshes it before expiry.
 * Returns the ticket string for use in img src URLs.
 */
export function useStreamTicket(
  cameraId: number | null | undefined,
  purpose: 'stream' | 'preview' = 'stream',
) {
  const [ticket, setTicket] = useState<string | null>(null);
  const validCameraId = Boolean(
    cameraId && Number.isInteger(cameraId) && cameraId > 0,
  );

  useEffect(() => {
    let active = true;
    if (!validCameraId || !cameraId) return;
    const fetchTicket = async () => {
      try {
        const { data } = await stream.getTicket(cameraId, purpose);
        if (active) setTicket(data.ticket);
      } catch {
        if (active) setTicket(null);
      }
    };

    void fetchTicket();
    // Refresh before expiry. Each URL receives its own camera-bound ticket.
    const interval = setInterval(() => void fetchTicket(), 45_000);
    return () => {
      active = false;
      clearInterval(interval);
    };
  }, [cameraId, purpose, validCameraId]);

  return validCameraId ? ticket : null;
}

/**
 * Build a stream URL using a ticket instead of a JWT.
 */
export function getStreamUrl(cameraId: number, ticket: string | null): string {
  if (!ticket) return '';
  return `/api/stream/${cameraId}?ticket=${ticket}`;
}

/**
 * Build a preview stream URL for zone setup.
 * This captures frames directly from the camera device, bypassing the
 * inference pipeline. Use this when the pipeline is not yet running.
 */
export function getPreviewStreamUrl(cameraId: number, ticket: string | null): string {
  if (!ticket) return '';
  return `/api/stream/${cameraId}/preview/stream?ticket=${ticket}`;
}
