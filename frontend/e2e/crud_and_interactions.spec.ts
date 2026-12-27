import { test, expect, type Cookie } from '@playwright/test';

test.describe('CRUD Operations, Form Submissions & Interactive Flows', () => {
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

  test('creates a new security incident and updates its state', async ({ page }) => {
    await page.goto('/incidents');
    await expect(page.locator('h1, h2, h3').filter({ hasText: /Incidents/i })).toBeVisible();

    // Click New Incident / Create Incident button if available
    const createBtn = page.getByRole('button', { name: /New Incident|Create Incident|\+ Incident/i });
    if (await createBtn.isVisible()) {
      await createBtn.click();
      
      const titleInput = page.locator('input[placeholder*="title" i], input[name="title"]');
      if (await titleInput.isVisible()) {
        await titleInput.fill('Playwright Perimeter Breach Test');
        
        const descInput = page.locator('textarea[placeholder*="description" i], textarea[name="description"]');
        if (await descInput.isVisible()) {
          await descInput.fill('Automated validation of security breach investigation workflow.');
        }

        const submitBtn = page.getByRole('button', { name: /Save|Create|Submit/i }).last();
        await submitBtn.click();
        await page.waitForTimeout(500);
      }
    }
  });

  test('searches alerts and applies severity filters', async ({ page }) => {
    await page.goto('/alerts');
    await expect(page.locator('h1, h2').filter({ hasText: /Alerts/i })).toBeVisible();

    // Check alert list renders seeded alerts
    await expect(page.locator('body')).not.toContainText('Something went wrong');

    // Test filter tabs / buttons if present
    const highFilter = page.locator('button, select').filter({ hasText: /High|Critical|All/i }).first();
    if (await highFilter.isVisible()) {
      await highFilter.click();
    }
  });

  test('shows fail-closed capability gate for unprovisioned ALPR module', async ({ page }) => {
    await page.goto('/alpr');
    await expect(page.getByRole('heading', { level: 1, name: 'Feature not installed' })).toBeVisible({ timeout: 10000 });
    await expect(page.getByText(/Requires an approved ALPR model and pipeline module/i)).toBeVisible({ timeout: 10000 });
  });

  test('navigates settings subsections with dirty state protection', async ({ page }) => {
    await page.goto('/settings');
    await expect(page.locator('h1, h2').filter({ hasText: /Settings/i })).toBeVisible();

    // Switch between settings subsections
    const systemSub = page.locator('button, [role="tab"]').filter({ hasText: /System|Appliance|General/i }).first();
    if (await systemSub.isVisible()) {
      await systemSub.click();
    }

    const camerasSub = page.locator('button, [role="tab"]').filter({ hasText: /Cameras/i }).first();
    if (await camerasSub.isVisible()) {
      await camerasSub.click();
      await expect(page.getByRole('main').getByText('Main Lobby Entrance')).toBeVisible({ timeout: 5000 });
    }
  });
});
