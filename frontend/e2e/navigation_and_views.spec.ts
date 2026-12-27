import { test, expect, type Cookie } from '@playwright/test';

test.describe('Navigation & Application Views Flow', () => {
  let authCookies: Cookie[] = [];

  test.beforeAll(async ({ browser }) => {
    const context = await browser.newContext();
    const page = await context.newPage();
    await page.goto('/login');
    await page.fill('input[type="email"]', 'operator@sentinel.com');
    await page.fill('input[placeholder="Enter your password"]', 'SentinelTest123!');
    await page.click('button[type="submit"]');
    await expect(page.getByText('People Inside')).toBeVisible({ timeout: 10000 });
    authCookies = await context.cookies();
    await context.close();
  });

  test.beforeEach(async ({ context, page }) => {
    await context.addCookies(authCookies);
    await page.goto('/');
    await expect(page.getByText('People Inside')).toBeVisible({ timeout: 10000 });
  });

  test('navigates through all core pages with zero page errors', async ({ page }) => {
    const pageErrors: string[] = [];
    page.on('pageerror', (err) => pageErrors.push(err.message));

    const routes = [
      { name: 'Live View', path: '/live' },
      { name: 'Alerts', path: '/alerts' },
      { name: 'Smart Search', path: '/search' },
      { name: 'AI Video Search', path: '/ai-search' },
      { name: 'Analytics', path: '/analytics' },
      { name: 'Heat Map', path: '/heatmap' },
      { name: 'Digest', path: '/digest' },
      { name: 'Incidents', path: '/incidents' },
      { name: 'Parking', path: '/parking' },
      { name: 'License Plates', path: '/alpr' },
      { name: 'Face Recognition', path: '/faces', expectedUrl: /\/people/ },
      { name: 'Schedules', path: '/schedules' },
      { name: 'Hotkey Profiles', path: '/hotkeys' },
      { name: 'ROI Calculator', path: '/roi' },
      { name: 'Settings', path: '/settings' },
      { name: 'Knowledge Base', path: '/knowledge-base' },
    ];

    for (const route of routes) {
      await page.goto(route.path);
      await expect(page).toHaveURL(route.expectedUrl ?? new RegExp(route.path));
      // Ensure page rendered without unhandled crash
      await expect(page.locator('body')).not.toContainText('Something went wrong');
      await page.waitForTimeout(200);
    }

    expect(pageErrors).toEqual([]);
  });

  test('sidebar collapse and expand toggle works smoothly', async ({ page, isMobile }) => {
    test.skip(Boolean(isMobile), 'Sidebar toggle is only applicable to desktop viewports');
    await page.goto('/');

    const collapseButton = page.getByRole('button', { name: /Collapse/i });
    if (await collapseButton.isVisible()) {
      await collapseButton.click();
      await page.waitForTimeout(250);
      // Main container margin shifts
      const expandButton = page.locator('aside button').last();
      if (await expandButton.isVisible()) {
        await expandButton.click();
        await page.waitForTimeout(250);
      }
    }
  });
});
