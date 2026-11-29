const { createServer } = require('node:http');
const { readFile } = require('node:fs/promises');
const { extname, resolve, sep } = require('node:path');
const { expect, test } = require('@playwright/test');

const webRoot = resolve(__dirname, '../web');
const contentTypes = new Map([
  ['.css', 'text/css; charset=utf-8'],
  ['.html', 'text/html; charset=utf-8'],
  ['.js', 'text/javascript; charset=utf-8'],
]);
let server;
let baseURL;

test.beforeAll(async () => {
  server = createServer(async (request, response) => {
    let requestPath;
    try {
      requestPath = decodeURIComponent(new URL(request.url || '/', 'http://127.0.0.1').pathname);
    } catch {
      response.writeHead(400).end();
      return;
    }

    const assetPath = requestPath === '/' ? 'index.html' : requestPath.replace(/^\/+/, '');
    const filePath = resolve(webRoot, assetPath);
    if (filePath !== webRoot && !filePath.startsWith(`${webRoot}${sep}`)) {
      response.writeHead(404).end();
      return;
    }

    try {
      const content = await readFile(filePath);
      response.writeHead(200, {
        'Content-Type': contentTypes.get(extname(filePath)) || 'application/octet-stream',
      });
      response.end(content);
    } catch (error) {
      response.writeHead(error.code === 'ENOENT' || error.code === 'EISDIR' ? 404 : 500).end();
    }
  });

  await new Promise((resolveListen, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', resolveListen);
  });
  const address = server.address();
  if (!address || typeof address === 'string') {
    throw new Error('Expected the test web server to bind a TCP port.');
  }
  baseURL = `http://127.0.0.1:${address.port}`;
});

test.afterAll(async () => {
  if (!server) return;
  await new Promise((resolveClose, reject) => {
    server.close((error) => (error ? reject(error) : resolveClose()));
    server.closeAllConnections();
  });
});

test('theme choices receive real clicks while the BYOK popover is open', async ({ page }) => {
  await page.route('**/api/status', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({ live_available: false }),
  }));
  await page.goto(`${baseURL}/`);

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
