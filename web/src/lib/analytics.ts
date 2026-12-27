/** Consent-gated analytics without generated inline script injection. */

interface Consent {
  essential: true;
  analytics: boolean;
  marketing: boolean;
}

type EventParams = Record<string, string | number | boolean>;

declare global {
  interface Window {
    dataLayer: unknown[];
    gtag?: (...args: unknown[]) => void;
    clarity?: (...args: unknown[]) => void;
    fbq?: ((...args: unknown[]) => void) & { queue?: unknown[]; loaded?: boolean };
    _linkedin_data_partner_ids?: string[];
    lintrk?: ((action: string, data: unknown) => void) & { q?: unknown[] };
  }
}

const CONSENT_KEY = 'sentinel-cookie-consent';
const SCRIPT_ATTRIBUTE = 'data-sentinel-analytics';
const loaded = new Set<string>();

function getConsent(): Consent | null {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(CONSENT_KEY) ?? 'null');
    if (
      typeof value === 'object' &&
      value !== null &&
      (value as Partial<Consent>).essential === true &&
      typeof (value as Partial<Consent>).analytics === 'boolean' &&
      typeof (value as Partial<Consent>).marketing === 'boolean'
    ) {
      return value as Consent;
    }
  } catch {
    // Corrupt state is treated as no consent.
  }
  return null;
}

function injectScript(id: string, src: string, onLoad?: () => void): void {
  if (loaded.has(id)) return;
  const script = document.createElement('script');
  script.async = true;
  script.src = src;
  script.dataset.sentinelAnalytics = id;
  if (onLoad) script.onload = onLoad;
  script.onerror = () => loaded.delete(id);
  loaded.add(id);
  document.head.appendChild(script);
}

function valid(value: unknown, pattern: RegExp): value is string {
  return typeof value === 'string' && pattern.test(value);
}

function loadGA4(measurementId: string): void {
  window.dataLayer = window.dataLayer || [];
  window.gtag = (...args: unknown[]) => window.dataLayer.push(args);
  window.gtag('consent', 'default', {
    analytics_storage: 'granted',
    ad_storage: 'denied',
  });
  injectScript(
    'ga4',
    `https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(measurementId)}`,
    () => {
      window.gtag?.('js', new Date());
      window.gtag?.('config', measurementId, { send_page_view: true });
    },
  );
}

function loadGTM(containerId: string): void {
  window.dataLayer = window.dataLayer || [];
  window.dataLayer.push({ 'gtm.start': Date.now(), event: 'gtm.js' });
  injectScript(
    'gtm',
    `https://www.googletagmanager.com/gtm.js?id=${encodeURIComponent(containerId)}`,
  );
}

function loadClarity(projectId: string): void {
  window.clarity = (...args: unknown[]) => {
    const queue = (window.clarity as unknown as { q?: unknown[] }).q ?? [];
    queue.push(args);
    (window.clarity as unknown as { q: unknown[] }).q = queue;
  };
  injectScript(
    'clarity',
    `https://www.clarity.ms/tag/${encodeURIComponent(projectId)}`,
  );
}

function loadLinkedIn(partnerId: string): void {
  window._linkedin_data_partner_ids = [partnerId];
  const tracker = ((action: string, data: unknown) => {
    tracker.q = tracker.q ?? [];
    tracker.q.push([action, data]);
  }) as NonNullable<Window['lintrk']>;
  window.lintrk = tracker;
  injectScript(
    'linkedin',
    'https://snap.licdn.com/li.lms-analytics/insight.min.js',
  );
}

function loadMetaPixel(pixelId: string): void {
  const tracker = ((...args: unknown[]) => {
    tracker.queue = tracker.queue ?? [];
    tracker.queue.push(args);
  }) as NonNullable<Window['fbq']>;
  tracker.loaded = true;
  window.fbq = tracker;
  injectScript(
    'meta-pixel',
    'https://connect.facebook.net/en_US/fbevents.js',
    () => {
      window.fbq?.('init', pixelId);
      window.fbq?.('track', 'PageView');
    },
  );
}

