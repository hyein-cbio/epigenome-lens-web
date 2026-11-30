const { join } = require('node:path');
const { expect, test } = require('@playwright/test');

const BYOK_STATUS = { live_available: true, live_mode: 'byok' };
const ASSETS = new Map([['/', 'index.html'], ['/app.js', 'app.js'], ['/styles.css', 'styles.css']]);
test.use({ serviceWorkers: 'block' });

async function openApp(page, { status = BYOK_STATUS, protocol = 'https' } = {}) {
  const origin = `${protocol}://epigenome-lens.test`;
  await page.route('**/*', async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin && request.method() === 'GET') {
      if (url.pathname === '/api/status') return route.fulfill({ json: status });
      const asset = ASSETS.get(url.pathname);
      if (asset) return route.fulfill({ path: join(__dirname, '../web', asset) });
    }
    await route.abort();
    throw new Error(`Unexpected browser request: ${request.method()} ${url.origin}${url.pathname}`);
  });
  await page.goto(origin);
  const ready = protocol === 'https' && status.live_available;
  await expect(page.locator('#api-status-pill')).toHaveText(ready ? 'Cache + BYOK Live' : 'Cache Only');

  const keyPanel = page.locator('#byok-header-editor');
  return {
    themeButton: page.locator('#theme-toggle'),
    themeMenu: page.locator('#theme-menu'),
    keyButton: page.locator('#byok-settings > summary'),
    keyPanel,
    keyInput: keyPanel.getByLabel('AlphaGenome API key'),
  };
}

test('mouse switches popovers and a theme choice receives the real click', async ({ page }) => {
  const { themeButton, themeMenu, keyButton, keyPanel, keyInput } = await openApp(page);
  await keyButton.click();
  await keyInput.fill('synthetic draft with spaces');
  await keyInput.press('Enter');
  await expect(keyPanel.getByRole('alert')).toBeVisible();
  await keyPanel.getByRole('button', { name: 'Show' }).click();
  await expect(keyInput).toHaveAttribute('type', 'text');

  await themeButton.click();
  await expect(themeButton).toHaveAttribute('aria-expanded', 'true');
  await expect(keyPanel).toBeHidden();
  await themeMenu.getByRole('menuitemradio', { name: 'Dark theme' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(themeButton).toBeFocused();

  await themeButton.click();
  await keyButton.click();
  await expect(themeMenu).toBeHidden();
  await expect(themeButton).toHaveAttribute('aria-expanded', 'false');
  await expect(keyInput).toHaveValue('');
  await expect(keyInput).toHaveAttribute('type', 'password');
  await expect(keyPanel.getByRole('button', { name: 'Show' })).toHaveAttribute('aria-pressed', 'false');
  await expect(keyPanel.getByRole('alert')).toBeHidden();
  await expect(keyPanel.getByRole('button', { name: 'Clear' })).toBeDisabled();
});

test('keyboard switches popovers and Escape restores focus without clearing the saved key', async ({ page }) => {
  const { themeButton, themeMenu, keyButton, keyPanel, keyInput } = await openApp(page);
  await keyButton.focus();
  await page.keyboard.press('Space');
  await page.keyboard.press('Tab');
  await expect(keyInput).toBeFocused();
  await keyInput.fill('synthetic-page-key');
  await page.keyboard.press('Enter');
  await expect(page.locator('#auto-live')).toBeEnabled();

  await themeButton.press('ArrowDown');
  await expect(keyPanel).toBeHidden();
  await expect(themeMenu.getByRole('menuitemradio', { name: 'System theme' })).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(themeMenu).toBeHidden();
  await expect(themeButton).toBeFocused();

  await page.keyboard.press('Enter');
  await expect(themeMenu).toBeVisible();
  await keyButton.press('Enter');
  await expect(themeMenu).toBeHidden();
  await expect(keyPanel.getByRole('status')).toHaveText('Key set for this page.');
  await page.keyboard.press('Tab');
  await expect(keyInput).toBeFocused();
  await keyInput.fill('synthetic-replacement-draft');
  await page.keyboard.press('Escape');
  await expect(keyPanel).toBeHidden();
  await expect(keyButton).toBeFocused();
  await page.keyboard.press('Space');
  await expect(keyInput).toHaveValue('');
  await expect(page.locator('#auto-live')).toBeEnabled();
});

test('Escape dismisses the theme menu from both the trigger and outside the popover', async ({ page }) => {
  const { themeButton, themeMenu, keyButton } = await openApp(page);
  await themeButton.click();
  await expect(themeButton).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(themeMenu).toBeHidden();
  await expect(themeButton).toHaveAttribute('aria-expanded', 'false');
  await expect(themeButton).toBeFocused();

  await themeButton.click();
  await page.keyboard.press('Shift+Tab');
  await expect(keyButton).toBeFocused();
  await page.keyboard.press('Escape');
  await expect(themeMenu).toBeHidden();
  await expect(keyButton).toBeFocused();
});

test('closing and reopening the key popover in the same task discards drafts', async ({ page }) => {
  const { keyButton, keyInput } = await openApp(page);
  await keyButton.click();
  for (const dismissWith of ['summary', 'Escape', 'outside click']) {
    await keyInput.fill('synthetic-unsaved-draft');
    // Do not give the browser time to dispatch a queued <details> toggle event.
    const snapshot = await keyInput.evaluate((input, action) => {
      const settings = input.closest('details');
      const summary = settings.querySelector('summary');
      if (action === 'summary') summary.click();
      else if (action === 'outside click') document.getElementById('query-input').click();
      else input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }));
      const closed = !settings.open;
      summary.click();
      return { closed, reOpened: settings.open, draft: input.value };
    }, dismissWith);
    expect(snapshot, dismissWith).toEqual({ closed: true, reOpened: true, draft: '' });
  }
});

test('opening the header key editor from code closes the theme menu and focuses key entry', async ({ page }) => {
  const { themeButton, themeMenu, keyInput } = await openApp(page);
  await themeButton.click();
  await page.evaluate(() => focusKeyEditor());
  await expect(themeMenu).toBeHidden();
  await expect(themeButton).toHaveAttribute('aria-expanded', 'false');
  await expect(keyInput).toBeFocused();
});

for (const [label, options] of [
  ['cache-only', { status: { live_available: false } }],
  ['HTTP', { protocol: 'http' }],
]) {
  test(`${label} keeps key entry and auto-live disabled`, async ({ page }) => {
    const { themeButton, themeMenu, keyButton, keyInput } = await openApp(page, options);
    await keyButton.click();
    await expect(keyInput).toBeDisabled();
    await expect(page.locator('#auto-live')).toBeDisabled();
    await themeButton.click();
    await expect(keyInput).toBeHidden();
    await expect(themeMenu).toBeVisible();
  });
}
