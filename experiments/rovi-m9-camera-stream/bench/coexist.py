#!/usr/bin/env python3
"""Control-rate UDP echo against the board, optionally with video running. usage: coexist.py HOST [SECONDS=20] [RATE_HZ=50] [--video http|udp]
Reports loss, RTT percentiles, and worst gap between replies (how long control would have been blind)."""
import socket, struct, subprocess, sys, threading, time, urllib.request
host = sys.argv[1]; secs = float(sys.argv[2]) if len(sys.argv) > 2 and not sys.argv[2].startswith("-") else 20
rate = float(sys.argv[3]) if len(sys.argv) > 3 and not sys.argv[3].startswith("-") else 50
video = sys.argv[sys.argv.index("--video") + 1] if "--video" in sys.argv else None
stop = threading.Event(); vbytes = [0]
def vid_http():
    try:
        r = urllib.request.urlopen(f"http://{host}:81/stream", timeout=5)
        while not stop.is_set(): vbytes[0] += len(r.read(8192))
    except Exception as e: print("video err", e)
def vid_udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.2)
    while not stop.is_set():
        s.sendto(b"hi", (host, 7778))
        t = time.time()
        while time.time() - t < 1 and not stop.is_set():
            try: vbytes[0] += len(s.recvfrom(2048)[0])
            except socket.timeout: pass
if video: threading.Thread(target=vid_http if video == "http" else vid_udp, daemon=True).start(); time.sleep(2)
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.001)
rtt, sent, got, replies, seen = {}, 0, 0, [], set()
t0 = time.time(); nxt = t0
while time.time() - t0 < secs:
    now = time.time()
    if now >= nxt:
        s.sendto(struct.pack("<Id", sent, now), (host, 7777)); sent += 1; nxt += 1 / rate
    try:
        d = s.recvfrom(64)[0]; q, ts = struct.unpack("<Id", d[:12])
        if q not in seen: seen.add(q); got += 1; rtt[q] = (time.time() - ts) * 1e3; replies.append(time.time())
    except socket.timeout: pass
stop.set(); time.sleep(0.3)
v = sorted(rtt.values()) or [0]
gaps = [b - a for a, b in zip(replies, replies[1:])] or [0]
vk = vbytes[0] / secs / 1024
print(f"video={video or 'off'} rate={rate:.0f} Hz: sent {sent} got {got} loss {100*(sent-got)/sent:.1f}%  "
      f"RTT p50 {v[len(v)//2]:.0f} p95 {v[int(len(v)*.95)]:.0f} p99 {v[int(len(v)*.99)]:.0f} max {v[-1]:.0f} ms  worst reply gap {max(gaps)*1e3:.0f} ms  video rx {vk:.0f} KB/s")
