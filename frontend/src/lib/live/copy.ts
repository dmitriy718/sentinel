/**
 * Operator-facing copy for the AI Vision live view.
 *
 * Kept in one place so the copy-lint test can verify it: no words that
 * suggest the model has thoughts or motives, and scores are never shown as
 * percentages (see __tests__/copyLint.test.tsx).
 */
import type { FaceStatus, LiveModeName } from './protocol';

export const LIVE_COPY = {
  hudTitle: 'AI VISION',
  live: 'LIVE',
  transportWebRtc: 'WebRTC',
  transportWsFallback: 'WS Fallback',
  aiPaused: 'AI PAUSED – video only',
  connecting: 'Connecting to live view…',
  waitingVideo: 'Waiting for video…',
  reconnecting: 'Reconnecting…',
  relayDown: 'Live relay interrupted – reconnecting',
  unavailable: 'Live view unavailable – retrying',
  limit: 'Viewer limit reached for this camera – retrying shortly',
  notFound: 'Camera not found',
  forbidden: 'Live view not permitted from this page',
  videoFps: 'video',
  aiFps: 'AI',
  gpuMs: 'GPU ms',
  tracked: 'tracked',
  facesKnown: 'known today',
  facesNew: 'new today',
  heartbeat: 'AI heartbeat (blinks once per detector pass)',
  heading: 'heading',
  confidenceTooltip: 'detector score (uncalibrated)',
  predicted: 'predicted position',
  nowWatching: 'Now watching',
  nothingTracked: 'Nothing tracked right now',
  timeline: 'Last 5 minutes: people in view and events',
  alertOpen: 'Open alerts',
  reducedMotion: 'Reduced motion is on, so Guard mode is used',
  analystOnly: 'Analyst mode is available to owners and administrators',
  faceTooSmall: 'face too small / turned away',
  checkingFace: 'checking face',
  uncertainFace: 'uncertain match – not identified',
  autoEnrolled: 'auto-enrolled · unverified',
  lastSeenAs: 'last seen as',
  agree: 'agree',
  knownPerson: 'known person',
  eventScore: 'Event score (uncalibrated)',
  shadowPilot: 'Shadow pilot (no live alerts)',
  inactiveLowFps: 'Inactive (insufficient frame rate)',
  toggles: {
    boxes: 'Boxes',
    trails: 'Trails',
    faces: 'Faces',
    patterns: 'Patterns',
    zones: 'Zones',
    hud: 'HUD',
  },
} as const;

export const MODE_LABELS: Record<LiveModeName, string> = {
  guard: 'Guard',
  analyst: 'Analyst',
  cinematic: 'Cinematic',
};

export const MODE_DESCRIPTIONS: Record<LiveModeName, string> = {
  guard: 'Calm view for long shifts: boxes, zones, alerts and identity cards.',
  analyst: 'Everything the models report: trails, heading, detector scores and dwell.',
  cinematic: 'Full motion for wall displays; never shows names or counts.',
};

export const BAND_LABELS: Record<'strong' | 'possible' | 'weak', string> = {
  strong: 'strong match',
  possible: 'possible match',
  weak: 'weak match',
};

export const STAGE_LABELS = {
  detect: 'detect',
  track: 'track',
  rule: 'rule',
  face: 'face',
  alert: 'alert',
  pattern: 'pattern',
  system: 'system',
} as const;

/** Card status line for a face result; never includes a percentage. */
export function faceStatusText(status: FaceStatus): string | null {
  switch (status) {
    case 'matching':
      return LIVE_COPY.checkingFace;
    case 'lowq':
      return LIVE_COPY.faceTooSmall;
    case 'uncertain':
      return LIVE_COPY.uncertainFace;
    default:
      return null;
  }
}

export function classLabel(cls: string): string {
  return cls.replace(/_/g, ' ').toUpperCase();
}
