import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  getUtmParams,
  initAnalytics,
  analyticsWereLoaded,
  trackEvent,
  trackPageView,
  resetAnalyticsForTests,
} from '@/lib/analytics';

describe('Analytics UTM Capture & Privacy Signal Suppression', () => {
  const originalDnt = Object.getOwnPropertyDescriptor(window.navigator, 'doNotTrack');
  const originalGpc = Object.getOwnPropertyDescriptor(window.navigator, 'globalPrivacyControl');

  beforeEach(() => {
    sessionStorage.clear();
    localStorage.clear();
    resetAnalyticsForTests();
    vi.stubEnv('VITE_GA_MEASUREMENT_ID', 'G-TEST123456');
    vi.stubEnv('VITE_META_PIXEL_ID', '1234567890');
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    resetAnalyticsForTests();
    if (originalDnt) {
      Object.defineProperty(window.navigator, 'doNotTrack', originalDnt);
    } else {
      Object.defineProperty(window.navigator, 'doNotTrack', {
        value: null,
        configurable: true,
      });
    }
    if (originalGpc) {
      Object.defineProperty(window.navigator, 'globalPrivacyControl', originalGpc);
    } else {
      delete (window.navigator as unknown as Record<string, unknown>).globalPrivacyControl;
    }
    delete window.gtag;
    delete window.fbq;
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

  it('suppresses analytics script loading and event emission when navigator.doNotTrack === "1"', () => {
    localStorage.setItem(
      'sentinel-cookie-consent',
      JSON.stringify({ essential: true, analytics: true, marketing: true }),
    );
    Object.defineProperty(window.navigator, 'doNotTrack', {
      value: '1',
      configurable: true,
    });

    const gtagSpy = vi.fn();
    window.gtag = gtagSpy;

    initAnalytics();
    expect(analyticsWereLoaded()).toBe(false);

    trackEvent('demo_request_submitted', { cameras: '1-2' });
    trackPageView('/pricing');
    expect(gtagSpy).not.toHaveBeenCalled();
  });

  it('suppresses analytics script loading and event emission when navigator.globalPrivacyControl === true', () => {
    localStorage.setItem(
      'sentinel-cookie-consent',
      JSON.stringify({ essential: true, analytics: true, marketing: true }),
    );
    Object.defineProperty(window.navigator, 'globalPrivacyControl', {
      value: true,
      configurable: true,
    });

    const gtagSpy = vi.fn();
    window.gtag = gtagSpy;

    initAnalytics();
    expect(analyticsWereLoaded()).toBe(false);

    trackEvent('demo_request_submitted', { cameras: '1-2' });
    trackPageView('/demo');
    expect(gtagSpy).not.toHaveBeenCalled();
  });

  it('does not persist UTM parameters when DNT or GPC is enabled', () => {
    window.history.replaceState({}, '', '/?utm_source=test&utm_medium=email');
    Object.defineProperty(window.navigator, 'globalPrivacyControl', {
      value: true,
      configurable: true,
    });

    initAnalytics();
    expect(sessionStorage.getItem('sentinel-utm')).toBeNull();
    expect(getUtmParams()).toEqual({});
    window.history.replaceState({}, '', '/');
  });
});
