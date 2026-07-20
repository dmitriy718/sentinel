import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  MarketingApiError,
  postMarketingForm,
} from '@/lib/marketing-api';

describe('postMarketingForm', () => {
  beforeEach(() => {
    vi.stubEnv('VITE_API_URL', 'https://forms.example.com');
    vi.stubGlobal('fetch', vi.fn());
  });

  afterEach(() => {
    vi.unstubAllEnvs();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('rejects a missing API endpoint without transmitting data', async () => {
    vi.stubEnv('VITE_API_URL', '');
    await expect(
      postMarketingForm('/api/contact', { email: 'buyer@example.com' }),
    ).rejects.toMatchObject({ status: 0 });
    expect(fetch).not.toHaveBeenCalled();
  });

  it('sends an idempotent JSON request on success', async () => {
    vi.mocked(fetch).mockResolvedValue(new Response(null, { status: 204 }));
    await postMarketingForm('/api/demo-requests', {
      email: 'buyer@example.com',
    });
    expect(fetch).toHaveBeenCalledOnce();
    expect(fetch).toHaveBeenCalledWith(
      'https://forms.example.com/api/demo-requests',
      expect.objectContaining({
        method: 'POST',
        credentials: 'omit',
        redirect: 'error',
        body: JSON.stringify({ email: 'buyer@example.com' }),
      }),
    );
    const options = vi.mocked(fetch).mock.calls[0][1] as RequestInit;
    expect((options.headers as Record<string, string>)['X-Idempotency-Key']).toBeTruthy();
  });

  it.each([400, 422, 429])('preserves a %i client error', async (status) => {
    vi.mocked(fetch).mockResolvedValue(
      new Response('invalid submission', { status }),
    );
    await expect(
      postMarketingForm('/api/contact', { email: 'buyer@example.com' }),
    ).rejects.toEqual(
      expect.objectContaining<Partial<MarketingApiError>>({
        status,
        responseBody: 'invalid submission',
      }),
    );
  });

  it('preserves a server error', async () => {
    vi.mocked(fetch).mockResolvedValue(
      new Response('temporary failure', { status: 503 }),
    );
    await expect(
      postMarketingForm('/api/contact', { email: 'buyer@example.com' }),
    ).rejects.toMatchObject({ status: 503 });
  });

  it('normalizes an offline request to status zero', async () => {
    vi.mocked(fetch).mockRejectedValue(new TypeError('offline'));
    await expect(
      postMarketingForm('/api/contact', { email: 'buyer@example.com' }),
    ).rejects.toMatchObject({ status: 0 });
  });
});
