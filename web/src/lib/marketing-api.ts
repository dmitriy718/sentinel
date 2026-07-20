const REQUEST_TIMEOUT_MS = 10_000;
const MAX_RESPONSE_TEXT = 2_000;

export class MarketingApiError extends Error {
  constructor(
    public readonly status: number,
    public readonly responseBody = '',
  ) {
    super(status === 0 ? 'Marketing API unavailable' : `Marketing API error ${status}`);
    this.name = 'MarketingApiError';
  }
}

function apiBaseUrl(): string {
  const configured = String(import.meta.env.VITE_API_URL ?? '').trim();
  if (!configured) {
    throw new MarketingApiError(0);
  }
  let url: URL;
  try {
    url = new URL(configured);
  } catch {
    throw new MarketingApiError(0);
  }
  const localDevelopment =
    import.meta.env.DEV &&
    url.protocol === 'http:' &&
    ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname);
  if (url.protocol !== 'https:' && !localDevelopment) {
    throw new MarketingApiError(0);
  }
  return url.toString().replace(/\/+$/, '');
}

export async function postMarketingForm(
  path: '/api/contact' | '/api/demo-requests',
  payload: Record<string, string>,
): Promise<void> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
  try {
    const response = await fetch(`${apiBaseUrl()}${path}`, {
      method: 'POST',
      credentials: 'omit',
      redirect: 'error',
      headers: {
        'Content-Type': 'application/json',
        'X-Idempotency-Key': crypto.randomUUID(),
      },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    if (!response.ok) {
      const body = (await response.text().catch(() => '')).slice(
        0,
        MAX_RESPONSE_TEXT,
      );
      throw new MarketingApiError(response.status, body);
    }
  } catch (error) {
    if (error instanceof MarketingApiError) throw error;
    throw new MarketingApiError(0);
  } finally {
    window.clearTimeout(timer);
  }
}
