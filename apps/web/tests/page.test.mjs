import { test, expect } from '@playwright/test';

// A fake RTCPeerConnection records what the page sends and lets the test push relay messages.
const FAKE = () => {
  const sent = { ctl: [], cmd: [] }, channels = {};
  class Channel {
    constructor(label) { this.label = label; this.readyState = 'connecting'; channels[label] = this; }
    send(data) { sent[this.label].push(JSON.parse(data)); }
    close() { this.readyState = 'closed'; this.onclose?.(); }
    open() { this.readyState = 'open'; this.onopen?.(); }
    push(msg) { this.onmessage?.({ data: JSON.stringify(msg) }); }
  }
  window.RTCPeerConnection = class {
    constructor() { this.connectionState = 'new'; }
    createDataChannel(label) { return new Channel(label); }
    async createOffer() { return { type: 'offer', sdp: 'fake' }; }
    async setLocalDescription() {}
    async setRemoteDescription() { setTimeout(() => { this.connectionState = 'connected'; this.onconnectionstatechange?.(); Object.values(channels).forEach(c => c.open()); }, 0); }
    get localDescription() { return { type: 'offer', sdp: 'fake' }; }
    close() {}
    async getStats() { return new Map(); }
  };
  window.fake = { sent, channels };
};

async function open(page) {
  await page.addInitScript(FAKE);
  await page.route('**/offer', route => route.fulfill({ json: { type: 'answer', sdp: 'fake' } }));
  await page.route('**/video', route => route.fulfill({ status: 204 }));
  await page.route('**/whoami', route => route.fulfill({ json: { login: 'todor@example.com' } }));
  await page.goto('/');
  await page.locator('#connect').click();
  await expect(page.locator('body')).toHaveAttribute('data-phase', 'connected');
}
const status = (page, extra = {}) => page.evaluate(m => fake.channels.cmd.push({ t: 'status', state: 'disarmed', rtt_ms: 12,
  rejected: 0, video_age_ms: 40, car: null, path: null, ...m }), extra);

test('hold sends about 20 Hz while pressed and stops on release', async ({ page }) => {
  await open(page);
  const fwd = page.locator('#forward');
  const box = await fwd.boundingBox();
  await page.mouse.move(box.x + 5, box.y + 5); await page.mouse.down();
  await page.waitForTimeout(1000);
  const during = await page.evaluate(() => fake.sent.ctl.filter(m => m.vx === 1).length);
  expect(during).toBeGreaterThan(14); expect(during).toBeLessThan(26);
  await page.mouse.up();
  const after = await page.evaluate(() => fake.sent.ctl.length);
  await page.waitForTimeout(400);
  const last = await page.evaluate(() => fake.sent.ctl.at(-1));
  expect(last).toMatchObject({ vx: 0, vy: 0, wz: 0 });
  expect(await page.evaluate(() => fake.sent.ctl.length)).toBeLessThanOrEqual(after + 1);
  const seqs = await page.evaluate(() => fake.sent.ctl.map(m => m.seq));
  expect(seqs).toEqual([...seqs].sort((a, b) => a - b)); expect(new Set(seqs).size).toBe(seqs.length);
});

test('hidden tab stops sending', async ({ page }) => {
  await open(page);
  const box = await page.locator('#forward').boundingBox();
  await page.mouse.move(box.x + 5, box.y + 5); await page.mouse.down();
  await page.waitForTimeout(300);
  await page.evaluate(() => { Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
    document.dispatchEvent(new Event('visibilitychange')); });
  const n = await page.evaluate(() => fake.sent.ctl.length);
  await page.waitForTimeout(400);
  expect(await page.evaluate(() => fake.sent.ctl.length)).toBeLessThanOrEqual(n + 1);
  expect(await page.evaluate(() => fake.sent.ctl.at(-1))).toMatchObject({ vx: 0, vy: 0, wz: 0 });
});

test('arm button sends arm on cmd channel', async ({ page }) => {
  await open(page); await status(page);
  await page.locator('#arm').click();
  expect(await page.evaluate(() => fake.sent.cmd.filter(m => m.t === 'arm').length)).toBe(1);
});

