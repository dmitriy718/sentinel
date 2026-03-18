/**
 * Lightweight A/B testing framework.
 *
 * Assigns visitors to variants (A, B, C) on first visit and persists the
 * assignment in localStorage + a cookie for server-side consistency.
 * All conversion events are tagged with the active variant so analytics
 * (GA4, PostHog, etc.) can segment results.
 */

import { trackEvent } from './analytics';

// ---------- types ----------

export type Variant = 'A' | 'B' | 'C';

export interface Experiment {
  id: string;
  name: string;
  variants: Variant[];
  /** Percentage weights per variant (must sum to 1). Defaults to equal split. */
  weights?: number[];
  /** If set, all traffic goes to this variant (winner declared). */
  winner?: Variant | null;
  active: boolean;
}

export interface ConversionRecord {
  variant: Variant;
  event: string;
  timestamp: number;
  path: string;
}

export interface VariantStats {
  variant: Variant;
  visitors: number;
  conversions: number;
  conversionRate: number;
}

// ---------- constants ----------

const STORAGE_PREFIX = 'sentinel-ab-';
const CONVERSIONS_KEY = 'sentinel-ab-conversions';
const VISITOR_KEY = 'sentinel-ab-visitors';

// ---------- default experiment ----------

export const DEFAULT_EXPERIMENT: Experiment = {
  id: 'landing-hero-2026q1',
  name: 'Landing Page Hero Test',
  variants: ['A', 'B', 'C'],
  weights: [0.34, 0.33, 0.33],
  winner: null,
  active: true,
};

// ---------- variant assignment ----------

function getStorageKey(experimentId: string): string {
  return `${STORAGE_PREFIX}${experimentId}`;
}

function pickVariant(experiment: Experiment): Variant {
  if (experiment.winner) return experiment.winner;

  const weights = experiment.weights ?? experiment.variants.map(() => 1 / experiment.variants.length);
  const rand = Math.random();
  let cumulative = 0;
  for (let i = 0; i < experiment.variants.length; i++) {
    cumulative += weights[i]!;
    if (rand < cumulative) return experiment.variants[i]!;
  }
  return experiment.variants[experiment.variants.length - 1]!;
}

/**
 * Get (or assign) the variant for a visitor in a given experiment.
 */
export function getVariant(experiment: Experiment = DEFAULT_EXPERIMENT): Variant {
  if (!experiment.active && experiment.winner) return experiment.winner;

  const key = getStorageKey(experiment.id);

  // Check existing assignment
  try {
    const stored = localStorage.getItem(key);
    if (stored && experiment.variants.includes(stored as Variant)) {
      return stored as Variant;
    }
  } catch {
    // localStorage unavailable — pick randomly and don't persist
  }

  // New visitor — assign variant
  const variant = pickVariant(experiment);

  try {
    localStorage.setItem(key, variant);
    // Also set a cookie for potential server-side reads
    document.cookie = `${key}=${variant};path=/;max-age=${60 * 60 * 24 * 90};SameSite=Lax`;
  } catch {
    // Storage unavailable
  }

  // Record visitor
  recordVisitor(variant);

  // Track assignment event
  trackEvent('ab_variant_assigned', {
    experiment_id: experiment.id,
    variant,
  });

  return variant;
}

// ---------- conversion tracking ----------

function getConversions(): ConversionRecord[] {
  try {
    const raw = localStorage.getItem(CONVERSIONS_KEY);
    return raw ? (JSON.parse(raw) as ConversionRecord[]) : [];
  } catch {
    return [];
  }
}

function saveConversions(records: ConversionRecord[]): void {
  try {
    localStorage.setItem(CONVERSIONS_KEY, JSON.stringify(records));
  } catch {
    // Storage full or unavailable
  }
}

/**
 * Record a conversion event for the current variant.
 */
