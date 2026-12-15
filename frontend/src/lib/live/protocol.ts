/**
 * AI Vision live protocol (`/ws/live/{camera}`).
 *
 * Binary messages are video frames: a 16-byte little-endian header
 * (`seq` u64, `capture_ts` f64 epoch seconds) followed by a JPEG.
 * Text messages are JSON packets discriminated by `t`.
 */

export const FRAME_HEADER_BYTES = 16;

export interface FrameHeader {
  seq: number;
  ts: number;
}

export function parseFrameHeader(buffer: ArrayBuffer): FrameHeader | null {
  if (buffer.byteLength <= FRAME_HEADER_BYTES) return null;
  const view = new DataView(buffer, 0, FRAME_HEADER_BYTES);
  const seq = Number(view.getBigUint64(0, true));
  const ts = view.getFloat64(8, true);
  if (!Number.isFinite(ts)) return null;
  return { seq, ts };
}

export function frameJpeg(buffer: ArrayBuffer): Blob {
  return new Blob([buffer.slice(FRAME_HEADER_BYTES)], { type: 'image/jpeg' });
}

export interface PerceptionObject {
  id: number;
  c: string;
  p: number;
  b: [number, number, number, number];
  age: number;
  v: [number, number];
}

export type PatternStage = 'early_warning' | 'alert' | 'critical' | 'welfare' | 'info';
export type PatternLevel = 'low' | 'medium' | 'high';

export interface PatternSkeleton {
  b: [number, number, number, number];
  /** 17 COCO keypoints `[x, y, c]` in frame pixel space; `c` quantized `0..9` (`>= 3` valid). */
  k: Array<[number, number, number]>;
}

export interface PatternGroup {
  b: [number, number, number, number];
  pattern: string;
  level: PatternLevel;
}

export interface PatternRiskTelemetry {
  /** E-process log-wealth ratio `l_t / log(1 / alpha_t)` clamped to `[0, 1]`. */
  er: number;
  /** Adaptive conformal p-value `p_conf` in `[0, 1]`. */
  cp: number;
  /** Laplace epistemic standard deviation `sigma_epi` (`>= 0`). */
  es: number;
}

export interface PatternLayer {
  sk: PatternSkeleton[];
  inactive: string[];
  risk?: number;
  stage?: PatternStage;
  groups?: PatternGroup[];
  sh?: boolean;
  rk?: PatternRiskTelemetry;
}

export interface PerceptionPacket {
  t: 'p';
  seq: number | null;
  ts: number | null;
  w: number | null;
  h: number | null;
  ms: number | null;
  fps: number | null;
  objs: PerceptionObject[];
  zones: Array<{ id: number; hit: number[] }>;
  focus: number[];
  pt?: PatternLayer;
}

export type FaceStatus = 'matching' | 'known' | 'new' | 'enrolled' | 'uncertain' | 'lowq' | 'none';

export interface FacePacket {
  t: 'f';
  seq: number | null;
  ts: number | null;
  id: number | null;
  st: FaceStatus;
  band: 'strong' | 'possible' | 'weak' | null;
  fb: [number, number, number, number] | null;
  q: number | null;
  n: string | null;
  provisional: boolean;
  label: string | null;
  identity_id?: number;
  /** Owner sessions only: logged sightings today (10-minute de-duplicated). */
  seen_today?: number;
}

export interface AlertEventPacket {
  t: 'e';
  kind: 'alert';
  seq: number | null;
  ts: number | null;
  id: number | null;
  sev: 'critical' | 'high' | 'medium' | 'low' | 'info';
  type: string;
  text: string;
  event: string;
  flood: boolean;
}

export interface EnrollEventPacket {
  t: 'e';
  kind: 'enroll';
  seq: number | null;
  ts: number | null;
  id: number | null;
  text: string;
  identity_id?: number;
}

export interface StatusPacket {
  t: 's';
  relay?: 'up' | 'down';
  detector?: 'ok' | 'stale';
  faces?: 'ok' | 'stale';
  faces_known?: number;
  faces_new?: number;
  expires_in?: number;
}

export interface HelloPacket {
  t: 'hello';
  cam: number;
  role: string;
  mode: LiveModeName;
  modes: LiveModeName[];
  names: boolean;
  expires_in: number;
  max_fps: number;
}

export type LiveModeName = 'guard' | 'analyst' | 'cinematic';

export type LivePacket =
  | PerceptionPacket
  | FacePacket
  | AlertEventPacket
  | EnrollEventPacket
  | StatusPacket
  | HelloPacket
  | { t: 'mode'; mode: LiveModeName; names: boolean }
  | { t: 'q'; level: number; fps: number }
  | { t: 'hb'; ts: number };

export function parsePacket(text: string): LivePacket | null {
  try {
    const value = JSON.parse(text) as { t?: unknown };
    if (!value || typeof value !== 'object' || typeof value.t !== 'string') return null;
    return value as LivePacket;
  } catch {
    return null;
  }
}

/** Close codes sent by the relay. */
export const CLOSE = {
  SESSION_ENDED: 4000,
  UNAUTHORIZED: 4401,
  FORBIDDEN: 4403,
  NOT_FOUND: 4404,
  SEND_TIMEOUT: 4408,
  LIMIT: 4429,
  UNAVAILABLE: 4503,
} as const;
