"""Observe the physical car through its camera: command-to-pixel latency and video health, end to end.

Drives the relay exactly like the page does (WebRTC `ctl` + `cmd` channels), watches the relay's `/video`, and
turns frame-to-frame change into motion onset and release times after each command. Use it with the car on a
stand (wheels off the ground): it sends short pulses at a low speed and always ends with STOP.

    nix-shell --run 'python3 -m apps.relay.observe pulse http://127.0.0.1:8080 --trials 8'
    nix-shell --run 'python3 -m apps.relay.observe frames http://127.0.0.1:8080'   # video only, no motors

`latency` means: command sent (this process) to the first received frame that shows motion. That includes the
relay, the car, the motor spin-up, the camera exposure and frame delivery, but not the browser's own decode.
"""
import argparse
import asyncio
import io
import json
import statistics
import sys
import time

QUIET_K = 6.0   # motion threshold: this many (scaled) median absolute deviations above the quiet median...
QUIET_MIN = 0.4  # ...and at least this far above it (grey levels), so a still scene has a sane threshold
SUSTAIN = 3      # motion is this many consecutive frames over the threshold; a lone glitch frame scores twice


GRID = (6, 8)  # rows, cols: motion is scored per block so a small moving part isn't diluted by the still scene


def motion_scores(frames):
    """Largest per-block mean absolute difference between each frame and the one before it (first scores 0)."""
    import numpy as np
    out, prev = [], None
    for f in frames:
        a = np.asarray(f, dtype=np.int16)
        if prev is None:
            out.append(0.0)
        else:
            d = np.abs(a - prev)
            r, c = GRID
            h, w = d.shape[0] // r * r, d.shape[1] // c * c
            blocks = d[:h, :w].reshape(r, h // r, c, w // c).mean(axis=(1, 3))
            out.append(float(blocks.max()))
        prev = a
    return out


def threshold(quiet):
    med = statistics.median(quiet)
    mad = 1.4826 * statistics.median(abs(x - med) for x in quiet)  # robust to the odd torn frame
    return med + max(QUIET_K * mad, QUIET_MIN)


def onset_latency(series, t_cmd, thr):
    """Seconds from the command to the first frame after it that shows motion; None if it never does."""
    after = [(t, s) for t, s in series if t >= t_cmd]
    for i in range(len(after) - SUSTAIN + 1):
        if all(s > thr for _, s in after[i:i + SUSTAIN]):
            return after[i][0] - t_cmd
    return None


def release_latency(series, t_stop, thr):
    """Seconds from the stop to the first of two consecutive quiet frames; None if it never settles."""
    after = [(t, s) for t, s in series if t >= t_stop]
    for (t1, s1), (_, s2) in zip(after, after[1:]):
        if s1 <= thr and s2 <= thr:
            return t1 - t_stop
    return None


def percentiles(values):
    v = sorted(x for x in values if x is not None)
    if not v:
        return "n/a"
    pick = lambda p: v[min(len(v) - 1, int(p * len(v)))]
    return f"n={len(v)} min={v[0]*1000:.0f} p50={pick(.5)*1000:.0f} p95={pick(.95)*1000:.0f} max={v[-1]*1000:.0f} ms"


def video_stats(times, duration):
    """Frame rate and frame-to-frame gaps (ms) of frames that arrived at `times` (seconds) over `duration`."""
    stats = {"fps": len(times) / duration}
    gaps = sorted((b - a) * 1000 for a, b in zip(times, times[1:]))
    if gaps:
        pick = lambda p: gaps[min(len(gaps) - 1, int(p * len(gaps)))]
        stats.update(gap_p50_ms=pick(.5), gap_p90_ms=pick(.9), gap_p99_ms=pick(.99), gap_max_ms=gaps[-1])
    return stats


class Tap:
    """A VideoStore stand-in that keeps every frame with its arrival time."""
    max_frame_bytes = 10_000_000

    def __init__(self):
        self.frames, self.dropped = [], 0

    def put(self, data, now):
        self.frames.append((time.monotonic(), data))
        return True


def decode_gray(jpeg, size=(160, 120)):
    import numpy as np
    from PIL import Image
    return np.asarray(Image.open(io.BytesIO(jpeg)).convert("L").resize(size))


async def watch(base, tap, stop, headers, path="/video"):
    import aiohttp
    from apps.relay.video import _frames
    async with aiohttp.ClientSession(headers=headers, timeout=aiohttp.ClientTimeout(total=None, sock_read=5)) as s:
        async with s.get(base + path) as r:
            await _frames(r.content, tap, lambda: int(time.monotonic() * 1000), lambda *_: None)


async def frames(args):
    """Watch `/video` for a while and report the frame rate, gaps and brightness. No motors, no session."""
    tap = Tap()
    task = asyncio.ensure_future(watch(args.base, tap, None, {"Tailscale-User-Login": args.login}))
    await asyncio.sleep(args.seconds)
    task.cancel()
    times = [t for t, _ in tap.frames]
    stats = video_stats(times, args.seconds)
    line = f"fps={stats['fps']:.1f}"
    if "gap_p50_ms" in stats:
        line += " gap p50={gap_p50_ms:.0f} p90={gap_p90_ms:.0f} p99={gap_p99_ms:.0f} max={gap_max_ms:.0f} ms".format(**stats)
    if tap.frames:
        line += f" size={len(tap.frames[-1][1]) / 1000:.1f} KB luma={decode_gray(tap.frames[-1][1]).mean():.0f}"
    print(line)


class Driver:
    """The page's side of the protocol: zero setpoints at 20 Hz, ARM, pulses, ping."""

    def __init__(self, base, login):
        self.base, self.login = base, login
        self.pc = self.ctl = self.cmd = None
        self.vec = (0.0, 0.0, 0.0)
        self.seq = 0
        self.notes = []  # (t, message) from the cmd channel
        self.pings = {}
        self.pongs = []

    async def connect(self):
        import aiohttp
        from aiortc import RTCPeerConnection, RTCSessionDescription
        self.pc = RTCPeerConnection()
        self.ctl = self.pc.createDataChannel("ctl", ordered=False, maxRetransmits=0)
        self.cmd = self.pc.createDataChannel("cmd")
        self.cmd.on("message", self._on_cmd)
        await self.pc.setLocalDescription(await self.pc.createOffer())
        async with aiohttp.ClientSession(headers={"Tailscale-User-Login": self.login}) as s:
            r = await s.post(self.base + "/offer", json={"sdp": self.pc.localDescription.sdp, "type": self.pc.localDescription.type})
            if r.status != 200:
                raise SystemExit(f"offer refused: {r.status} {await r.text()}")
            await self.pc.setRemoteDescription(RTCSessionDescription(**await r.json()))
        for _ in range(100):
            if self.ctl.readyState == "open" and self.cmd.readyState == "open":
                break
            await asyncio.sleep(0.05)
        else:
            raise SystemExit("data channels did not open")
        self._tick = asyncio.create_task(self._setpoints())
        self._ping = asyncio.create_task(self._pinger())

    def _on_cmd(self, raw):
        t, msg = time.monotonic(), json.loads(raw)
        if msg.get("t") == "pong" and msg.get("id") in self.pings:
            self.pongs.append(t - self.pings.pop(msg["id"]))
        else:
            self.notes.append((t, msg))

    async def _setpoints(self):
        while True:
            vx, vy, wz = self.vec
            if self.ctl.readyState == "open":
                self.ctl.send(json.dumps({"t": "sp", "seq": self.seq, "vx": vx, "vy": vy, "wz": wz}))
                self.seq += 1
            await asyncio.sleep(0.05)

    async def _pinger(self):
        i = 0
        while True:
            i += 1
            self.pings[i] = time.monotonic()
            self.cmd.send(json.dumps({"t": "ping", "id": i}))
            await asyncio.sleep(0.5)

    def command(self, **kw):
        self.cmd.send(json.dumps(kw))

    async def wait_state(self, state, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for _, m in self.notes:
                if m.get("t") == "state" and m.get("state") == state:
                    return True
                if m.get("t") == "refused":
                    raise SystemExit(f"refused: {m}")
            await asyncio.sleep(0.02)
        return False

    async def close(self):
        self.vec = (0.0, 0.0, 0.0)
        try:
            try:
                self.command(t="stop")
            except Exception:
                return  # the relay already ended the session (and stopped the car); nothing left to stop
            await asyncio.sleep(0.2)
        finally:
            self._tick.cancel()
            self._ping.cancel()
            await self.pc.close()


async def pulse(args):
    tap, stop = Tap(), asyncio.Event()
    headers = {"Tailscale-User-Login": args.login}
    watcher = asyncio.create_task(watch(args.base, tap, stop, headers))
    d = Driver(args.base, args.login)
    marks = []  # (t_cmd, t_stop)
    try:
        await asyncio.sleep(2.0)  # quiet baseline
        t_quiet_end = time.monotonic()
        await d.connect()
        await asyncio.sleep(0.6)  # ARM needs the setpoint stream running and fresh video
        d.command(t="arm")
        if not await d.wait_state("armed"):
            raise SystemExit("not armed (video stale, or the car refused)")
        await asyncio.sleep(1.0)
        vec = tuple(float(x) for x in args.vec.split(","))
        for _ in range(args.trials):
            await asyncio.sleep(args.gap)
            t_cmd = time.monotonic(); d.vec = vec
            await asyncio.sleep(args.hold)
            t_stop = time.monotonic(); d.vec = (0.0, 0.0, 0.0)
            marks.append((t_cmd, t_stop))
        await asyncio.sleep(args.gap)
    finally:
        await d.close()
        stop.set(); watcher.cancel()
    frames, grays, bad = [], [], 0
    for t, j in tap.frames:
        try:
            grays.append(decode_gray(j))
            frames.append((t, j))
        except Exception:  # a torn JPEG from the camera; skip it
            bad += 1
    if bad:
        print(f"skipped    {bad} undecodable frames")
    scores = motion_scores(grays)
    series = [(t, s) for (t, _), s in zip(frames, scores)]
    quiet = [s for t, s in series[1:] if t < t_quiet_end]
    thr = threshold(quiet) if quiet else QUIET_MIN
    on = [onset_latency(series, c, thr) for c, _ in marks]
    off = [release_latency(series, s, thr) for _, s in marks]
    gaps = [b[0] - a[0] for a, b in zip(frames, frames[1:])]
    dur = frames[-1][0] - frames[0][0] if len(frames) > 1 else 1
    print(f"video      {len(frames)/dur:.1f} fps  gap p50={statistics.median(gaps)*1000:.0f} ms  max={max(gaps)*1000:.0f} ms")
    print(f"threshold  {thr:.2f} (quiet mean {statistics.fmean(quiet) if quiet else 0:.2f})")
    print(f"cmd ping   {percentiles(d.pongs)}   (browser-side channel round trip)")
    print(f"onset      {percentiles(on)}   command -> first moving frame")
    print(f"release    {percentiles(off)}   stop -> first settled frame")
    for i, (a, b) in enumerate(zip(on, off), 1):
        print(f"  trial {i}: onset {'-' if a is None else f'{a*1000:.0f} ms'}  release {'-' if b is None else f'{b*1000:.0f} ms'}")
    if args.dump:
        import os
        os.makedirs(args.dump, exist_ok=True)
        for i, ((t, j), sc) in enumerate(zip(frames, scores)):
            with open(f"{args.dump}/{i:04d}_{t - frames[0][0]:.3f}_{sc:.1f}.jpg", "wb") as f:
                f.write(j)
        with open(f"{args.dump}/marks.txt", "w") as f:
            f.write("".join(f"cmd {c - frames[0][0]:.3f} stop {s - frames[0][0]:.3f}\n" for c, s in marks))
    if args.csv:
        with open(args.csv, "w") as f:
            f.write("t,score\n" + "".join(f"{t:.4f},{s:.3f}\n" for t, s in series))


def echo_probe(args):
    """UDP ECHO round trips to the car itself, disarmed: the control path's floor (claims the car, then BYE)."""
    import socket
    from apps.teleop.protocol import Session
    host, _, port = args.car.rpartition(":")
    addr = socket.getaddrinfo(host, int(port), socket.AF_INET, socket.SOCK_DGRAM)[0][4]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(1.0)
    ms = lambda: int(time.monotonic() * 1000)
    sess, rtts, lost = Session(), [], 0
    sock.sendto(sess.start(ms()), addr)
    while True:
        try:
            data, _ = sock.recvfrom(2048)
        except socket.timeout:
            raise SystemExit("no answer to HELLO")
        if (sess.receive(data, ms()) or ("",))[0] == "claimed":
            break
    try:
        for _ in range(args.count):
            t0 = time.perf_counter()
            sock.sendto(sess.echo(ms()), addr)
            try:
                while True:
                    data, _ = sock.recvfrom(2048)
                    ev = sess.receive(data, ms())
                    if ev and ev[0] == "echo":
                        rtts.append(time.perf_counter() - t0)
                        break
            except socket.timeout:
                lost += 1
            time.sleep(args.interval)
    finally:
        sock.sendto(sess.bye(), addr)
    print(f"echo {args.car} ({addr[0]}): {percentiles(rtts)}  lost={lost}/{args.count}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="what", required=True)
    q = sub.add_parser("pulse", help="drive short pulses and measure command-to-pixel latency (car on a stand)")
    q.add_argument("base", help="relay URL, e.g. http://127.0.0.1:8080")
    q.add_argument("--login", default="todor@peychev.com")
    q.add_argument("--vec", default="0.4,0,0", help="vx,vy,wz of each pulse (fractions; the relay scales them)")
    q.add_argument("--trials", type=int, default=6)
    q.add_argument("--hold", type=float, default=0.8, help="seconds of each pulse")
    q.add_argument("--gap", type=float, default=1.5, help="seconds between pulses")
    q.add_argument("--csv", help="write the motion series here")
    q.add_argument("--dump", help="save every frame (name: index_time_score.jpg) and marks.txt here")
    f = sub.add_parser("frames", help="video health: frame rate, gaps and brightness of /video (no motors)")
    f.add_argument("base", help="relay URL, e.g. http://127.0.0.1:8080")
    f.add_argument("--login", default="todor@peychev.com")
    f.add_argument("--seconds", type=float, default=8)
    e = sub.add_parser("echo", help="UDP echo round trips to the car, disarmed")
    e.add_argument("car", help="host:port, e.g. rovi-car.local:7777")
    e.add_argument("--count", type=int, default=200)
    e.add_argument("--interval", type=float, default=0.02)
    args = p.parse_args(argv)
    if args.what == "echo":
        echo_probe(args)
    elif args.what == "frames":
        asyncio.run(frames(args))
    else:
        asyncio.run(pulse(args))


if __name__ == "__main__":
    main()
