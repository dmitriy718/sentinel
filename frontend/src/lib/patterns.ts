/**
 * Frontend Early Warning catalog, display labels, stage presentation,
 * COCO-17 skeleton topology, and formatting helpers.
 *
 * Mirrors `sentinel/patterns/catalog.py`. Every pattern describes an observable
 * physical event; scores are uncalibrated decimals (never percentages) unless
 * a current site calibration is active, and nothing here joins to face identity.
 */

export type PatternKey =
  | 'rapid_approach'
  | 'contact_impulse'
  | 'multi_person_rapid_movement'
  | 'person_down'
  | 'weapon_near_hand'
  | 'crowd_convergence'
  | 'extended_dwell';

export type PatternStageName =
  | 'early_warning'
  | 'alert'
  | 'critical'
  | 'welfare'
  | 'info';

export type PatternSensitivity = 'low' | 'standard' | 'high';
export type PatternSignalLevel = 'low' | 'medium' | 'high';

export type PatternFeedbackLabel =
  | 'true_escalated'
  | 'true_resolved'
  | 'false_benign'
  | 'unsure';

export type WelfareReasonCode =
  | 'person_ok'
  | 'assistance_given'
  | 'exclusion_zone_missed';

export type GeneralReasonCode =
  | 'play'
  | 'hug'
  | 'sport'
  | 'staff'
  | 'dance'
  | 'other';

export type PatternReasonCode = WelfareReasonCode | GeneralReasonCode;

export type WeaponClassKey = 'knife' | 'scissors' | 'baseball_bat';

export interface PatternCatalogEntry {
  key: PatternKey;
  label: string;
  stage: PatternStageName;
  minFps: number;
  confrontation: boolean;
  optIn: boolean;
  notifies: boolean;
}

export const PATTERN_KEYS: readonly PatternKey[] = [
  'rapid_approach',
  'contact_impulse',
  'multi_person_rapid_movement',
  'person_down',
  'weapon_near_hand',
  'crowd_convergence',
  'extended_dwell',
] as const;

export const PATTERN_STAGES: readonly PatternStageName[] = [
  'early_warning',
  'alert',
  'critical',
  'welfare',
  'info',
] as const;

export const PATTERN_CATALOG: Record<PatternKey, PatternCatalogEntry> = {
  rapid_approach: {
    key: 'rapid_approach',
    label: 'Close-proximity rapid approach',
    stage: 'early_warning',
    minFps: 8,
    confrontation: true,
    optIn: false,
    notifies: true,
  },
  contact_impulse: {
    key: 'contact_impulse',
    label: 'Contact impulse (push or strike)',
    stage: 'alert',
    minFps: 12,
    confrontation: true,
    optIn: false,
    notifies: true,
  },
  multi_person_rapid_movement: {
    key: 'multi_person_rapid_movement',
    label: 'Multi-person rapid movement',
    stage: 'critical',
    minFps: 12,
    confrontation: true,
    optIn: false,
    notifies: true,
  },
  person_down: {
    key: 'person_down',
    label: 'Person down — welfare check',
    stage: 'welfare',
    minFps: 6,
    confrontation: false,
    optIn: false,
    notifies: true,
  },
  weapon_near_hand: {
    key: 'weapon_near_hand',
    label: 'Knife-like object near hand',
    stage: 'alert',
    minFps: 6,
    confrontation: false,
    optIn: false,
    notifies: true,
  },
  crowd_convergence: {
    key: 'crowd_convergence',
    label: 'Convergence/dispersal (tracked people)',
    stage: 'alert',
    minFps: 4,
    confrontation: false,
    optIn: true,
    notifies: true,
  },
  extended_dwell: {
    key: 'extended_dwell',
    label: 'Extended dwell (owner zones)',
    stage: 'info',
    minFps: 1,
    confrontation: false,
    optIn: true,
    notifies: false,
  },
};

export interface StagePresentation {
  label: string;
  /** Non-color prefix glyph used on canvas halos so stage is never conveyed by color alone. */
  canvasPrefix: string;
  /** Hex stroke/fill base for 2D canvas overlays. Welfare is strictly non-red teal. */
  canvasHex: string;
  /** Dashed stroke pattern on canvas (`[]` for solid). */
  canvasDash: number[];
  /** Tailwind classes for accessible DOM badges. */
  badgeClass: string;
}

