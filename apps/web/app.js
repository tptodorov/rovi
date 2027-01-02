import { createHold } from './hold.js';

const $ = id => document.getElementById(id);
const VIDEO_GATE_MS = 1000;
const VIDEO_STALL_MS = 3000;  // the relay has had no new frame for this long: open the stream again
let pc = null, ctl = null, cmd = null, seq = 0, last = null, armed = false, pingId = 0, pingAt = new Map(), linkRtt = null;
let wantConnected = false, retryTimer = null, retryN = 0, reloading = false;
const down = new Set();
let held = null;  // the one button currently driving

const phase = p => { document.body.dataset.phase = p; refresh(); };
// A touch controller: no long-press menu, no text selection, no image drag anywhere.
for (const type of ['contextmenu', 'selectstart', 'dragstart']) document.addEventListener(type, e => e.preventDefault());
const say = text => { $('message').textContent = text; };
const sendCmd = msg => { if (cmd?.readyState === 'open') cmd.send(JSON.stringify(msg)); };
const hold = createHold({
  send: v => { if (ctl?.readyState === 'open') ctl.send(JSON.stringify({ t: 'sp', seq: seq++, ...v })); },
});

function refresh() {
  const connected = document.body.dataset.phase === 'connected';
  $('connect').disabled = document.body.dataset.phase === 'connecting' || connected;
  $('arm').disabled = !connected || armed;
  $('mode-home').disabled = $('mode-car').disabled = !connected || armed;
  $('label').hidden = connected || last === null;
  const s = last;
  $('state').textContent = armed ? 'armed' : s?.state ?? '–';
  $('rtt').textContent = s?.rtt_ms == null ? '–' : `${Math.round(s.rtt_ms)} ms`;
  $('age').textContent = s?.video_age_ms == null ? '–' : `${Math.round(s.video_age_ms)} ms`;
  $('car').textContent = s?.car ? [s.car.state, s.car.reason].filter(Boolean).join(' / ') : '–';
  $('path').textContent = s?.path ?? '–';
  $('rejected').textContent = s?.rejected ?? 0;
  $('no-video').hidden = !connected || (s?.video_age_ms != null && s.video_age_ms <= VIDEO_GATE_MS);
  if (connected && s?.video_age_ms > VIDEO_STALL_MS) reloadVideo();
}

// The stream is swapped only once the new one shows a frame, so the last frame stays up through any drop.
function watchVideo(img) { img.onerror = () => setTimeout(reloadVideo, 1000); }
function reloadVideo() {
  if (reloading) return;
  reloading = true;
  const old = $('video'), next = old.cloneNode(false);
  const end = retry => { clearTimeout(timer); next.onload = next.onerror = null; reloading = false; if (retry) setTimeout(reloadVideo, 2000); };
  const timer = setTimeout(() => { next.removeAttribute('src'); end(true); }, 5000);
  next.onload = () => { old.replaceWith(next); watchVideo(next); end(false); };
  next.onerror = () => end(wantConnected);
  next.src = `video?${Date.now()}`;
}

// Once connected, a lost session comes back by itself (disarmed: arming stays a deliberate act).
function scheduleReconnect() {
  if (!wantConnected || document.hidden || retryTimer) return;
  retryTimer = setTimeout(() => { retryTimer = null; connect(true); }, Math.min(500 * 2 ** retryN++, 5000));
}

function onCmd(event) {
  const msg = JSON.parse(event.data);
  if (msg.t === 'status') { last = msg; armed = msg.state === 'armed'; }
  else if (msg.t === 'pong') {  // browser to relay round trip, reported with the next ping so the relay can log it
    const sent = pingAt.get(msg.id);
    if (sent !== undefined) { linkRtt = Math.round((performance.now() - sent) * 10) / 10; pingAt.delete(msg.id); $('link').textContent = `${Math.round(linkRtt)} ms`; }
  }
  else if (msg.t === 'state') { armed = msg.state === 'armed'; if (last) last.state = msg.state; if (msg.reason) say(`Disarmed: ${msg.reason}`); }
  else if (msg.t === 'refused') say(`Refused ${msg.cmd}: ${msg.reason}`);
  else if (msg.t === 'ended') { say(`Session ended: ${msg.reason}`); teardown(); }
  refresh();
}