export function trackConversion(
  event: string,
  experiment: Experiment = DEFAULT_EXPERIMENT,
): void {
  const variant = getVariant(experiment);
  const record: ConversionRecord = {
    variant,
    event,
    timestamp: Date.now(),
    path: window.location.pathname,
  };

  const conversions = getConversions();
  conversions.push(record);
  saveConversions(conversions);

  // Also fire analytics event tagged with variant
  trackEvent('ab_conversion', {
    experiment_id: experiment.id,
    variant,
    conversion_event: event,
  });
}

// ---------- visitor tracking ----------

function getVisitors(): Record<Variant, number> {
  try {
    const raw = localStorage.getItem(VISITOR_KEY);
    return raw ? (JSON.parse(raw) as Record<Variant, number>) : { A: 0, B: 0, C: 0 };
  } catch {
    return { A: 0, B: 0, C: 0 };
  }
}

function recordVisitor(variant: Variant): void {
  try {
    const visitors = getVisitors();
    visitors[variant] = (visitors[variant] ?? 0) + 1;
    localStorage.setItem(VISITOR_KEY, JSON.stringify(visitors));
  } catch {
    // Storage unavailable
  }
}

// ---------- stats for admin dashboard ----------

/**
 * Get aggregated stats for the admin dashboard.
 * In a production setup this would read from a server-side database.
 * For now it reads from localStorage (useful for development and demo).
 */
export function getExperimentStats(experiment: Experiment = DEFAULT_EXPERIMENT): VariantStats[] {
  const visitors = getVisitors();
  const conversions = getConversions();

  return experiment.variants.map(variant => {
    const variantConversions = conversions.filter(c => c.variant === variant);
    const visitorCount = visitors[variant] ?? 0;
    const conversionCount = variantConversions.length;
    return {
      variant,
      visitors: visitorCount,
      conversions: conversionCount,
      conversionRate: visitorCount > 0 ? conversionCount / visitorCount : 0,
    };
  });
}

/**
 * Get recent conversion events for display.
 */
export function getRecentConversions(limit = 50): ConversionRecord[] {
  return getConversions()
    .sort((a, b) => b.timestamp - a.timestamp)
    .slice(0, limit);
}

/**
 * Calculate statistical significance using a simple z-test for proportions.
 * Returns a p-value. < 0.05 is typically considered significant.
 */
export function calculateSignificance(
  controlVisitors: number,
  controlConversions: number,
  treatmentVisitors: number,
  treatmentConversions: number,
): number {
  if (controlVisitors === 0 || treatmentVisitors === 0) return 1;

  const p1 = controlConversions / controlVisitors;
  const p2 = treatmentConversions / treatmentVisitors;
  const pPooled = (controlConversions + treatmentConversions) / (controlVisitors + treatmentVisitors);

  if (pPooled === 0 || pPooled === 1) return 1;

  const se = Math.sqrt(pPooled * (1 - pPooled) * (1 / controlVisitors + 1 / treatmentVisitors));
  if (se === 0) return 1;

  const z = Math.abs(p1 - p2) / se;

  // Approximate two-tailed p-value from z-score
  // Using the error function approximation
  const p = 2 * (1 - normalCdf(z));
  return Math.min(Math.max(p, 0), 1);
}

function normalCdf(x: number): number {
  const a1 = 0.254829592;
  const a2 = -0.284496736;
  const a3 = 1.421413741;
  const a4 = -1.453152027;
  const a5 = 1.061405429;
  const p = 0.3275911;

  const sign = x < 0 ? -1 : 1;
  x = Math.abs(x) / Math.sqrt(2);
  const t = 1 / (1 + p * x);
  const y = 1 - ((((a5 * t + a4) * t + a3) * t + a2) * t + a1) * t * Math.exp(-x * x);
  return 0.5 * (1 + sign * y);
}

/**
 * Clear all A/B test data (for admin reset).
 */
export function resetExperimentData(): void {
  try {
    localStorage.removeItem(CONVERSIONS_KEY);
    localStorage.removeItem(VISITOR_KEY);
    // Keep variant assignments — resetting those mid-test would corrupt results
  } catch {
    // Storage unavailable
  }
}
