import { useEffect, useState } from 'react';
import { stream } from '@/lib/api';

/**
 * Hook that manages a stream ticket for camera feeds.
 * Fetches a ticket on mount and refreshes it before expiry.
 * Returns the ticket string for use in img src URLs.
 */
export function useStreamTicket() {
  const [ticket, setTicket] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const fetchTicket = async () => {
      try {
        const { data } = await stream.getTicket();
        if (active) setTicket(data.ticket);
      } catch {
        if (active) setTicket(null);
      }
    };

    void fetchTicket();
    // Refresh ticket every 50 seconds (tickets expire at 60s)
    const interval = setInterval(() => void fetchTicket(), 50_000);
    return () => {
      active = false;
      clearInterval(interval);
    };
  }, []);

  return ticket;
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
