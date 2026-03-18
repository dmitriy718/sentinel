/**
 * Consent-aware analytics layer.
 *
 * Loads tracking scripts only after the user has granted the appropriate
 * cookie consent category. All scripts are injected dynamically — nothing
 * loads until consent is confirmed.
 *
 * Environment variables (set in .env or .env.production):
 *   VITE_GA_MEASUREMENT_ID   – Google Analytics 4 (G-XXXXXXXXXX)
 *   VITE_GTM_CONTAINER_ID    – Google Tag Manager (GTM-XXXXXXX)
 *   VITE_CLARITY_PROJECT_ID  – Microsoft Clarity
 *   VITE_LINKEDIN_PARTNER_ID – LinkedIn Insight Tag
 *   VITE_META_PIXEL_ID       – Meta (Facebook) Pixel
 */

// ---------- types ----------

interface Consent {
  essential: true;
  analytics: boolean;
  marketing: boolean;
}

type EventParams = Record<string, string | number | boolean>;

// ---------- globals for TypeScript ----------

declare global {
  interface Window {
    dataLayer: unknown[];
    gtag: (...args: unknown[]) => void;
    clarity: (...args: unknown[]) => void;
    fbq: (...args: unknown[]) => void;
    _linkedin_data_partner_ids: string[];
    lintrk: ((action: string, data: unknown) => void) & { q: unknown[] };
  }
}

// ---------- helpers ----------

const CONSENT_KEY = 'sentinel-cookie-consent';
const loaded = new Set<string>();

function getConsent(): Consent | null {
  try {
    const raw = localStorage.getItem(CONSENT_KEY);
    if (!raw) return null;
    return JSON.parse(raw) as Consent;
  } catch {
    return null;
  }
}

function injectScript(id: string, src: string, onLoad?: () => void): void {
  if (loaded.has(id)) return;
  loaded.add(id);
  const script = document.createElement('script');
  script.async = true;
  script.src = src;
  if (onLoad) script.onload = onLoad;
  document.head.appendChild(script);
}

function injectInline(id: string, code: string): void {
  if (loaded.has(id)) return;
  loaded.add(id);
  const script = document.createElement('script');
  script.textContent = code;
  document.head.appendChild(script);
}

// ---------- provider loaders ----------

function loadGA4(measurementId: string): void {
  injectScript('ga4', `https://www.googletagmanager.com/gtag/js?id=${measurementId}`, () => {
    window.dataLayer = window.dataLayer || [];
    window.gtag = function gtag() {
      // eslint-disable-next-line prefer-rest-params
      window.dataLayer.push(arguments);
    };
    window.gtag('js', new Date());
    window.gtag('config', measurementId, {
      send_page_view: true,
    });
  });
}

function loadGTM(containerId: string): void {
  window.dataLayer = window.dataLayer || [];
  window.dataLayer.push({ 'gtm.start': new Date().getTime(), event: 'gtm.js' });
  injectScript('gtm', `https://www.googletagmanager.com/gtm.js?id=${containerId}`);
}

function loadClarity(projectId: string): void {
  injectInline('clarity', `
    (function(c,l,a,r,i,t,y){
      c[a]=c[a]||function(){(c[a].q=c[a].q||[]).push(arguments)};
      t=l.createElement(r);t.async=1;t.src="https://www.clarity.ms/tag/"+i;
      y=l.getElementsByTagName(r)[0];y.parentNode.insertBefore(t,y);
    })(window,document,"clarity","script","${projectId}");
  `);
}

function loadLinkedIn(partnerId: string): void {
  window._linkedin_data_partner_ids = window._linkedin_data_partner_ids || [];
  window._linkedin_data_partner_ids.push(partnerId);
  injectInline('linkedin', `
    (function(l){
      if(!l){window.lintrk=function(a,b){window.lintrk.q.push([a,b])};
      window.lintrk.q=[]}
      var s=document.getElementsByTagName("script")[0];
      var b=document.createElement("script");
      b.type="text/javascript";b.async=true;
      b.src="https://snap.licdn.com/li.lms-analytics/insight.min.js";
      s.parentNode.insertBefore(b,s);
    })(window.lintrk);
  `);
}

