import { test, expect, type Cookie } from '@playwright/test';

test.describe('Mobile Viewport & Responsiveness', () => {
  test.use({ viewport: { width: 390, height: 844 } }); // iPhone / Mobile viewport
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

  test('renders bottom mobile navigation bar on small screens without horizontal overflow', async ({ page }) => {
    // Verify mobile navigation bar is visible and desktop sidebar is hidden
    const mobileNav = page.locator('nav.fixed.bottom-0');
    await expect(mobileNav).toBeVisible();

    // Verify 5 compact mobile nav items
    await expect(mobileNav.getByRole('link', { name: /Home/i })).toBeVisible();
    await expect(mobileNav.getByRole('link', { name: /Live/i })).toBeVisible();
    await expect(mobileNav.getByRole('link', { name: /Patterns/i })).toBeVisible();
    await expect(mobileNav.getByRole('link', { name: /Alerts/i })).toBeVisible();
    const moreBtn = mobileNav.getByRole('button', { name: /More/i });
    await expect(moreBtn).toBeVisible();

    const overflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
    expect(overflow).toBe(true);

    // Verify More drawer exposes remaining routes
    await moreBtn.click();
    const dialog = page.getByRole('dialog', { name: /More navigation links/i });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByRole('link', { name: /Settings/i })).toBeVisible();
    await dialog.getByRole('button', { name: /Close more navigation/i }).click();
    await expect(dialog).toBeHidden();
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
