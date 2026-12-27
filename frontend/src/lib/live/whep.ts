/**
 * WHEP (RFC 9725) signaling and ICE helpers for AIVisionPlayer.
 */

export type LiveTransportMode = 'ws' | 'webrtc' | 'ws_fallback';

export const DEFAULT_WHEP_TIMEOUT_MS = 6000;
export const DEFAULT_ICE_GATHER_TIMEOUT_MS = 2000;

/**
 * Normalize backend string ICE server URLs or structured RTCIceServer entries
 * into a clean RTCIceServer[] list for RTCPeerConnection.
 */
export function normalizeIceServers(
  servers?: ReadonlyArray<string | RTCIceServer> | null,
): RTCIceServer[] {
  if (!servers || servers.length === 0) return [];
  const normalized: RTCIceServer[] = [];
  for (const entry of servers) {
    if (typeof entry === 'string') {
      const trimmed = entry.trim();
      if (trimmed) normalized.push({ urls: trimmed });
    } else if (entry && entry.urls) {
      normalized.push(entry);
    }
  }
  return normalized;
}

/**
 * Build the MediaMTX WHEP offer URL for a camera and single-use `whep` ticket.
 * Supports template paths (`/whep/cam_{camera_id}`), bare prefix (`/whep`),
 * or already-suffixed paths (`/whep/cam_4/whep`).
 */
export function buildWhepUrl(
  cameraId: number,
  ticket: string,
  whepPath?: string | null,
): string {
  const raw = (whepPath ?? '').trim();
  let base: string;
  if (!raw || raw === '/whep' || raw === '/whep/') {
    base = `/whep/cam_${cameraId}/whep`;
  } else {
    const interpolated = raw
      .replace(/\{camera_id\}/g, String(cameraId))
      .replace(/\/+$/, '');
    base = interpolated.endsWith('/whep') ? interpolated : `${interpolated}/whep`;
  }
  const sep = base.includes('?') ? '&' : '?';
  return `${base}${sep}ticket=${encodeURIComponent(ticket)}`;
}

/**
 * Resolve a WHEP `Location` header (relative or absolute) for subsequent
 * RFC 9725 trickle-ICE `PATCH` and teardown `DELETE` requests.
 */
export function resolveWhepLocation(postUrl: string, locationHeader: string | null): string | null {
  if (!locationHeader) return null;
  const trimmed = locationHeader.trim();
  if (!trimmed) return null;
  const baseOrigin = typeof window !== 'undefined' ? window.location.origin : 'http://localhost';
  const expectedOrigin = /^https?:\/\//i.test(postUrl) ? new URL(postUrl).origin : baseOrigin;
  if (/^https?:\/\//i.test(trimmed) || trimmed.startsWith('//')) {
    try {
      const resolved = new URL(trimmed, expectedOrigin);
      if (resolved.origin !== expectedOrigin) return null;
      return resolved.href;
    } catch {
      return null;
    }
  }
  if (trimmed.startsWith('/')) {
    if (postUrl.startsWith('/whep/') && !trimmed.startsWith('/whep/')) {
      return `/whep${trimmed}`;
    }
    return trimmed;
  }
  const basePath = postUrl.split('?')[0].replace(/\/+$/, '');
  return `${basePath}/${trimmed.replace(/^\/+/, '')}`;
}

/**
 * Build an RFC 8840 / RFC 9725 `application/trickle-ice-sdpfrag` payload for a
 * single late ICE candidate.
 */
export function buildTrickleIceSdpFrag(
  localSdp: string,
  candidate: Pick<RTCIceCandidateInit, 'candidate' | 'sdpMid'>,
): string {
  const lines = localSdp.split(/\r?\n/);
  const ufrag = lines.find((line) => line.startsWith('a=ice-ufrag:'));
  const pwd = lines.find((line) => line.startsWith('a=ice-pwd:'));
  const mid = candidate.sdpMid ?? '0';
  const rawCandidate = (candidate.candidate ?? '').trim();
  const candLine = rawCandidate.startsWith('a=') ? rawCandidate : `a=${rawCandidate}`;

  const frag: string[] = [];
  if (ufrag) frag.push(ufrag);
  if (pwd) frag.push(pwd);
  frag.push('m=video 9 RTP/AVP 0');
  frag.push(`a=mid:${mid}`);
  frag.push(candLine);
  return `${frag.join('\r\n')}\r\n`;
}
