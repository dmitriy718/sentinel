import { describe, it, expect, beforeEach, vi } from 'vitest';
import {
  getVariant,
  trackConversion,
  getExperimentStats,
  getRecentConversions,
  calculateSignificance,
  resetExperimentData,
  DEFAULT_EXPERIMENT,
  type Experiment,
} from '@/lib/ab-testing';

// Mock analytics to prevent side effects
vi.mock('@/lib/analytics', () => ({
  trackEvent: vi.fn(),
}));

describe('A/B Testing', () => {
  beforeEach(() => {
    localStorage.clear();
    sessionStorage.clear();
  });

  describe('getVariant', () => {
    it('returns a valid variant', () => {
      const variant = getVariant();
      expect(['A', 'B', 'C']).toContain(variant);
    });

    it('returns the same variant on subsequent calls', () => {
      const first = getVariant();
      const second = getVariant();
      expect(first).toBe(second);
    });

    it('returns the winner when experiment has a declared winner', () => {
      const experiment: Experiment = {
        ...DEFAULT_EXPERIMENT,
        winner: 'B',
        active: false,
      };
      const variant = getVariant(experiment);
      expect(variant).toBe('B');
    });

    it('persists assignment in localStorage', () => {
      const variant = getVariant();
      const stored = localStorage.getItem(`sentinel-ab-${DEFAULT_EXPERIMENT.id}`);
      expect(stored).toBe(variant);
    });
  });

  describe('trackConversion', () => {
    it('records a conversion', () => {
      getVariant(); // Assign variant first
      trackConversion('demo_request_submitted');
      const conversions = getRecentConversions();
      expect(conversions).toHaveLength(1);
      expect(conversions[0]!.event).toBe('demo_request_submitted');
    });

    it('tags conversion with correct variant', () => {
      const variant = getVariant();
      trackConversion('contact_form_submitted');
      const conversions = getRecentConversions();
      expect(conversions[0]!.variant).toBe(variant);
    });
  });

  describe('getExperimentStats', () => {
    it('returns stats for all variants', () => {
      const stats = getExperimentStats();
      expect(stats).toHaveLength(3);
      expect(stats.map(s => s.variant)).toEqual(['A', 'B', 'C']);
    });

    it('starts with zero visitors and conversions', () => {
      const stats = getExperimentStats();
      stats.forEach(s => {
        expect(s.visitors).toBe(0);
        expect(s.conversions).toBe(0);
        expect(s.conversionRate).toBe(0);
      });
    });
  });

  describe('calculateSignificance', () => {
    it('returns 1 when no data', () => {
      expect(calculateSignificance(0, 0, 0, 0)).toBe(1);
    });

    it('returns high p-value for similar rates', () => {
      const p = calculateSignificance(1000, 50, 1000, 52);
      expect(p).toBeGreaterThan(0.05);
    });

    it('returns low p-value for very different rates', () => {
      const p = calculateSignificance(1000, 50, 1000, 150);
      expect(p).toBeLessThan(0.05);
    });
  });

  describe('resetExperimentData', () => {
    it('clears conversions and visitors', () => {
      getVariant();
      trackConversion('test');
      resetExperimentData();
      const stats = getExperimentStats();
      stats.forEach(s => {
        expect(s.visitors).toBe(0);
        expect(s.conversions).toBe(0);
      });
    });
  });
});