function loadMetaPixel(pixelId: string): void {
  injectInline('meta-pixel', `
    !function(f,b,e,v,n,t,s)
    {if(f.fbq)return;n=f.fbq=function(){n.callMethod?
    n.callMethod.apply(n,arguments):n.queue.push(arguments)};
    if(!f._fbq)f._fbq=n;n.push=n;n.loaded=!0;n.version='2.0';
    n.queue=[];t=b.createElement(e);t.async=!0;
    t.src=v;s=b.getElementsByTagName(e)[0];
    s.parentNode.insertBefore(t,s)}(window, document,'script',
    'https://connect.facebook.net/en_US/fbevents.js');
    fbq('init', '${pixelId}');
    fbq('track', 'PageView');
  `);
}

// ---------- UTM capture ----------

function captureUtmParams(): void {
  const params = new URLSearchParams(window.location.search);
  const utmKeys = ['utm_source', 'utm_medium', 'utm_campaign', 'utm_term', 'utm_content'];
  const utm: Record<string, string> = {};
  let hasUtm = false;
  for (const key of utmKeys) {
    const val = params.get(key);
    if (val) {
      utm[key] = val;
      hasUtm = true;
    }
  }
  if (hasUtm) {
    sessionStorage.setItem('sentinel-utm', JSON.stringify(utm));
  }
}

export function getUtmParams(): Record<string, string> {
  try {
    const raw = sessionStorage.getItem('sentinel-utm');
    return raw ? (JSON.parse(raw) as Record<string, string>) : {};
  } catch {
    return {};
  }
}

// ---------- public API ----------

let initialized = false;

/**
 * Initialize analytics based on current cookie consent.
 * Safe to call multiple times — each provider loads at most once.
 */
export function initAnalytics(): void {
  if (initialized) return;
  initialized = true;

  captureUtmParams();

  const consent = getConsent();
  if (!consent) return; // No consent stored yet — load nothing

  const env = import.meta.env;

  // Analytics-category providers
  if (consent.analytics) {
    const gtmId = env.VITE_GTM_CONTAINER_ID as string | undefined;
    const gaId = env.VITE_GA_MEASUREMENT_ID as string | undefined;
    const clarityId = env.VITE_CLARITY_PROJECT_ID as string | undefined;

    // Prefer GTM if both GTM and GA4 IDs are set (GTM can deploy GA4 internally)
    if (gtmId) {
      loadGTM(gtmId);
    } else if (gaId) {
      loadGA4(gaId);
    }

    if (clarityId) loadClarity(clarityId);
  }

  // Marketing-category providers
  if (consent.marketing) {
    const linkedInId = env.VITE_LINKEDIN_PARTNER_ID as string | undefined;
    const metaPixelId = env.VITE_META_PIXEL_ID as string | undefined;

    if (linkedInId) loadLinkedIn(linkedInId);
    if (metaPixelId) loadMetaPixel(metaPixelId);
  }
}

/**
 * Re-check consent and load any newly permitted providers.
 * Called after the cookie banner saves new preferences.
 */
export function refreshAnalytics(): void {
  initialized = false;
  initAnalytics();
}

/**
 * Track a custom event across all active analytics providers.
 *
 * @example trackEvent('demo_request_submitted', { source: 'pricing_page' })
 */
export function trackEvent(name: string, params?: EventParams): void {
  const consent = getConsent();
  const utm = getUtmParams();
  const enriched = { ...utm, ...params };

  // GA4 / GTM
  if (consent?.analytics && window.gtag) {
    window.gtag('event', name, enriched);
  }

  // LinkedIn
  if (consent?.marketing && window.lintrk) {
    window.lintrk('track', { conversion_id: name });
  }

  // Meta Pixel
  if (consent?.marketing && window.fbq) {
    window.fbq('trackCustom', name, enriched);
  }

  // Always log to console in development
  if (import.meta.env.DEV) {
    console.log(`[Analytics] ${name}`, enriched);
  }
}

/**
 * Track a page view. Called on route changes in SPAs.
 */
export function trackPageView(path: string): void {
  const consent = getConsent();

  if (consent?.analytics && window.gtag) {
    window.gtag('event', 'page_view', { page_path: path });
  }

  if (consent?.marketing && window.fbq) {
    window.fbq('track', 'PageView');
  }
}
