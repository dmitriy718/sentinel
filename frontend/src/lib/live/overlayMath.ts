/**
 * Pure overlay math for the AI Vision live view (no DOM, fully testable).
 *
 * Time domain: every packet and frame carries `ts` = camera capture time
 * (epoch seconds). The overlay for a frame is evaluated at that frame's `ts`,
 * so boxes stay glued to the image even though inference runs slower than
 * video. Between two packets boxes are interpolated; past the newest packet
 * they are extrapolated briefly (capped, decaying) and drawn as predicted.
 */
import type { PatternSkeleton, PerceptionObject, PerceptionPacket } from './protocol';

export type Box = [number, number, number, number];

export const MIN_DROP_MS = 300;
export const MIN_STALE_MS = 1000;
export const MAX_JITTER_MS = 200;
export const DEFAULT_JITTER_MS = 100;
/** Extrapolated displacement never exceeds this fraction of the box width. */
export const MAX_EXTRAPOLATION_FRACTION = 0.5;
/** Beyond this much time past the newest packet a box counts as predicted. */
export const PREDICTED_AFTER_MS = 50;

export interface ResolvedTrack {
  id: number;
  cls: string;
  score: number;
  box: Box;
  age: number;
  v: [number, number];
  predicted: boolean;
  focus: boolean;
  zones: number[];
}

/** Box drop timeout scales with the observed packet interval. */
export function dropTimeoutMs(packetIntervalMs: number): number {
  return Math.max(MIN_DROP_MS, 2 * (Number.isFinite(packetIntervalMs) ? packetIntervalMs : 0));
}

/** AI-stale timeout scales the same way, with a 1 s floor. */
export function staleTimeoutMs(packetIntervalMs: number): number {
  return Math.max(MIN_STALE_MS, 2 * (Number.isFinite(packetIntervalMs) ? packetIntervalMs : 0));
}

export function isAiStale(nowMs: number, lastPacketArrivalMs: number | null, packetIntervalMs: number): boolean {
  if (lastPacketArrivalMs === null) return false;
  return nowMs - lastPacketArrivalMs > staleTimeoutMs(packetIntervalMs);
}

export function percentile(values: number[], p: number): number {
  if (values.length === 0) return NaN;
  const sorted = [...values].sort((a, b) => a - b);
  const index = Math.min(sorted.length - 1, Math.max(0, Math.ceil((p / 100) * sorted.length) - 1));
  return sorted[index];
}

/** Jitter buffer ≈ p95 of how much later metadata arrives than its frame (≤ 200 ms). */
export function jitterDelayMs(latencySamplesMs: number[]): number {
  const samples = latencySamplesMs.filter((v) => Number.isFinite(v) && v >= 0);
  if (samples.length < 3) return DEFAULT_JITTER_MS;
  return Math.min(MAX_JITTER_MS, Math.max(0, percentile(samples, 95)));
}

export function lerp(a: number, b: number, t: number): number {
  return a + (b - a) * t;
}

export function lerpBox(a: Box, b: Box, t: number): Box {
  return [lerp(a[0], b[0], t), lerp(a[1], b[1], t), lerp(a[2], b[2], t), lerp(a[3], b[3], t)];
}

/**
 * Displacement after `dtMs` with velocity decaying linearly to zero over
 * `decayMs`, capped at half the box width.
 */
export function extrapolationOffset(
  v: [number, number],
  dtMs: number,
  decayMs: number,
  boxWidth: number,
): [number, number] {
  if (dtMs <= 0 || decayMs <= 0) return [0, 0];
  const dt = Math.min(dtMs, decayMs) / 1000;
  const T = decayMs / 1000;
  // ∫0^dt v·(1 − s/T) ds = v·(dt − dt²/2T)
  const factor = dt - (dt * dt) / (2 * T);
  let dx = v[0] * factor;
  let dy = v[1] * factor;
  const limit = MAX_EXTRAPOLATION_FRACTION * Math.max(boxWidth, 1);
  const length = Math.hypot(dx, dy);
  if (length > limit) {
    dx = (dx * limit) / length;
    dy = (dy * limit) / length;
  }
  return [dx, dy];
}

export function extrapolateBox(box: Box, v: [number, number], dtMs: number, decayMs: number): Box {
  const [dx, dy] = extrapolationOffset(v, dtMs, decayMs, box[2] - box[0]);
  return [box[0] + dx, box[1] + dy, box[2] + dx, box[3] + dy];
}

function zonesFor(packet: PerceptionPacket, id: number): number[] {
  return packet.zones.filter((z) => z.hit.includes(id)).map((z) => z.id);
}

