import { test, expect } from '@playwright/test';

test.describe('Runtime Console & Network Error Hygiene', () => {
  test('all core pages load with zero unhandled exceptions or critical console errors', async ({ page }) => {
    const errorLogs: string[] = [];
    const pageErrors: string[] = [];

    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        const text = msg.text();
        const url = msg.location().url || '';
        const isExpectedAuthProbe = text.includes('status of 401');
        const isExpectedOfflineWatchdog =
          text.includes('status of 503') &&
          /\/api\/system\/health(?:\?|$)/.test(url);
        const isExpectedOfflineMedia =
          text.includes('Failed to load resource') &&
          (/\/api\/stream\/|\/preview|\/clips\/|\/thumbnails\//.test(url) ||
            /ERR_CONNECTION_REFUSED/.test(text));
        if (
          !isExpectedAuthProbe &&
          !isExpectedOfflineWatchdog &&
          !isExpectedOfflineMedia &&
          !text.includes('ERR_CONNECTION_REFUSED')
        ) {
          errorLogs.push(`[Console Error] ${text}${url ? ` (${url})` : ''}`);
        }
      }
    });

    page.on('pageerror', (err) => {
      pageErrors.push(`[Page Error] ${err.message}`);
    });

    // 1. Visit Login
    await page.goto('/login');
    await page.waitForLoadState('networkidle');

    // 2. Sign in
    await page.fill('input[type="email"]', 'operator@sentinel.com');
    await page.fill('input[placeholder="Enter your password"]', 'SentinelTest123!');
    await page.click('button[type="submit"]');
    await expect(page.getByText('People Inside')).toBeVisible({ timeout: 10000 });

    // 3. Visit Key Routes
    const paths = [
      '/',
      '/live',
      '/alerts',
      '/search',
      '/analytics',
      '/heatmap',
      '/incidents',
      '/schedules',
      '/settings',
      '/knowledge-base',
    ];
    for (const p of paths) {
      await page.goto(p);
      await page.waitForLoadState('domcontentloaded');
      await page.waitForTimeout(150);
    }

    expect(pageErrors).toEqual([]);
    expect(errorLogs).toEqual([]);
  });
});