function teardown() {
  hold.release(); down.clear(); held = null; armed = false;
  try { pc?.close(); } catch {}
  pc = ctl = cmd = null; linkRtt = null; pingAt.clear(); $('link').textContent = '–';
  if (!wantConnected) $('video').removeAttribute('src');  // while reconnecting the last frame stays
  phase('disconnected');
  scheduleReconnect();
}

async function connect(auto = false) {
  if (['connecting', 'connected'].includes(document.body.dataset.phase)) return;
  clearTimeout(retryTimer); retryTimer = null;
  phase('connecting'); say(auto ? 'Reconnecting…' : '');
  try {
    pc = new RTCPeerConnection({ iceServers: [] });
    ctl = pc.createDataChannel('ctl', { ordered: false, maxRetransmits: 0 });
    cmd = pc.createDataChannel('cmd');
    cmd.onmessage = onCmd;
    cmd.onclose = ctl.onclose = () => { if (pc) teardown(); };
    pc.onconnectionstatechange = () => { if (['failed', 'closed'].includes(pc?.connectionState)) teardown(); };
    await pc.setLocalDescription(await pc.createOffer());
    const res = await fetch('offer', { method: 'POST', headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ type: pc.localDescription.type, sdp: pc.localDescription.sdp }) });
    if (res.status === 401 || res.status === 403) { wantConnected = false; throw new Error('Not signed in'); }
    if (res.status === 409) throw new Error('Another operator is connected');
    if (!res.ok) throw new Error(`Relay refused (${res.status})`);
    await pc.setRemoteDescription(await res.json());
    await new Promise((ok, fail) => {
      const t = setTimeout(() => fail(new Error('Channels did not open')), 10000);
      const check = () => { if (ctl.readyState === 'open' && cmd.readyState === 'open') { clearTimeout(t); ok(); } };
      ctl.onopen = cmd.onopen = check; check();
    });
    if ($('video').getAttribute('src')) reloadVideo(); else { $('video').src = `video?${Date.now()}`; watchVideo($('video')); }
    wantConnected = true; retryN = 0;
    phase('connected');
    if (auto) say('Reconnected. Arm to drive.');
  } catch (error) {
    say(error.message); teardown();
  }
}

function vectorOf(button) {
  const [k, v] = button.dataset.v.split(':');
  return { [k]: Number(v) };
}

for (const button of document.querySelectorAll('.pad button')) {
  button.addEventListener('pointerdown', e => {
    if (document.body.dataset.phase !== 'connected') return;
    button.setPointerCapture?.(e.pointerId);
    down.add(e.pointerId);
    if (down.size === 1) { held = button; hold.press(vectorOf(button)); } else { held = null; hold.release(); }
  });
  const up = e => { down.delete(e.pointerId); held = null; hold.release(); };
  button.addEventListener('pointerup', up);
  button.addEventListener('pointercancel', up);
  button.addEventListener('lostpointercapture', up);
}
// Renew only while a tracked pointer is still down; a lost pointer lets the hold lapse.
setInterval(() => {
  if (down.size === 1 && held && hold.active) hold.press(vectorOf(held));
}, 100);
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState === 'hidden') { down.clear(); held = null; hold.hide(); }
  else if (wantConnected && document.body.dataset.phase === 'disconnected') { retryN = 0; scheduleReconnect(); }
});
window.addEventListener('blur', () => { down.clear(); held = null; hold.hide(); });

$('connect').addEventListener('click', connect);
$('arm').addEventListener('click', () => sendCmd({ t: 'arm' }));
$('stop').addEventListener('click', () => { hold.release(); sendCmd({ t: 'stop' }); });
$('mode-home').addEventListener('click', () => sendCmd({ t: 'mode', mode: 'home' }));
$('mode-car').addEventListener('click', () => sendCmd({ t: 'mode', mode: 'car' }));
setInterval(() => {  // also the relay's liveness signal
  const id = ++pingId;
  pingAt.set(id, performance.now());
  pingAt.delete(id - 20);  // lost pongs are not kept
  sendCmd(linkRtt === null ? { t: 'ping', id } : { t: 'ping', id, rtt: linkRtt });
}, 1000);
window.addEventListener('pagehide', () => { hold.release(); try { pc?.close(); } catch {} });
refresh();

fetch('whoami').then(r => r.ok ? r.json() : Promise.reject()).then(
  j => { $('user').textContent = j.login; },
  () => { $('user').textContent = 'not signed in'; });
