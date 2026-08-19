import { test, expect } from '@playwright/test';

test.describe('Runtime Console & Network Error Hygiene', () => {
  test('all core pages load with zero unhandled exceptions or critical console errors', async ({ page }) => {
    const errorLogs: string[] = [];
    const pageErrors: string[] = [];

    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        const text = msg.text();
        // Ignore expected network 401 when probing unauthenticated session or expected offline media
        if (
          !text.includes('401') &&
          !text.includes('Failed to load resource') &&
          !text.includes('ERR_CONNECTION_REFUSED')
        ) {
          errorLogs.push(`[Console Error] ${text}`);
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
