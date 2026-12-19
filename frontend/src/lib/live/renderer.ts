/**
 * Canvas 2D renderer for the AI Vision overlay.
 *
 * One canvas, one pass per animation frame: the jitter-buffered video frame
 * is drawn first and the overlay for that frame's capture time on top, so
 * boxes and video are always in sync. No DOM per box; budget ≤ 2 ms per frame
 * with 20 tracks.
 */
import { BAND_LABELS, LIVE_COPY, classLabel, faceStatusText } from './copy';
import type { DrawableImage, FaceInfo, RenderSnapshot } from './engine';
import {
  alignSkeletonToBoxes,
  confidenceSegments,
  containRect,
  formatDwell,
  lockOnScale,
  mapBox,
  trackColor,
  type Box,
  type Rect,
} from './overlayMath';
import type { LiveModeName } from './protocol';
import {
  COCO17_BONES,
  MIN_KEYPOINT_CONF_LEVEL,
  STAGE_PRESENTATION,
  patternDisplayLabel,
  stageForPattern,
} from '@/lib/patterns';

export interface OverlayZone {
  id: number;
  name: string;
  zone_type: string;
  polygon: [number, number][];
}

export interface OverlayToggles {
  boxes: boolean;
  trails: boolean;
  faces: boolean;
  patterns?: boolean;
  zones: boolean;
}

export interface OverlayOptions {
  mode: LiveModeName;
  reducedMotion: boolean;
  toggles: OverlayToggles;
  highlightTrack: number | null;
  zones: OverlayZone[];
  now: number;
  width: number;
  height: number;
  /** When true, skip drawing the WS JPEG base frame (used when WHEP `<video>` is active beneath). */
  skipVideoFrame?: boolean;
  /** Intrinsic video width/height when rendering transparent overlays over `<video>`. */
  videoWidth?: number;
  videoHeight?: number;
}

export interface OverlayState {
  shockwaves: Map<string, number>;
  firstSeen: (trackId: number, now: number) => number;
  trail: (trackId: number) => Array<{ x: number; y: number; ts: number }>;
  consumeShockwave: (eventId: string) => boolean;
}

export interface DrawnBox {
  id: number;
  box: Box;
}

const ZONE_COLORS: Record<string, string> = {
  restricted: '#ef4444',
  property: '#06b6d4',
  weapons_scan: '#dc2626',
  smoke_fire_zone: '#f97316',
  parking_spot: '#3b82f6',
  merchandise: '#f59e0b',
  checkout: '#8b5cf6',
  exit_zone: '#f97316',
  pattern_exclusion: '#14b8a6',
  pattern_dwell: '#a855f7',
};
const ALERT_RED = '#ef4444';
const WELFARE_TEAL = '#14b8a6';
const SHOCKWAVE_MS = 900;
const NAME_FRESH_MS = 3000;
const GENERIC_LABELS = new Set(['Known', 'New', LIVE_COPY.knownPerson]);

export function effectiveMode(mode: LiveModeName, reducedMotion: boolean): LiveModeName {
  return reducedMotion ? 'guard' : mode;
}