function toTrack(
  obj: PerceptionObject,
  packet: PerceptionPacket,
  box: Box,
  predicted: boolean,
  ageOffsetS: number,
): ResolvedTrack {
  return {
    id: obj.id,
    cls: obj.c,
    score: obj.p,
    box,
    age: obj.age + Math.max(0, ageOffsetS),
    v: obj.v,
    predicted,
    focus: packet.focus.includes(obj.id),
    zones: zonesFor(packet, obj.id),
  };
}

export interface ResolveOptions {
  /** Observed packet interval (ms) used for the drop timeout. */
  packetIntervalMs: number;
  /** When AI is stale, extrapolation stops (boxes are not moved). */
  stale?: boolean;
}

/**
 * Track positions at capture time `t` (seconds) from packets sorted by ts.
 * Interpolates when a confirming packet exists after `t`, otherwise
 * extrapolates within the drop window. Tracks that first appear after `t`
 * are not shown yet.
 */
export function resolveTracks(packets: PerceptionPacket[], t: number, options: ResolveOptions): ResolvedTrack[] {
  let before: PerceptionPacket | null = null;
  let after: PerceptionPacket | null = null;
  for (const packet of packets) {
    if (packet.ts === null) continue;
    if (packet.ts <= t) {
      if (!before || (before.ts ?? -Infinity) <= packet.ts) before = packet;
    } else if (!after || (after.ts ?? Infinity) > packet.ts) {
      after = packet;
    }
  }
  if (!before || before.ts === null) return [];
  const dropMs = dropTimeoutMs(options.packetIntervalMs);
  const dtMs = (t - before.ts) * 1000;
  const nextById = new Map<number, PerceptionObject>();
  if (after) for (const obj of after.objs) nextById.set(obj.id, obj);
  const tracks: ResolvedTrack[] = [];
  for (const obj of before.objs) {
    const next = nextById.get(obj.id);
    if (next && after && after.ts !== null && after.ts > before.ts) {
      const alpha = (t - before.ts) / (after.ts - before.ts);
      tracks.push(toTrack(obj, before, lerpBox(obj.b, next.b, alpha), false, t - before.ts));
      continue;
    }
    if (dtMs > dropMs) continue;
    if (options.stale) {
      tracks.push(toTrack(obj, before, obj.b, true, 0));
      continue;
    }
    const box = extrapolateBox(obj.b, obj.v, dtMs, dropMs);
    tracks.push(toTrack(obj, before, box, dtMs > PREDICTED_AFTER_MS, t - before.ts));
  }
  return tracks;
}

/** Median spacing between consecutive packets in capture time (ms). */
export function packetIntervalMs(packets: PerceptionPacket[]): number {
  const times = packets.map((p) => p.ts).filter((ts): ts is number => ts !== null).sort((a, b) => a - b);
  const deltas: number[] = [];
  for (let i = 1; i < times.length; i += 1) {
    const delta = (times[i] - times[i - 1]) * 1000;
    if (delta > 0 && delta < 5000) deltas.push(delta);
  }
  if (deltas.length === 0) return 100;
  return percentile(deltas, 50);
}

// ── presentation helpers ──────────────────────────────────────────────────

const PALETTE = [
  '#38bdf8', '#f472b6', '#a3e635', '#fbbf24', '#c084fc', '#34d399',
  '#fb7185', '#60a5fa', '#facc15', '#2dd4bf', '#f97316', '#818cf8',
];

/** Stable per-track color shared by the overlay and the model trace. */
export function trackColor(trackId: number): string {
  const index = Math.abs(Math.imul(trackId ^ 0x9e3779b9, 2654435761)) % PALETTE.length;
  return PALETTE[index];
}

/** Segmented confidence meter: number of lit segments out of `segments`. */
export function confidenceSegments(score: number, segments = 5): number {
  if (!Number.isFinite(score) || score <= 0) return 0;
  return Math.max(1, Math.min(segments, Math.round(score * segments)));
}

