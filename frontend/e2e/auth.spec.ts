import { test, expect } from '@playwright/test';

test.describe('Authentication & Session Management Flows', () => {
  test('unauthenticated visitor is redirected to /login', async ({ page }) => {
    await page.goto('/');
    await expect(page).toHaveURL(/.*\/login/);
    await expect(page.locator('h1')).toContainText('Sentinel');
    await expect(page.getByRole('button', { name: /Sign In/i })).toBeVisible();
  });

  test('displays error on invalid credentials', async ({ page }) => {
    await page.goto('/login');
    await page.fill('input[type="email"]', 'wrong@sentinel.com');
    await page.fill('input[placeholder="Enter your password"]', 'InvalidPassword123!');
    await page.click('button[type="submit"]');

    await expect(page.getByText('Invalid email or password')).toBeVisible();
    await expect(page).toHaveURL(/.*\/login/);
  });

  test('successful login redirects to dashboard', async ({ page }) => {
    await page.goto('/login');
    await page.fill('input[type="email"]', 'operator@sentinel.com');
    await page.fill('input[placeholder="Enter your password"]', 'SentinelTest123!');
    await page.click('button[type="submit"]');

    await expect(page).toHaveURL(/.*\/(\?.*)?$/);
    await expect(page.getByText('People Inside')).toBeVisible({ timeout: 10000 });
  });

  test('forced password change user is redirected to /change-password', async ({ page }) => {
    await page.goto('/login');
    await page.fill('input[type="email"]', 'forced@sentinel.com');
    await page.fill('input[placeholder="Enter your password"]', 'SentinelTest123!');
    await page.click('button[type="submit"]');

    await expect(page).toHaveURL(/.*\/change-password/);
    await expect(page.getByText('Replace your temporary password')).toBeVisible({ timeout: 10000 });
  });

  test('logout invalidates session and returns to login screen', async ({ page }) => {
    // 1. Sign in as operator
    await page.goto('/login');
    await page.fill('input[type="email"]', 'operator@sentinel.com');
    await page.fill('input[placeholder="Enter your password"]', 'SentinelTest123!');
    await page.click('button[type="submit"]');

    await expect(page.getByText('People Inside')).toBeVisible({ timeout: 10000 });

    // 2. Click sign out (top header or sidebar)
    const signOutBtn = page.getByRole('button', { name: /Logout/i }).first();
    await expect(signOutBtn).toBeVisible();
    await signOutBtn.click();

    // 3. Verify redirected to login
    await expect(page).toHaveURL(/.*\/login/);
    await expect(page.getByRole('button', { name: /Sign In/i })).toBeVisible();

    // 4. Try directly visiting protected dashboard again
    await page.goto('/');
    await expect(page).toHaveURL(/.*\/login/);
  });
});