export const STAGE_PRESENTATION: Record<PatternStageName, StagePresentation> = {
  early_warning: {
    label: 'Early warning',
    canvasPrefix: '◉',
    canvasHex: '#f59e0b',
    canvasDash: [6, 4],
    badgeClass: 'border-amber-400/35 bg-amber-500/15 text-amber-200',
  },
  alert: {
    label: 'Alert',
    canvasPrefix: '▲',
    canvasHex: '#f97316',
    canvasDash: [],
    badgeClass: 'border-orange-400/35 bg-orange-500/15 text-orange-200',
  },
  critical: {
    label: 'Critical',
    canvasPrefix: '◆',
    canvasHex: '#ef4444',
    canvasDash: [],
    badgeClass: 'border-red-400/40 bg-red-500/15 text-red-200',
  },
  welfare: {
    label: 'Welfare check',
    canvasPrefix: '✚',
    canvasHex: '#14b8a6',
    canvasDash: [10, 3],
    badgeClass: 'border-teal-400/45 bg-teal-500/15 text-teal-200',
  },
  info: {
    label: 'Info',
    canvasPrefix: '●',
    canvasHex: '#38bdf8',
    canvasDash: [3, 3],
    badgeClass: 'border-sky-400/30 bg-sky-500/10 text-sky-200',
  },
};

export const SIGNAL_LABELS: Record<string, string> = {
  approach_speed: 'Fast approach',
  min_distance: 'Very close distance',
  wrist_peak_speed: 'Fast arm movement',
  wrist_peak_accel: 'Sudden arm movement',
  limb_energy_asymmetry: 'One-sided movement',
  reaction_impulse: 'Other person displaced',
  alternation_count: 'Repeated back-and-forth movement',
  overlap_low_velocity_s: 'Slow sustained contact',
  hip_descent_speed: 'Fast drop to the ground',
  post_fall_stillness_s: 'Not moving after the drop',
  aspect_change: 'Body went horizontal',
  raised_arm: 'Arm raised',
  object_wrist_distance: 'Object close to a hand',
  group_size: 'Number of people involved',
  track_divergence: 'People converging or dispersing',
  dwell_s: 'Time in zone',
  motion_zscore: 'Unusual motion for this hour',
  facing_valid: 'Facing direction usable',
};

export const SOP_FOOTER = 'No action is taken against an individual on this alert alone.';
export const SOP_MAX_BYTES = 2048;

export const DEFAULT_SOPS: Record<PatternStageName, string> = {
  early_warning: 'Watch the camera live for 30–60 seconds.',
  alert: 'On-site staff observe the area and de-escalate if needed.',
  critical: 'After confirming on the live view, follow the site emergency procedure.',
  welfare: 'Check on the person. Call for medical help if they need it.',
  info: 'Review when convenient. No action is required.',
};

export const FEEDBACK_LABEL_OPTIONS: ReadonlyArray<{ value: PatternFeedbackLabel; label: string; description: string }> = [
  { value: 'true_escalated', label: 'Confirmed — escalated', description: 'Observable event required response' },
  { value: 'true_resolved', label: 'Confirmed — resolved', description: 'Observable event resolved on site' },
  { value: 'false_benign', label: 'Benign activity', description: 'Everyday movement; counts as negative' },
  { value: 'unsure', label: 'Unsure', description: 'Excluded from calibration fitting' },
] as const;

export const WELFARE_REASON_OPTIONS: ReadonlyArray<{ code: WelfareReasonCode; label: string }> = [
  { code: 'person_ok', label: 'Person okay' },
  { code: 'assistance_given', label: 'Assistance given' },
  { code: 'exclusion_zone_missed', label: 'Exclusion zone needed' },
] as const;

export const GENERAL_REASON_OPTIONS: ReadonlyArray<{ code: GeneralReasonCode; label: string }> = [
  { code: 'play', label: 'Play' },
  { code: 'hug', label: 'Greeting or hug' },
  { code: 'sport', label: 'Sport or exercise' },
  { code: 'staff', label: 'Staff activity' },
  { code: 'dance', label: 'Dance' },
  { code: 'other', label: 'Other benign movement' },
] as const;

export const WEAPON_CLASS_OPTIONS: ReadonlyArray<{ key: WeaponClassKey; label: string }> = [
  { key: 'knife', label: 'Knife-like objects' },
  { key: 'scissors', label: 'Scissors-like objects' },
  { key: 'baseball_bat', label: 'Baseball-bat-like objects' },
] as const;