function withAlpha(hex: string, alpha: number): string {
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

function corners(ctx: CanvasRenderingContext2D, box: Box, scale: number, dashed: boolean) {
  const [x1, y1, x2, y2] = box;
  const cx = (x1 + x2) / 2;
  const cy = (y1 + y2) / 2;
  const hw = ((x2 - x1) / 2) * scale;
  const hh = ((y2 - y1) / 2) * scale;
  const len = Math.max(6, Math.min(hw, hh) * 0.45);
  const l = cx - hw;
  const r = cx + hw;
  const t = cy - hh;
  const b = cy + hh;
  ctx.setLineDash(dashed ? [4, 4] : []);
  ctx.beginPath();
  ctx.moveTo(l, t + len); ctx.lineTo(l, t); ctx.lineTo(l + len, t);
  ctx.moveTo(r - len, t); ctx.lineTo(r, t); ctx.lineTo(r, t + len);
  ctx.moveTo(r, b - len); ctx.lineTo(r, b); ctx.lineTo(r - len, b);
  ctx.moveTo(l + len, b); ctx.lineTo(l, b); ctx.lineTo(l, b - len);
  ctx.stroke();
  ctx.setLineDash([]);
}

function chip(ctx: CanvasRenderingContext2D, x: number, y: number, text: string, color: string, extraWidth = 0) {
  ctx.font = '600 11px ui-monospace, SFMono-Regular, Menlo, monospace';
  const width = ctx.measureText(text).width + 10 + extraWidth;
  ctx.fillStyle = 'rgba(2,6,23,0.78)';
  ctx.fillRect(x, y - 16, width, 16);
  ctx.fillStyle = color;
  ctx.fillRect(x, y - 16, 2, 16);
  ctx.fillStyle = '#e2e8f0';
  ctx.fillText(text, x + 6, y - 4);
  return width;
}

function meter(ctx: CanvasRenderingContext2D, x: number, y: number, score: number, color: string) {
  const lit = confidenceSegments(score);
  for (let i = 0; i < 5; i += 1) {
    ctx.fillStyle = i < lit ? color : 'rgba(148,163,184,0.35)';
    ctx.fillRect(x + i * 5, y - 11, 4, 6);
  }
}

function zonePath(ctx: CanvasRenderingContext2D, zone: OverlayZone, rect: Rect) {
  ctx.beginPath();
  zone.polygon.forEach(([px, py], index) => {
    const x = rect.x + px * rect.w;
    const y = rect.y + py * rect.h;
    if (index === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.closePath();
}

function zoneCentroid(zone: OverlayZone, rect: Rect): [number, number] {
  const n = Math.max(zone.polygon.length, 1);
  const sx = zone.polygon.reduce((acc, p) => acc + p[0], 0) / n;
  const sy = zone.polygon.reduce((acc, p) => acc + p[1], 0) / n;
  return [rect.x + sx * rect.w, rect.y + sy * rect.h];
}

function faceLines(face: FaceInfo, mode: LiveModeName, now: number): { primary: string | null; secondary: string[]; dim: boolean } {
  const secondary: string[] = [];
  let primary: string | null = null;
  let dim = false;
  const status = faceStatusText(face.status);
  if (status) {
    primary = status;
  } else if (face.status === 'known' || face.status === 'new' || face.status === 'enrolled') {
    let label = face.label;
    if (mode === 'cinematic' || !label) {
      label = face.status === 'known' ? LIVE_COPY.knownPerson : 'New';
    }
    if (!GENERIC_LABELS.has(label) && now - face.receivedAt > NAME_FRESH_MS) {
      primary = `${LIVE_COPY.lastSeenAs} ${label}`;
      dim = true;
    } else {
      primary = label;
    }
  }
  if (face.band && face.status === 'known') secondary.push(BAND_LABELS[face.band]);
  if (face.samples) secondary.push(`${face.samples} ${LIVE_COPY.agree}`);
  if (face.provisional) secondary.push(LIVE_COPY.autoEnrolled);
  return { primary, secondary, dim };
}

/** Draw one video frame plus its overlay. Returns the drawn boxes for hit-testing. */
export function renderOverlay<I extends DrawableImage>(
  ctx: CanvasRenderingContext2D,
  snapshot: RenderSnapshot<I>,
  options: OverlayOptions,
  state: OverlayState,
): DrawnBox[] {
  const { width, height, now } = options;
  const mode = effectiveMode(options.mode, options.reducedMotion);
  const animate = !options.reducedMotion && mode !== 'guard';
  ctx.clearRect(0, 0, width, height);
  const frame = snapshot.frame;
  const srcW = (options.skipVideoFrame ? options.videoWidth : undefined) || frame?.width || snapshot.packetW;
  const srcH = (options.skipVideoFrame ? options.videoHeight : undefined) || frame?.height || snapshot.packetH;
  const rect = containRect(srcW, srcH, width, height);
  if (frame && !options.skipVideoFrame) {
    ctx.drawImage(frame.image as unknown as CanvasImageSource, rect.x, rect.y, rect.w, rect.h);
  }

  if (mode === 'cinematic') {
    const gradient = ctx.createRadialGradient(width / 2, height / 2, Math.min(width, height) * 0.35, width / 2, height / 2, Math.max(width, height) * 0.75);
    gradient.addColorStop(0, 'rgba(0,0,0,0)');
    gradient.addColorStop(1, 'rgba(0,0,0,0.55)');
    ctx.fillStyle = gradient;
    ctx.fillRect(0, 0, width, height);
  }

  const pulse = animate ? 0.5 + 0.5 * Math.sin(now / 420) : 0.6;
  const mapped = new Map<number, Box>();
  for (const track of snapshot.tracks) {
    mapped.set(track.id, mapBox(track.box, snapshot.packetW, snapshot.packetH, rect));
  }

  // Zones: soft fill; occupied zones glow (and pulse outside Guard).
  if (options.toggles.zones) {
    for (const zone of options.zones) {
      if (zone.polygon.length < 3 || zone.zone_type === 'entry_line') continue;
      const color = ZONE_COLORS[zone.zone_type] ?? '#94a3b8';
      const occupied = snapshot.occupiedZones.has(zone.id);
      zonePath(ctx, zone, rect);
      ctx.fillStyle = withAlpha(color, occupied ? 0.16 + 0.12 * pulse : 0.1);
      ctx.fill();
      ctx.lineWidth = occupied ? 2 : 1;
      ctx.strokeStyle = withAlpha(color, occupied ? 0.9 : 0.55);
      ctx.stroke();
      const [zx, zy] = zoneCentroid(zone, rect);
      ctx.font = '600 11px ui-sans-serif, system-ui, sans-serif';
      ctx.fillStyle = withAlpha(color, 0.95);
      ctx.fillText(zone.name, zx - ctx.measureText(zone.name).width / 2, zy);
      if (occupied && mode !== 'guard') {
        for (const track of snapshot.tracks) {
          if (!track.zones.includes(zone.id)) continue;
          const box = mapped.get(track.id);
          if (!box) continue;
          ctx.setLineDash([2, 4]);
          ctx.strokeStyle = withAlpha(color, 0.6);
          ctx.lineWidth = 1;
          ctx.beginPath();
          ctx.moveTo((box[0] + box[2]) / 2, (box[1] + box[3]) / 2);
          ctx.lineTo(zx, zy - 4);
          ctx.stroke();
          ctx.setLineDash([]);
        }
      }
    }
  }

  // Trails (not in Guard).
  if (options.toggles.trails && mode !== 'guard') {
    for (const track of snapshot.tracks) {
      const points = state.trail(track.id);
      if (points.length < 2) continue;
      const color = trackColor(track.id);
      const newest = points[points.length - 1].ts;
      for (let i = 1; i < points.length; i += 1) {
        const age = newest - points[i].ts;
        const a = mapBox([points[i - 1].x, points[i - 1].y, points[i - 1].x, points[i - 1].y], snapshot.packetW, snapshot.packetH, rect);
        const b = mapBox([points[i].x, points[i].y, points[i].x, points[i].y], snapshot.packetW, snapshot.packetH, rect);
        ctx.strokeStyle = withAlpha(color, Math.max(0.05, 0.7 * (1 - age / 3)));
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(a[0], a[1]);
        ctx.lineTo(b[0], b[1]);
        ctx.stroke();
      }
    }
  }

  const drawn: DrawnBox[] = [];
  if (options.toggles.boxes) {
    for (const track of snapshot.tracks) {
      const box = mapped.get(track.id);
      if (!box) continue;
      drawn.push({ id: track.id, box });
      const color = snapshot.stale ? '#94a3b8' : trackColor(track.id);
      const highlighted = options.highlightTrack === track.id;
      const scale = lockOnScale(now - state.firstSeen(track.id, now), animate);
      ctx.strokeStyle = color;
      ctx.lineWidth = highlighted ? 3 : 2;
      if (scale > 1 && animate) {
        ctx.shadowColor = color;
        ctx.shadowBlur = 12;
      }
      corners(ctx, box, scale, track.predicted);
      ctx.shadowBlur = 0;
      if (track.focus) {
        ctx.strokeStyle = withAlpha(color, animate ? 0.25 + 0.35 * pulse : 0.5);
        ctx.lineWidth = 1;
        ctx.strokeRect(box[0] - 4, box[1] - 4, box[2] - box[0] + 8, box[3] - box[1] + 8);
      }
      if (highlighted) {
        ctx.fillStyle = withAlpha(color, 0.12);
        ctx.fillRect(box[0], box[1], box[2] - box[0], box[3] - box[1]);
      }
      const label = mode === 'cinematic' ? classLabel(track.cls) : `${classLabel(track.cls)} #${track.id}`;
      const chipWidth = chip(ctx, box[0], box[1] - 2, mode === 'analyst' ? `${label}  ${formatDwell(track.age)}` : label, color, mode === 'analyst' ? 30 : 0);
      if (mode === 'analyst') meter(ctx, box[0] + chipWidth - 28, box[1] - 2, track.score, color);

      // Heading chevron (never in Guard): direction of the velocity estimate.
      const speed = Math.hypot(track.v[0], track.v[1]);
      const boxW = track.box[2] - track.box[0];
      if (mode !== 'guard' && !snapshot.stale && speed > Math.max(8, boxW * 0.15)) {
        const ux = track.v[0] / speed;
        const uy = track.v[1] / speed;
        const cx = (box[0] + box[2]) / 2;
        const cy = (box[1] + box[3]) / 2;
        const reach = Math.min(box[2] - box[0], box[3] - box[1]) * 0.45;
        const tipX = cx + ux * reach;
        const tipY = cy + uy * reach;
        const px = -uy * 6;
        const py = ux * 6;
        ctx.strokeStyle = withAlpha(color, 0.7);
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(tipX - ux * 8 + px, tipY - uy * 8 + py);
        ctx.lineTo(tipX, tipY);
        ctx.lineTo(tipX - ux * 8 - px, tipY - uy * 8 - py);
        ctx.stroke();
        if (mode === 'analyst') {
          ctx.font = '10px ui-sans-serif, system-ui, sans-serif';
          ctx.fillStyle = withAlpha(color, 0.8);
          ctx.fillText(LIVE_COPY.heading, tipX + 4, tipY - 4);
        }
      }
    }
  }

  // Face lock ring and identity card.
  if (options.toggles.faces) {
    for (const track of snapshot.tracks) {
      const face = snapshot.faces.get(track.id);
      const box = mapped.get(track.id);
      if (!face || !box || face.status === 'none') continue;
      const color = trackColor(track.id);
      const bw = box[2] - box[0];
      const bh = box[3] - box[1];
      const fb = face.faceBox ?? [0.3, 0.02, 0.4, 0.25];
      const fx = box[0] + (fb[0] + fb[2] / 2) * bw;
      const fy = box[1] + (fb[1] + fb[3] / 2) * bh;
      const radius = Math.max(8, (Math.max(fb[2] * bw, fb[3] * bh) / 2) * 1.15);
      ctx.strokeStyle = withAlpha(color, face.status === 'lowq' ? 0.35 : 0.85);
      ctx.lineWidth = 1.5;
      if (face.status === 'matching' && animate) {
        const start = (now / 600) % (Math.PI * 2);
        ctx.beginPath();
        ctx.arc(fx, fy, radius, start, start + Math.PI * 1.3);
        ctx.stroke();
      } else {
        ctx.setLineDash(face.status === 'matching' ? [3, 3] : []);
        ctx.beginPath();
        ctx.arc(fx, fy, radius, 0, Math.PI * 2);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      if (face.status === 'matching' && face.samples) {
        ctx.font = '10px ui-monospace, monospace';
        ctx.fillStyle = '#e2e8f0';
        ctx.fillText(face.samples, fx + radius + 3, fy - radius);
      }
      const { primary, secondary, dim } = faceLines(face, mode, now);
      if (!primary) continue;
      const lines = [primary, ...secondary];
      ctx.font = '11px ui-sans-serif, system-ui, sans-serif';
      const widest = Math.max(...lines.map((line) => ctx.measureText(line).width));
      const cardX = Math.min(box[2] + 6, width - widest - 14);
      const cardY = box[1];
      ctx.fillStyle = 'rgba(2,6,23,0.8)';
      ctx.fillRect(cardX, cardY, widest + 12, lines.length * 14 + 6);
      ctx.fillStyle = color;
      ctx.fillRect(cardX, cardY, 2, lines.length * 14 + 6);
      lines.forEach((line, index) => {
        ctx.fillStyle = index === 0 ? (dim ? 'rgba(226,232,240,0.55)' : '#f8fafc') : 'rgba(203,213,225,0.85)';
        ctx.fillText(line, cardX + 7, cardY + 14 + index * 14);
      });
    }
  }

  // Early Warning pattern layer: group halos and COCO-17 skeleton glyphs.
  // Strict privacy: aligned purely by box coordinates; zero track IDs, zero face identities.
  if ((options.toggles.patterns ?? true) && snapshot.pattern && !snapshot.stale) {
    const sx = rect.w / Math.max(snapshot.packetW, 1);
    const sy = rect.h / Math.max(snapshot.packetH, 1);
    const personBoxes: Box[] = [];
    for (const track of snapshot.tracks) {
      if (track.cls === 'person') personBoxes.push(track.box);
    }

    for (const grp of snapshot.pattern.groups ?? []) {
      const gbox = mapBox(grp.b, snapshot.packetW, snapshot.packetH, rect);
      const grpStage = stageForPattern(grp.pattern, snapshot.pattern.stage);
      const pres = STAGE_PRESENTATION[grpStage];
      const pad = 6;
      const hx = gbox[0] - pad;
      const hy = gbox[1] - pad;
      const hw = gbox[2] - gbox[0] + pad * 2;
      const hh = gbox[3] - gbox[1] + pad * 2;
      ctx.fillStyle = withAlpha(pres.canvasHex, grp.level === 'high' ? 0.11 : 0.06);
      ctx.fillRect(hx, hy, hw, hh);
      ctx.setLineDash(pres.canvasDash);
      ctx.strokeStyle = withAlpha(
        pres.canvasHex,
        grp.level === 'high' ? 0.95 : grp.level === 'medium' ? 0.8 : 0.65,
      );
      ctx.lineWidth = grp.level === 'high' ? 2.5 : 1.75;
      ctx.strokeRect(hx, hy, hw, hh);
      ctx.setLineDash([]);
      const haloLabel = `${pres.canvasPrefix} ${pres.label} · ${patternDisplayLabel(grp.pattern)} · ${grp.level.toUpperCase()}`;
      chip(ctx, hx, Math.max(18, hy - 2), haloLabel, pres.canvasHex);
    }

    for (const sk of snapshot.pattern.sk) {
      if (!Array.isArray(sk.k) || sk.k.length !== 17) continue;
      const aligned = alignSkeletonToBoxes(sk, personBoxes, MIN_KEYPOINT_CONF_LEVEL);
      const pts = aligned.map(([kx, ky, kc]) => [rect.x + kx * sx, rect.y + ky * sy, kc] as const);

      ctx.lineWidth = 1.8;
      for (const [a, b] of COCO17_BONES) {
        const pa = pts[a];
        const pb = pts[b];
        if (!pa || !pb || pa[2] < MIN_KEYPOINT_CONF_LEVEL || pb[2] < MIN_KEYPOINT_CONF_LEVEL) continue;
        const alpha = 0.35 + 0.55 * (Math.min(pa[2], pb[2]) / 9);
        ctx.strokeStyle = withAlpha('#38bdf8', alpha);
        ctx.beginPath();
        ctx.moveTo(pa[0], pa[1]);
        ctx.lineTo(pb[0], pb[1]);
        ctx.stroke();
      }

      for (const [px, py, pc] of pts) {
        if (pc < MIN_KEYPOINT_CONF_LEVEL) continue;
        ctx.fillStyle = withAlpha('#e2e8f0', 0.45 + 0.5 * (pc / 9));
        ctx.beginPath();
        ctx.arc(px, py, 2.2, 0, Math.PI * 2);
        ctx.fill();
      }
    }
  }

  // Alerts: critical, non-flood alerts get one shockwave + vignette outside
  // Guard; Guard and reduced motion get a static red outline instead.
  for (const alert of snapshot.alerts) {
    const isWelfare = alert.type === 'pattern:person_down';
    const box = alert.trackId !== null ? mapped.get(alert.trackId) : undefined;
    const dramatic = alert.severity === 'critical' && !alert.flood && animate;
    if (dramatic && !state.shockwaves.has(alert.event) && state.consumeShockwave(alert.event)) {
      state.shockwaves.set(alert.event, now);
    }
    const started = state.shockwaves.get(alert.event);
    if (dramatic && started !== undefined && now - started <= SHOCKWAVE_MS) {
      const progress = (now - started) / SHOCKWAVE_MS;
      const cx = box ? (box[0] + box[2]) / 2 : width / 2;
      const cy = box ? (box[1] + box[3]) / 2 : height / 2;
      ctx.strokeStyle = withAlpha(isWelfare ? WELFARE_TEAL : ALERT_RED, 0.8 * (1 - progress));
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(cx, cy, 20 + progress * Math.max(width, height) * 0.35, 0, Math.PI * 2);
      ctx.stroke();
      const vignette = Math.abs(Math.sin(progress * Math.PI * 2)) * 0.35;  // two pulses
      const edge = ctx.createRadialGradient(width / 2, height / 2, Math.min(width, height) * 0.4, width / 2, height / 2, Math.max(width, height) * 0.7);
      edge.addColorStop(0, isWelfare ? 'rgba(20,184,166,0)' : 'rgba(239,68,68,0)');
      edge.addColorStop(1, isWelfare ? `rgba(20,184,166,${vignette})` : `rgba(239,68,68,${vignette})`);
      ctx.fillStyle = edge;
      ctx.fillRect(0, 0, width, height);
    } else if (box) {
      ctx.strokeStyle = isWelfare ? WELFARE_TEAL : ALERT_RED;
      ctx.lineWidth = 2;
      ctx.strokeRect(box[0] - 6, box[1] - 6, box[2] - box[0] + 12, box[3] - box[1] + 12);
    }
  }

  if (snapshot.stale) {
    ctx.fillStyle = 'rgba(15,23,42,0.45)';
    ctx.fillRect(rect.x, rect.y, rect.w, rect.h);
  }
  return drawn;
}