export function formatDwell(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const minutes = Math.floor(total / 60);
  const secs = total % 60;
  if (minutes >= 60) {
    const hours = Math.floor(minutes / 60);
    return `${hours}:${String(minutes % 60).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
  }
  return `${minutes}:${String(secs).padStart(2, '0')}`;
}

/** Reticle scale for the lock-on animation (1.4 → 1.0 over 220 ms). */
export function lockOnScale(msSinceFirstSeen: number, animate: boolean): number {
  if (!animate || msSinceFirstSeen >= 220) return 1;
  const p = Math.max(0, msSinceFirstSeen) / 220;
  const eased = 1 - (1 - p) * (1 - p) * (1 - p);
  return 1.4 - 0.4 * eased;
}

export interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** object-fit: contain placement of a `srcW×srcH` image in a `dstW×dstH` box. */
export function containRect(srcW: number, srcH: number, dstW: number, dstH: number): Rect {
  if (srcW <= 0 || srcH <= 0 || dstW <= 0 || dstH <= 0) return { x: 0, y: 0, w: dstW, h: dstH };
  const scale = Math.min(dstW / srcW, dstH / srcH);
  const w = srcW * scale;
  const h = srcH * scale;
  return { x: (dstW - w) / 2, y: (dstH - h) / 2, w, h };
}

/** Map a box from packet pixel space into canvas space. */
export function mapBox(box: Box, packetW: number, packetH: number, rect: Rect): Box {
  const sx = rect.w / Math.max(packetW, 1);
  const sy = rect.h / Math.max(packetH, 1);
  return [rect.x + box[0] * sx, rect.y + box[1] * sy, rect.x + box[2] * sx, rect.y + box[3] * sy];
}

export function hitTest(boxes: Array<{ id: number; box: Box }>, x: number, y: number): number | null {
  for (let i = boxes.length - 1; i >= 0; i -= 1) {
    const [x1, y1, x2, y2] = boxes[i].box;
    if (x >= x1 && x <= x2 && y >= y1 && y <= y2) return boxes[i].id;
  }
  return null;
}

/** Bounding-box IoU used to align pose skeletons purely by box geometry (zero track IDs). */
export function boxIou(a: Box, b: Box): number {
  const ix1 = Math.max(a[0], b[0]);
  const iy1 = Math.max(a[1], b[1]);
  const ix2 = Math.min(a[2], b[2]);
  const iy2 = Math.min(a[3], b[3]);
  const iw = Math.max(0, ix2 - ix1);
  const ih = Math.max(0, iy2 - iy1);
  const inter = iw * ih;
  if (inter <= 0) return 0;
  const areaA = Math.max(0, a[2] - a[0]) * Math.max(0, a[3] - a[1]);
  const areaB = Math.max(0, b[2] - b[0]) * Math.max(0, b[3] - b[1]);
  const union = areaA + areaB - inter;
  return union > 0 ? inter / union : 0;
}

/**
 * Aligns a 17-keypoint skeleton (`sk.b`, `sk.k`) to the best-overlapping
 * current person box (`IoU >= 0.3`) using box coordinates only — never track IDs.
 */
export function alignSkeletonToBoxes(
  sk: PatternSkeleton,
  personBoxes: readonly Box[],
  minConfLevel = 3,
): Array<[number, number, number]> {
  let target: Box = sk.b;
  let bestIou = 0.3;
  for (const candidate of personBoxes) {
    const iou = boxIou(sk.b, candidate);
    if (iou >= bestIou) {
      bestIou = iou;
      target = candidate;
    }
  }
  const sw = Math.max(1, sk.b[2] - sk.b[0]);
  const sh = Math.max(1, sk.b[3] - sk.b[1]);
  const tw = target[2] - target[0];
  const th = target[3] - target[1];
  return sk.k.map(([kx, ky, kc]) => {
    if (kc < minConfLevel) return [0, 0, 0];
    if (target === sk.b) return [kx, ky, kc];
    const ax = target[0] + ((kx - sk.b[0]) / sw) * tw;
    const ay = target[1] + ((ky - sk.b[1]) / sh) * th;
    return [ax, ay, kc];
  });
}

/** Bucket people counts for the 5-minute timeline ribbon. */
export interface RibbonBucket {
  start: number;
  people: number;
}

export function addRibbonSample(
  buckets: RibbonBucket[],
  ts: number,
  people: number,
  bucketSeconds = 5,
  windowSeconds = 300,
): RibbonBucket[] {
  const start = Math.floor(ts / bucketSeconds) * bucketSeconds;
  const next = buckets.filter((b) => b.start > ts - windowSeconds);
  const last = next[next.length - 1];
  if (last && last.start === start) {
    last.people = Math.max(last.people, people);
  } else if (!last || last.start < start) {
    next.push({ start, people });
  }
  return next;
}

/**
 * Match an H.264 SEI monotonic capture timestamp (ns) to the nearest perception packet
 * timestamp (epoch seconds) within `maxSkewMs` so WHEP video and WS overlays stay locked.
 */
export function resolveSeiPtsSync(
  seiPtsNs: number,
  packetTimestampsS: readonly number[],
  maxSkewMs = 150,
): { matchedTs: number | null; skewMs: number } {
  if (!Number.isFinite(seiPtsNs) || packetTimestampsS.length === 0) {
    return { matchedTs: null, skewMs: Infinity };
  }
  const seiMs = seiPtsNs / 1e6;
  let bestTs: number | null = null;
  let bestSkew = Infinity;
  for (const ts of packetTimestampsS) {
    if (!Number.isFinite(ts)) continue;
    const skew = Math.abs(ts * 1000 - seiMs);
    if (skew < bestSkew) {
      bestSkew = skew;
      bestTs = ts;
    }
  }
  return bestSkew <= maxSkewMs ? { matchedTs: bestTs, skewMs: bestSkew } : { matchedTs: null, skewMs: bestSkew };
}
