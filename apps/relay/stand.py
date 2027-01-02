"""Stand scenarios (task 7.2): break the control path on purpose and watch whether the wheels stop.

Car on a stand, wheels off the ground, camera on the wheels. Each scenario arms, drives at a low speed, pulls one
trigger, and reports how long the wheels kept moving (from the video) and what the relay said. Run on the host that
runs the relay (the `relay-kill` and `video-freeze` triggers use sudo there):

    python3 -m apps.relay.stand stop http://127.0.0.1:8080
    scenarios: release  stop  tab-close  relay-kill  video-freeze

Motion is judged like `observe pulse`: per-block frame difference against a quiet baseline.
"""
import argparse
import asyncio
import subprocess
import time

from apps.relay.observe import (Driver, Tap, decode_gray, motion_scores, onset_latency, release_latency, threshold,
                                watch, QUIET_MIN, SUSTAIN)

LIMITS = {"release": 1.0, "stop": 1.0, "tab-close": 1.0, "relay-kill": 1.5, "video-freeze": 1.5}


def verdict(motion_before, settle_s, limit_s):
    """(PASS|FAIL|INVALID, why). INVALID: no motion was seen before the trigger, so stopping proves nothing."""
    if not motion_before:
        return "INVALID", "no wheel motion seen before the trigger (light, aim, or the car did not move)"
    if settle_s is None:
        return "FAIL", "the wheels never settled in the video"
    ms = round(settle_s * 1000)
    if settle_s > limit_s:
        return "FAIL", f"settled after {ms} ms, limit {round(limit_s * 1000)} ms"
    return "PASS", f"settled {ms} ms after the trigger"


def _sh(cmd):
    subprocess.run(cmd, shell=True, check=True, capture_output=True, timeout=10)


def _freeze_rule(op):
    return f"sudo -n iptables -{op} OUTPUT -p tcp -d {CAMERA_IP} --dport 81 -m owner --uid-owner rovi-relay -j DROP"


CAMERA_IP = "192.168.1.103"


async def _trigger(name, d, args):
    """Pull the trigger; returns extra facts to print."""
    if name == "release":
        d.vec = (0.0, 0.0, 0.0)
    elif name == "stop":
        d.command(t="stop")
    elif name == "tab-close":
        d._tick.cancel(); d._ping.cancel()
        await d.pc.close()  # no STOP from the page: the relay has to notice the channels closing
    elif name == "relay-kill":
        _sh("sudo -n systemctl kill -s KILL rovi-relay")
    elif name == "video-freeze":
        _sh(_freeze_rule("I"))  # the relay's camera connection stalls; the page's own data channels stay up
    return {}


async def run(args):
    name, limit = args.name, LIMITS[args.name]
    tap, tap_direct, stop = Tap(), Tap(), asyncio.Event()
    watcher = asyncio.create_task(watch(args.base, tap, stop, {"Tailscale-User-Login": args.login}))
    d, direct, facts, t_trig, t_drive = Driver(args.base, args.login), None, {}, None, None
    try:
        await asyncio.sleep(2.0)
        t_quiet_end = time.monotonic()
        await d.connect()
        await asyncio.sleep(0.6)
        d.command(t="arm")
        if not await d.wait_state("armed"):
            raise SystemExit("not armed (video stale, or the car refused)")
        await asyncio.sleep(0.5)
        t_drive = time.monotonic(); d.vec = tuple(float(x) for x in args.vec.split(","))
        await asyncio.sleep(1.5)
        if name == "relay-kill":  # the relay's own video dies with it: queue a second camera connection to take over
            direct = asyncio.create_task(watch("http://" + CAMERA_IP + ":81", tap_direct, stop, {}, path="/stream"))
            await asyncio.sleep(1.0)
        t_trig = time.monotonic()
        await _trigger(name, d, args)
        if name == "video-freeze":
            end = time.monotonic() + args.after
            while time.monotonic() < end:
                hit = [t for t, m in d.notes if m.get("t") == "state" and m.get("state") == "disarmed"]
                if hit:
                    facts["relay disarmed"] = f"{(hit[0] - t_trig) * 1000:.0f} ms after the freeze ({[m for _, m in d.notes if m.get('t') == 'state'][-1]})"
                    break
                await asyncio.sleep(0.02)
            else:
                facts["relay disarmed"] = "never"
        else:
            await asyncio.sleep(args.after)
    finally:
        if name == "video-freeze":
            try:
                _sh(_freeze_rule("D"))
            except Exception:
                pass
        try:
            await d.close()
        except Exception:
            pass
        stop.set(); watcher.cancel()
        if direct:
            direct.cancel()
    await _report(args, name, limit, tap_direct if name == "relay-kill" else tap, tap, t_quiet_end, t_drive, t_trig, facts, d)


async def _report(args, name, limit, source, quiet_tap, t_quiet_end, t_drive, t_trig, facts, d):
    def series(t):
        frames = []
        for at, j in t.frames:
            try:
                frames.append((at, decode_gray(j)))
            except Exception:
                pass
        return list(zip([a for a, _ in frames], motion_scores([g for _, g in frames])))
    base = series(quiet_tap)
    quiet = [s for t, s in base[1:] if t < t_quiet_end]
    thr = threshold(quiet) if quiet else QUIET_MIN
    s = series(source)
    driving = [(t, x) for t, x in s if t_drive + 0.4 <= t < t_trig]
    moved = onset_latency(driving, t_drive + 0.4, thr) is not None
    settle = release_latency(s, t_trig, thr)
    result, why = verdict(moved, settle, limit)
    print(f"{name}: {result}: {why}")
    for k, v in facts.items():
        print(f"  {k}: {v}")
    states = [m for _, m in d.notes if m.get("t") in ("state", "ended", "refused")]
    print(f"  relay notes: {states[-4:]}")
    print(f"  video: {len(source.frames)} frames, threshold {thr:.2f}")
    if result == "FAIL" or result == "INVALID":
        raise SystemExit(1)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("name", choices=sorted(LIMITS))
    p.add_argument("base", help="relay URL, e.g. http://127.0.0.1:8080")
    p.add_argument("--login", default="todor@peychev.com")
    p.add_argument("--vec", default="0.4,0,0")
    p.add_argument("--after", type=float, default=3.0, help="seconds to watch after the trigger")
    asyncio.run(run(p.parse_args(argv)))


if __name__ == "__main__":
    main()
