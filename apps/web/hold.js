// Hold-to-drive: sends the held vector every `every` ms while pressed. The hold lapses `expiry` ms
// after the last press()/renew, so a lost pointer cannot keep driving. release() and hide() send
// one zero setpoint and stop.
const ZERO = Object.freeze({ vx: 0, vy: 0, wz: 0 });

export function createHold({ send, now = () => performance.now(), every = 50, expiry = 250 }) {
  let vector = null, deadline = 0, timer = null;
  const stop = () => {
    if (timer !== null) { clearInterval(timer); timer = null; }
    if (vector !== null) { vector = null; send(ZERO); }
  };
  const tick = () => {
    if (vector === null) return;
    if (now() >= deadline) return stop();
    send(vector);
  };
  return {
    // Call again to renew the hold (the page does so while the pointer is still down).
    press(v) {
      vector = { ...ZERO, ...v }; deadline = now() + expiry;
      if (timer === null) { send(vector); timer = setInterval(tick, every); }
    },
    release: stop,
    hide: stop,
    get active() { return vector !== null; },
  };
}