export const SENSITIVITY_OPTIONS: ReadonlyArray<{ value: PatternSensitivity; label: string; note: string }> = [
  { value: 'low', label: 'Low', note: 'Fewer alerts (+0.10 threshold)' },
  { value: 'standard', label: 'Standard', note: 'Default threshold' },
  { value: 'high', label: 'High', note: 'Earlier alerts (-0.10 threshold)' },
] as const;

/**
 * COCO-17 skeleton bone pairs:
 * 0 nose, 1/2 eyes, 3/4 ears, 5/6 shoulders, 7/8 elbows, 9/10 wrists,
 * 11/12 hips, 13/14 knees, 15/16 ankles.
 */
export const COCO17_BONES: ReadonlyArray<readonly [number, number]> = [
  [0, 1],
  [0, 2],
  [1, 3],
  [2, 4],
  [5, 6],
  [5, 7],
  [7, 9],
  [6, 8],
  [8, 10],
  [5, 11],
  [6, 12],
  [11, 12],
  [11, 13],
  [13, 15],
  [12, 14],
  [14, 16],
] as const;

/** Minimum quantized keypoint confidence (`0..9`) required to draw a joint/bone (`0.3 * 9 ≈ 3`). */
export const MIN_KEYPOINT_CONF_LEVEL = 3;

export function patternDisplayLabel(pattern: string): string {
  const entry = PATTERN_CATALOG[pattern as PatternKey];
  return entry ? entry.label : pattern.replace(/_/g, ' ');
}

export function stageForPattern(pattern: string, fallbackStage?: PatternStageName): PatternStageName {
  if (pattern === 'person_down') return 'welfare';
  const entry = PATTERN_CATALOG[pattern as PatternKey];
  if (pattern === 'weapon_near_hand' && fallbackStage === 'critical') return 'critical';
  return entry?.stage ?? fallbackStage ?? 'early_warning';
}

export function isPatternAlertType(alertType: string | null | undefined): boolean {
  return Boolean(alertType && alertType.startsWith('pattern:'));
}

export function patternKeyFromAlertType(alertType: string): string {
  return alertType.startsWith('pattern:') ? alertType.slice('pattern:'.length) : alertType;
}

export function formatAlertTypeLabel(alertType: string): string {
  if (isPatternAlertType(alertType)) {
    return patternDisplayLabel(patternKeyFromAlertType(alertType));
  }
  return alertType.replace(/_/g, ' ');
}

export function patternStageForAlert(alert: {
  alert_type: string;
  severity?: string;
}): PatternStageName | null {
  if (!isPatternAlertType(alert.alert_type)) return null;
  const key = patternKeyFromAlertType(alert.alert_type);
  return stageForPattern(key, alert.severity === 'critical' ? 'critical' : undefined);
}

export function formatAlertScore(
  alert: { alert_type: string; confidence: number },
  options?: { short?: boolean },
): string {
  if (isPatternAlertType(alert.alert_type)) {
    return `score ${alert.confidence.toFixed(2)} (uncalibrated)`;
  }
  const pct = (alert.confidence * 100).toFixed(0);
  return options?.short ? `${pct}%` : `${pct}% conf`;
}