test('stop button is always enabled and sends stop', async ({ page }) => {
  await open(page);
  await expect(page.locator('#stop')).toBeEnabled();
  await page.locator('#stop').click();
  expect(await page.evaluate(() => fake.sent.cmd.some(m => m.t === 'stop'))).toBe(true);
  await page.evaluate(() => fake.channels.cmd.close());
  await expect(page.locator('#stop')).toBeEnabled();
});

test('no-video badge when frame age is over 1 s', async ({ page }) => {
  await open(page);
  await status(page, { video_age_ms: 200 });
  await expect(page.locator('#no-video')).toBeHidden();
  await status(page, { video_age_ms: 1500 });
  await expect(page.locator('#no-video')).toBeVisible();
  await status(page, { video_age_ms: null });
  await expect(page.locator('#no-video')).toBeVisible();
});

test('shows rtt and labels last reported when disconnected', async ({ page }) => {
  await open(page); await status(page, { rtt_ms: 37 });
  await expect(page.locator('#rtt')).toContainText('37');
  await expect(page.locator('#label')).toBeHidden();
  await page.evaluate(() => fake.channels.cmd.close());
  await expect(page.locator('body')).toHaveAttribute('data-phase', 'disconnected');
  await expect(page.locator('#label')).toBeVisible();
  await expect(page.locator('#rtt')).toContainText('37');
});

test('mode buttons are disabled while armed', async ({ page }) => {
  await open(page); await status(page);
  await expect(page.locator('#mode-home')).toBeEnabled();
  await page.evaluate(() => fake.channels.cmd.push({ t: 'state', state: 'armed' }));
  await expect(page.locator('#mode-home')).toBeDisabled();
  await expect(page.locator('#mode-car')).toBeDisabled();
  await page.locator('#stop').click();
  await page.evaluate(() => fake.channels.cmd.push({ t: 'state', state: 'disarmed', reason: 'stop' }));
  await expect(page.locator('#mode-home')).toBeEnabled();
});

test('refusal is shown to the operator', async ({ page }) => {
  await open(page);
  await page.evaluate(() => fake.channels.cmd.push({ t: 'refused', cmd: 'arm', reason: 'no-video' }));
  await expect(page.locator('#message')).toContainText('no-video');
});

test('no third-party scripts', async ({ page }) => {
  await page.goto('/');
  const srcs = await page.$$eval('script[src]', s => s.map(e => e.getAttribute('src')));
  for (const src of srcs) expect(new URL(src, page.url()).origin).toBe(new URL(page.url()).origin);
  expect(await page.$$eval('link[href^="http"], img[src^="http"]', e => e.length)).toBe(0);
});

test('holding backward after a forward tap never drives forward', async ({ page }) => {
  await open(page);
  const press = async id => { const b = await page.locator(id).boundingBox(); await page.mouse.move(b.x + 5, b.y + 5); await page.mouse.down(); };
  await press('#forward'); await page.waitForTimeout(150); await page.mouse.up();
  await page.evaluate(() => { fake.sent.ctl.length = 0; });
  await press('#backward'); await page.waitForTimeout(600); await page.mouse.up();
  const sent = await page.evaluate(() => fake.sent.ctl);
  expect(sent.filter(m => m.vx > 0)).toEqual([]);
  expect(sent.some(m => m.vx === -1)).toBe(true);
});

test('shows who is signed in', async ({ page }) => {
  await open(page);
  await expect(page.locator('#user')).toHaveText('todor@example.com');
});

test('says so when the identity cannot be read', async ({ page }) => {
  await page.addInitScript(FAKE);
  await page.route('**/whoami', route => route.fulfill({ status: 403, json: { error: 'forbidden' } }));
  await page.goto('/');
  await expect(page.locator('#user')).toHaveText('not signed in');
});

