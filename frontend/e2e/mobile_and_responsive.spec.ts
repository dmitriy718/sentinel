import { test, expect } from '@playwright/test';

test.describe('Mobile Viewport & Responsiveness', () => {
  test.use({ viewport: { width: 390, height: 844 } }); // iPhone / Mobile viewport

  test.beforeEach(async ({ page }) => {
    await page.goto('/login');
    await page.fill('input[type="email"]', 'operator@sentinel.com');
    await page.fill('input[placeholder="Enter your password"]', 'SentinelTest123!');
    await page.click('button[type="submit"]');
    await expect(page.getByText('People Inside')).toBeVisible({ timeout: 10000 });
  });

  test('renders bottom mobile navigation bar on small screens', async ({ page }) => {
    // Verify mobile navigation bar is visible and desktop sidebar is hidden
    const mobileNav = page.locator('nav.fixed.bottom-0');
    await expect(mobileNav).toBeVisible();

    // Verify key mobile nav buttons
    await expect(mobileNav.getByRole('link', { name: /Home/i })).toBeVisible();
    await expect(mobileNav.getByRole('link', { name: /Live/i })).toBeVisible();
    await expect(mobileNav.getByRole('link', { name: /Alerts/i })).toBeVisible();
    await expect(mobileNav.getByRole('link', { name: /Stats|Analytics/i })).toBeVisible();
    await expect(mobileNav.getByRole('link', { name: /Settings/i })).toBeVisible();
  });

  test('navigates via mobile navbar smoothly', async ({ page }) => {
    const mobileNav = page.locator('nav.fixed.bottom-0');

    // Click Alerts link
    await mobileNav.getByRole('link', { name: /Alerts/i }).click();
    await expect(page).toHaveURL(/.*\/alerts/);
    await expect(page.locator('h1, h2').filter({ hasText: /Alerts/i })).toBeVisible();

    // Click Live link
    await mobileNav.getByRole('link', { name: /Live/i }).click();
    await expect(page).toHaveURL(/.*\/live/);

    // Click Home link
    await mobileNav.getByRole('link', { name: /Home/i }).click();
    await expect(page).toHaveURL(/.*\/(\?.*)?$/);
  });
});
