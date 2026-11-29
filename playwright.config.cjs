const { defineConfig } = require('@playwright/test');

module.exports = defineConfig({
  testDir: './tests',
  testMatch: '**/*.browser.spec.cjs',
  use: {
    browserName: 'chromium',
  },
});