test('measures the ping round trip, shows it and reports it with the next ping', async ({ page }) => {
  await open(page);
  const pings = () => page.evaluate(() => fake.sent.cmd.filter(m => m.t === 'ping'));
  await expect.poll(async () => (await pings()).length, { timeout: 3000 }).toBeGreaterThan(0);
  expect((await pings())[0].rtt).toBeUndefined();  // nothing measured yet
  await page.waitForTimeout(60);
  await page.evaluate(() => fake.channels.cmd.push({ t: 'pong', id: fake.sent.cmd.filter(m => m.t === 'ping')[0].id }));
  await expect(page.locator('#link')).toHaveText(/^\d+ ms$/);
  await expect.poll(async () => (await pings()).some(m => m.rtt !== undefined), { timeout: 3000 }).toBe(true);
  const rtt = (await pings()).find(m => m.rtt !== undefined).rtt;
  expect(rtt).toBeGreaterThanOrEqual(50);
  expect(rtt).toBeLessThan(1500);
});

test('nothing on the page can be selected, dragged or opened with a long press', async ({ page }) => {
  await open(page);
  const selected = await page.evaluate(() => { getSelection().selectAllChildren(document.body); return getSelection().toString(); });
  expect(selected).toBe('');
  const styles = await page.evaluate(() => [...document.querySelectorAll('button, #video')].map(e => {
    const s = getComputedStyle(e); return { id: e.id, select: s.userSelect, events: s.pointerEvents };
  }));
  for (const s of styles.filter(s => s.id !== 'video')) expect(s.select, s.id).toBe('none');
  expect(styles.find(s => s.id === 'video').events).toBe('none');  // no long-press image menu, no drag
  const prevented = await page.evaluate(() => {
    const e = new MouseEvent('contextmenu', { bubbles: true, cancelable: true });
    document.getElementById('forward').dispatchEvent(e); return e.defaultPrevented;
  });
  expect(prevented).toBe(true);
});

test('the page never scrolls on a phone and the drive pad stays on screen', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 700 });
  await open(page);
  const fit = await page.evaluate(() => ({ scroll: document.documentElement.scrollHeight - innerHeight,
    padBottom: document.querySelector('.pad').getBoundingClientRect().bottom, stopBottom: document.getElementById('stop').getBoundingClientRect().bottom, h: innerHeight }));
  expect(fit.scroll).toBeLessThanOrEqual(0);
  expect(fit.stopBottom).toBeLessThanOrEqual(fit.h);
  expect(fit.padBottom).toBeLessThanOrEqual(fit.h);
});

test('the landscape layout fits a phone held sideways without scrolling', async ({ page }) => {
  await page.setViewportSize({ width: 844, height: 390 });
  await open(page);
  const fit = await page.evaluate(() => ({ scroll: document.documentElement.scrollHeight - innerHeight, w: document.documentElement.scrollWidth - innerWidth,
    video: document.querySelector('.video').getBoundingClientRect().bottom, stop: document.getElementById('stop').getBoundingClientRect().bottom, h: innerHeight }));
  expect(fit.scroll).toBeLessThanOrEqual(0);
  expect(fit.w).toBeLessThanOrEqual(0);
  expect(fit.video).toBeLessThanOrEqual(fit.h);
  expect(fit.stop).toBeLessThanOrEqual(fit.h);
});

test('buttons hold no selectable text: labels are generated content with an aria-label', async ({ page }) => {
  await open(page);
  const buttons = await page.evaluate(() => [...document.querySelectorAll('button')].map(b => ({
    id: b.id, text: b.textContent.trim(), aria: b.getAttribute('aria-label'), shown: getComputedStyle(b, '::before').content })));
  expect(buttons.length).toBeGreaterThanOrEqual(9);
  for (const b of buttons) {
    expect(b.text, `${b.id} has text`).toBe('');
    expect(b.aria, `${b.id} aria-label`).toBeTruthy();
    expect(b.shown, `${b.id} visible label`).not.toMatch(/^(none|normal)$/);
  }
});

// --- the last frame stays; the stream and the session come back by themselves ---

const GIF = Buffer.from('R0lGODlhAQABAIAAAAUEBAAAACwAAAAAAQABAAACAkQBADs=', 'base64');

