// Drives the relay page in Chromium for apps/relay/tests/test_integration.py.
// usage: node drive.mjs <relay-url> <scenario>   scenarios: stop | tab-close | hold
// Prints "ARMED", "DRIVING", then (stop|tab-close) "DONE" with readouts; hold waits for SIGTERM.
import { chromium } from '@playwright/test';

const [url, scenario] = process.argv.slice(2);
const browser = await chromium.launch(process.env.ROVI_CHROMIUM ? { executablePath: process.env.ROVI_CHROMIUM } : {});
const context = await browser.newContext({ extraHTTPHeaders: { 'Tailscale-User-Login': 'test@example.com' } });
const page = await context.newPage();
await page.goto(url);
await page.locator('#connect').click();
await page.waitForSelector('body[data-phase=connected]');
for (let i = 0; i < 20 && (await page.locator('#state').textContent()) !== 'armed'; i++) {
  await page.locator('#arm').click(); await page.waitForTimeout(500);
}
if ((await page.locator('#state').textContent()) !== 'armed') { console.log('FAIL not armed', await page.locator('#message').textContent()); process.exit(1); }
console.log('ARMED');
const box = await page.locator('#forward').boundingBox();
await page.mouse.move(box.x + 5, box.y + 5); await page.mouse.down();
await page.waitForTimeout(1000);
const readout = async () => ({ rtt: await page.locator('#rtt').textContent(), age: await page.locator('#age').textContent(),
  state: await page.locator('#state').textContent() });
console.log('DRIVING', JSON.stringify(await readout()));
if (scenario === 'stop') { await page.mouse.up(); await page.locator('#stop').click(); await page.waitForTimeout(500); }
else if (scenario === 'tab-close') { await page.close(); }
else { await new Promise(r => process.on('SIGTERM', r)); }
console.log('DONE');
await browser.close();
