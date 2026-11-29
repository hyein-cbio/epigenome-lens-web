const { expect, test } = require('@playwright/test');

test('theme choices receive real clicks while the BYOK popover is open', async ({ page }) => {
  await page.route('**/api/status', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ live_available: false }),
  }));
  await page.goto('/');

  const byokSettings = page.locator('#byok-settings');
  await page.locator('#byok-settings > summary').click();
  await expect(byokSettings).toHaveAttribute('open', '');

  await page.locator('#theme-toggle').click();
  await expect(page.locator('#theme-menu')).toBeVisible();
  const popoverClosedAfterThemeClick = await byokSettings.evaluate((settings) => !settings.open);

  await page.getByRole('menuitemradio', { name: 'Dark theme' }).click({ timeout: 5_000 });
  expect(popoverClosedAfterThemeClick).toBe(true);
  await expect(byokSettings).not.toHaveAttribute('open');
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
});
