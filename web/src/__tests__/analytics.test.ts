import { describe, it, expect, beforeEach, vi } from 'vitest';
import { getUtmParams } from '@/lib/analytics';

describe('Analytics UTM Capture', () => {
  beforeEach(() => {
    sessionStorage.clear();
  });

  it('getUtmParams returns empty object when no UTMs stored', () => {
    expect(getUtmParams()).toEqual({});
  });

  it('getUtmParams parses stored UTMs', () => {
    const utms = {
      utm_source: 'google',
      utm_medium: 'cpc',
      utm_campaign: 'sentinel-demo-2026q1',
    };
    sessionStorage.setItem('sentinel-utm', JSON.stringify(utms));
    expect(getUtmParams()).toEqual(utms);
  });

  it('getUtmParams handles corrupted data gracefully', () => {
    sessionStorage.setItem('sentinel-utm', 'not-json');
    expect(getUtmParams()).toEqual({});
  });
});