function escapeCsvCell(value: string): string {
  const safe = /^[=+\-@]/.test(value) ? `'${value}` : value;
  if (/[",\n\r]/.test(safe)) {
    return `"${safe.replace(/"/g, '""')}"`;
  }
  return safe;
}

export function buildSearchResultsCsv(
  alerts: ReadonlyArray<{
    id: number;
    camera_id: number | null;
    alert_type: string;
    severity: string;
    confidence: number;
    status: string;
    created_at: string;
  }>,
  cameraList: ReadonlyArray<{ id: number; name: string }>,
): string {
  const camMap = new Map(cameraList.map((c) => [c.id, c.name]));
  const header = ['ID', 'Type', 'Stage/Severity', 'Score/Confidence', 'Status', 'Camera', 'Timestamp'];
  const rows = alerts.map((alert) => {
    const patStage = patternStageForAlert(alert);
    const camName =
      alert.camera_id === null
        ? 'Removed camera'
        : camMap.get(alert.camera_id) ?? `Camera ${alert.camera_id}`;
    return [
      String(alert.id),
      formatAlertTypeLabel(alert.alert_type),
      patStage ?? alert.severity,
      formatAlertScore(alert, { short: true }),
      alert.status,
      camName,
      alert.created_at,
    ]
      .map(escapeCsvCell)
      .join(',');
  });
  return [header.join(','), ...rows].join('\n');
}

export function reasonOptionsForPattern(pattern: string): ReadonlyArray<{ code: PatternReasonCode; label: string }> {
  return pattern === 'person_down' ? WELFARE_REASON_OPTIONS : GENERAL_REASON_OPTIONS;
}

export function reasonCodeLabel(code: string | null | undefined): string {
  if (!code) return '';
  const found = [...WELFARE_REASON_OPTIONS, ...GENERAL_REASON_OPTIONS].find((opt) => opt.code === code);
  return found ? found.label : code.replace(/_/g, ' ');
}

export function feedbackLabelText(label: string | null | undefined): string {
  if (!label) return '';
  const found = FEEDBACK_LABEL_OPTIONS.find((opt) => opt.value === label);
  return found ? found.label : label.replace(/_/g, ' ');
}

export function formatShortDate(iso: string | null | undefined): string {
  if (!iso) return 'unknown date';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toISOString().slice(0, 10);
}

/**
 * Formats the empirical confirmation rate line shown ONLY when an active,
 * current site calibration exists for the pattern.
 */
export function formatConfirmedRateBanner(ratePercent: number, nEvents: number, calibratedDate: string | null | undefined): string {
  return `≈${Math.round(ratePercent)}% of similar alerts here were confirmed (N=${nEvents}, calibrated ${formatShortDate(calibratedDate)})`;
}

export interface ProfileTemplateMeta {
  key: string;
  name: string;
  description: string;
  icon: string;
  color: string;
  drawingTool: 'rectangle' | 'line';
  zoneTypes: string[];
  minZones: number;
  maxZones: number;
  instructions: string;
}

/**
 * Authoritative fallback metadata for all 11 built-in Sentinel camera profile
 * templates (plus legacy aliases), mirroring `sentinel/profiles/templates.py`.
 */
export const PROFILE_TEMPLATES_META: Record<string, ProfileTemplateMeta> = {
  foot_traffic: {
    key: 'foot_traffic',
    name: 'Foot Traffic',
    description: 'Count people entering and exiting through doorways.',
    icon: '👣',
    color: '#22c55e',
    drawingTool: 'line',
    zoneTypes: ['entry_line'],
    minZones: 1,
    maxZones: 4,
    instructions: 'Tap two points across the doorway to create a counting line.',
  },
  restricted_area: {
    key: 'restricted_area',
    name: 'Restricted Area',
    description: 'Get alerted when anyone enters a restricted zone.',
    icon: '🚫',
    color: '#ef4444',
    drawingTool: 'rectangle',
    zoneTypes: ['restricted'],
    minZones: 1,
    maxZones: 3,
    instructions: 'Draw a rectangle over the restricted area. Use Advanced mode for irregular shapes.',
  },
  merchandise_watch: {
    key: 'merchandise_watch',
    name: 'Merchandise Watch',
    description: 'Monitor areas for loitering near high-value merchandise.',
    icon: '🛍️',
    color: '#f59e0b',
    drawingTool: 'rectangle',
    zoneTypes: ['merchandise'],
    minZones: 1,
    maxZones: 5,
    instructions: 'Outline the merchandise display area you want to monitor.',
  },
  parking: {
    key: 'parking',
    name: 'Parking',
    description: 'Track parking spot occupancy in real time.',
    icon: '🅿️',
    color: '#3b82f6',
    drawingTool: 'rectangle',
    zoneTypes: ['parking_spot'],
    minZones: 1,
    maxZones: 50,
    instructions: 'Draw a rectangle over each parking spot.',
  },
  property_boundary: {
    key: 'property_boundary',
    name: 'Property Boundary',
    description: 'Detect people or vehicles within your property perimeter.',
    icon: '🏠',
    color: '#06b6d4',
    drawingTool: 'rectangle',
    zoneTypes: ['property'],
    minZones: 1,
    maxZones: 2,
    instructions: 'Outline the property boundary you want to monitor after hours.',
  },
  anti_theft: {
    key: 'anti_theft',
    name: 'Anti-Theft',
    description: 'Alert when someone exits without passing through checkout.',
    icon: '🛡️',
    color: '#8b5cf6',
    drawingTool: 'rectangle',
    zoneTypes: ['checkout', 'exit_zone'],
    minZones: 2,
    maxZones: 4,
    instructions: 'First, outline the checkout/POS area. Then outline each exit door.',
  },
  weapons_scan: {
    key: 'weapons_scan',
    name: 'Weapons Scan',
    description: 'Critical alert on weapon detection with a compatible model.',
    icon: '⚠️',
    color: '#dc2626',
    drawingTool: 'rectangle',
    zoneTypes: ['weapons_scan'],
    minZones: 1,
    maxZones: 3,
    instructions: 'Draw a rectangle over the area to scan for weapons.',
  },
  queue_monitor: {
    key: 'queue_monitor',
    name: 'Queue Monitor',
    description: 'Alert when checkout lines get too long. Track wait times.',
    icon: '👥',
    color: '#14b8a6',
    drawingTool: 'rectangle',
    zoneTypes: ['queue_zone'],
    minZones: 1,
    maxZones: 6,
    instructions: 'Draw a rectangle over each checkout line or waiting area.',
  },
  smoke_fire: {
    key: 'smoke_fire',
    name: 'Smoke & Fire',
    description: 'Detect smoke or flames via camera. Triggers critical safety alerts.',
    icon: '🔥',
    color: '#f97316',
    drawingTool: 'rectangle',
    zoneTypes: ['smoke_fire_zone'],
    minZones: 1,
    maxZones: 4,
    instructions: 'Draw a rectangle over the area to monitor for smoke or fire.',
  },
  license_plate: {
    key: 'license_plate',
    name: 'License Plate Reader',
    description: 'Read and log license plates from parking lot cameras.',
    icon: '🚗',
    color: '#6366f1',
    drawingTool: 'rectangle',
    zoneTypes: ['alpr_zone'],
    minZones: 1,
    maxZones: 4,
    instructions: 'Draw a rectangle over the lane or area where plates are visible.',
  },
  face_recognition: {
    key: 'face_recognition',
    name: 'Face Recognition',
    description: 'Identify known faces and alert on banned individuals or VIPs.',
    icon: '🙂',
    color: '#a855f7',
    drawingTool: 'rectangle',
    zoneTypes: ['face_zone'],
    minZones: 1,
    maxZones: 4,
    instructions: 'Draw a rectangle over the area where faces should be scanned (e.g., entrance, counter).',
  },
  occupancy: {
    key: 'occupancy',
    name: 'Occupancy',
    description: 'Monitor room or zone occupancy against capacity thresholds.',
    icon: '🏢',
    color: '#0ea5e9',
    drawingTool: 'rectangle',
    zoneTypes: ['occupancy_zone'],
    minZones: 1,
    maxZones: 6,
    instructions: 'Draw a rectangle around each area whose occupancy should be counted.',
  },
  loitering: {
    key: 'loitering',
    name: 'Loitering',
    description: 'Detect extended dwell time inside a monitored zone.',
    icon: '⏱️',
    color: '#eab308',
    drawingTool: 'rectangle',
    zoneTypes: ['loitering_zone'],
    minZones: 1,
    maxZones: 5,
    instructions: 'Outline the area where extended dwell time should trigger an alert.',
  },
};

export const PROFILE_TEMPLATE_NAMES: Record<string, string> = Object.fromEntries(
  Object.entries(PROFILE_TEMPLATES_META).map(([key, meta]) => [key, meta.name]),
);

export const ZONE_COLORS: Record<string, string> = {
  restricted: '#ef4444',
  entry_line: '#22c55e',
  parking_spot: '#3b82f6',
  merchandise: '#f59e0b',
  checkout: '#8b5cf6',
  property: '#06b6d4',
  exit_zone: '#f97316',
  weapons_scan: '#dc2626',
  queue_zone: '#14b8a6',
  smoke_fire_zone: '#f97316',
  alpr_zone: '#6366f1',
  face_zone: '#a855f7',
  occupancy_zone: '#0ea5e9',
  loitering_zone: '#eab308',
  pattern_exclusion: '#14b8a6',
  pattern_dwell: '#a855f7',
};

export function defaultZoneName(zoneType: string, kind: 'zone' | 'line' = 'zone'): string {
  if (zoneType === 'pattern_exclusion') return 'Exclusion zone';
  if (zoneType === 'pattern_dwell') return 'Dwell zone';
  return `${zoneType.replace(/_/g, ' ')} ${kind}`;
}