test('a stalled video never hides the last frame: the badge is a small corner tag', async ({ page }) => {
  await open(page);
  await status(page, { video_age_ms: 1500 });
  const badge = page.locator('#no-video');
  await expect(badge).toBeVisible();
  const [b, v] = await Promise.all([badge.boundingBox(), page.locator('.video').boundingBox()]);
  expect(b.width * b.height).toBeLessThan(v.width * v.height * 0.1);
  expect(await badge.evaluate(e => getComputedStyle(e).pointerEvents)).toBe('none');
});

test('a stalled stream is reloaded while the last frame stays on screen', async ({ page }) => {
  let requests = 0;
  await page.addInitScript(FAKE);
  await page.route('**/offer', route => route.fulfill({ json: { type: 'answer', sdp: 'fake' } }));
  await page.route('**/whoami', route => route.fulfill({ json: { login: 'todor@example.com' } }));
  await page.route('**/video*', route => ++requests === 1
    ? route.fulfill({ contentType: 'image/gif', body: GIF }) : route.fulfill({ status: 204 }));
  await page.goto('/');
  await page.locator('#connect').click();
  await expect(page.locator('body')).toHaveAttribute('data-phase', 'connected');
  await expect.poll(() => page.locator('#video').evaluate(i => i.complete && i.naturalWidth)).toBe(1);
  await status(page, { video_age_ms: 4000 });
  await expect.poll(() => requests).toBeGreaterThanOrEqual(2);
  const img = page.locator('#video');
  expect(await img.evaluate(i => i.complete && i.naturalWidth)).toBe(1);  // the reload failed; the old frame is still shown
});

test('a finished stream is retried', async ({ page }) => {
  let requests = 0;
  await page.addInitScript(FAKE);
  await page.route('**/offer', route => route.fulfill({ json: { type: 'answer', sdp: 'fake' } }));
  await page.route('**/whoami', route => route.fulfill({ json: { login: 'todor@example.com' } }));
  await page.route('**/video*', route => { requests++; return route.fulfill({ status: 204 }); });
  await page.goto('/');
  await page.locator('#connect').click();
  await expect.poll(() => requests, { timeout: 8000 }).toBeGreaterThanOrEqual(3);
});

test('after a connection was made, a lost session reconnects by itself', async ({ page }) => {
  let offers = 0;
  await open(page);
  await page.route('**/offer', route => { offers++; return route.fulfill({ json: { type: 'answer', sdp: 'fake' } }); });
  await page.evaluate(() => fake.channels.cmd.push({ t: 'ended', reason: 'idle' }));
  await expect(page.locator('body')).toHaveAttribute('data-phase', 'connected', { timeout: 8000 });
  expect(offers).toBe(1);
  await expect(page.locator('#message')).toContainText('Arm to drive');  // a new session is disarmed
  await expect(page.locator('#arm')).toBeEnabled();
});

test('a relay that is unreachable is retried until it answers', async ({ page }) => {
  let offers = 0;
  await open(page);
  await page.route('**/offer', route => ++offers < 3
    ? route.fulfill({ status: 503 }) : route.fulfill({ json: { type: 'answer', sdp: 'fake' } }));
  await page.evaluate(() => fake.channels.cmd.close());
  await expect(page.locator('body')).toHaveAttribute('data-phase', 'connected', { timeout: 12000 });
  expect(offers).toBe(3);
});

test('a first connect that fails is not retried', async ({ page }) => {
  let offers = 0;
  await page.addInitScript(FAKE);
  await page.route('**/offer', route => { offers++; return route.fulfill({ status: 503 }); });
  await page.route('**/video*', route => route.fulfill({ status: 204 }));
  await page.route('**/whoami', route => route.fulfill({ json: { login: 'todor@example.com' } }));
  await page.goto('/');
  await page.locator('#connect').click();
  await page.waitForTimeout(2500);
  expect(offers).toBe(1);
});

test('a refused sign-in stops the reconnecting', async ({ page }) => {
  let offers = 0;
  await open(page);
  await page.route('**/offer', route => { offers++; return route.fulfill({ status: 403 }); });
  await page.evaluate(() => fake.channels.cmd.close());
  await page.waitForTimeout(3000);
  expect(offers).toBe(1);
  await expect(page.locator('body')).toHaveAttribute('data-phase', 'disconnected');
});
