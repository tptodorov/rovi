import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  testMatch: '*.test.mjs',
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: 'http://127.0.0.1:8178',
    launchOptions: process.env.ROVI_CHROMIUM ? { executablePath: process.env.ROVI_CHROMIUM } : {},
  },
  webServer: { command: 'node tests/server.mjs', url: 'http://127.0.0.1:8178', reuseExistingServer: false },
});