function captureUtmParams(): void {
  const params = new URLSearchParams(window.location.search);
  const values: Record<string, string> = {};
  for (const key of [
    'utm_source',
    'utm_medium',
    'utm_campaign',
    'utm_term',
    'utm_content',
  ]) {
    const value = params.get(key);
    if (value) values[key] = value.slice(0, 200);
  }
  if (Object.keys(values).length) {
    try {
      sessionStorage.setItem('sentinel-utm', JSON.stringify(values));
    } catch {
      // Storage unavailable (private browsing / quota).
    }
  }
}

export function getUtmParams(): Record<string, string> {
  try {
    const value: unknown = JSON.parse(
      sessionStorage.getItem('sentinel-utm') ?? '{}',
    );
    if (typeof value !== 'object' || value === null || Array.isArray(value)) {
      return {};
    }
    return Object.fromEntries(
      Object.entries(value)
        .filter(
          (entry): entry is [string, string] =>
            typeof entry[1] === 'string' && entry[1].length <= 200,
        )
        .slice(0, 5),
    );
  } catch {
    return {};
  }
}

let initialized = false;

export function isPrivacySignalEnabled(): boolean {
  if (typeof navigator === 'undefined') return false;
  return (
    navigator.doNotTrack === '1' ||
    (navigator as Navigator & { globalPrivacyControl?: boolean }).globalPrivacyControl === true
  );
}

export function initAnalytics(): void {
  if (initialized) return;
  initialized = true;
  if (isPrivacySignalEnabled()) return;
  captureUtmParams();
  const consent = getConsent();
  if (!consent) return;
  const env = import.meta.env;

  if (consent.analytics) {
    const gtmId = env.VITE_GTM_CONTAINER_ID;
    const gaId = env.VITE_GA_MEASUREMENT_ID;
    const clarityId = env.VITE_CLARITY_PROJECT_ID;
    if (valid(gtmId, /^GTM-[A-Z0-9]{4,20}$/)) loadGTM(gtmId);
    else if (valid(gaId, /^G-[A-Z0-9]{6,20}$/)) loadGA4(gaId);
    if (valid(clarityId, /^[a-z0-9]{6,20}$/)) loadClarity(clarityId);
  }

  if (consent.marketing) {
    const linkedInId = env.VITE_LINKEDIN_PARTNER_ID;
    const metaPixelId = env.VITE_META_PIXEL_ID;
    if (valid(linkedInId, /^\d{3,20}$/)) loadLinkedIn(linkedInId);
    if (valid(metaPixelId, /^\d{3,20}$/)) loadMetaPixel(metaPixelId);
  }
}

export function refreshAnalytics(): void {
  initialized = false;
  initAnalytics();
}

export function resetAnalyticsForTests(): void {
  initialized = false;
  loaded.clear();
  document.querySelectorAll(`script[${SCRIPT_ATTRIBUTE}]`).forEach((el) => el.remove());
}

export function analyticsWereLoaded(): boolean {
  return document.querySelector(`script[${SCRIPT_ATTRIBUTE}]`) !== null;
}

export function trackEvent(name: string, params?: EventParams): void {
  if (!/^[a-z][a-z0-9_]{0,39}$/.test(name)) return;
  if (isPrivacySignalEnabled()) return;
  const consent = getConsent();
  const enriched = { ...getUtmParams(), ...params };
  if (consent?.analytics) window.gtag?.('event', name, enriched);
  if (consent?.marketing) {
    window.lintrk?.('track', { conversion_id: name });
    window.fbq?.('trackCustom', name, enriched);
  }
}

export function trackPageView(path: string): void {
  if (isPrivacySignalEnabled()) return;
  const consent = getConsent();
  if (consent?.analytics) {
    window.gtag?.('event', 'page_view', { page_path: path.slice(0, 500) });
  }
  if (consent?.marketing) window.fbq?.('track', 'PageView');
}
