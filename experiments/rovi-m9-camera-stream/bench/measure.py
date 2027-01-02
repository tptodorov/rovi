#!/usr/bin/env python3
"""Measure camera-stream fps/throughput. usage: measure.py http|udp HOST [SECONDS=10]"""
import re, socket, struct, sys, time, urllib.request

mode, host = sys.argv[1], sys.argv[2]
secs = float(sys.argv[3]) if len(sys.argv) > 3 else 10

def report(name, frames, nbytes, t, gaps):
    gaps = sorted(gaps) or [0]
    print(f"{name}: {frames/t:.1f} fps, {nbytes/t/1024:.0f} KB/s, "
          f"{nbytes/max(frames,1)/1024:.1f} KB/frame, inter-frame p50 {gaps[len(gaps)//2]*1e3:.0f} ms "
          f"p95 {gaps[int(len(gaps)*.95)]*1e3:.0f} ms max {gaps[-1]*1e3:.0f} ms")

if mode == "http":
    r = urllib.request.urlopen(f"http://{host}:81/stream", timeout=5)
    buf, frames, nbytes, last, gaps, t0 = b"", 0, 0, None, [], time.time()
    while time.time() - t0 < secs:
        buf += r.read(4096)
        while True:
            m = re.search(rb"Content-Length: (\d+)\r\n\r\n", buf)
            if not m or len(buf) < m.end() + int(m.group(1)): break
            n = int(m.group(1)); buf = buf[m.end() + n:]
            now = time.time(); frames += 1; nbytes += n
            if last: gaps.append(now - last)
            last = now
    report("http", frames, nbytes, time.time() - t0, gaps)
else:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 22)
    s.settimeout(0.2); dest = (host, 7778)
    asm, done, lost_chunks, last, gaps, nbytes, t0, ka = {}, set(), 0, None, [], 0, time.time(), 0
    seen_ids, got_chunks = set(), 0
    while time.time() - t0 < secs:
        if time.time() - ka > 1: s.sendto(b"hi", dest); ka = time.time()
        try: p = s.recvfrom(2048)[0]
        except socket.timeout: continue
        if p[:2] != b"RC": continue
        fid, idx, cnt = struct.unpack("<IHH", p[2:10]); got_chunks += 1
        seen_ids.add(fid); d = asm.setdefault(fid, {}); d[idx] = p[12:]
        if len(d) == cnt:
            now = time.time(); done.add(fid); nbytes += sum(map(len, d.values()))
            if last: gaps.append(now - last)
            last = now; del asm[fid]
        for old in [k for k in asm if k < fid - 3]: del asm[old]
    t = time.time() - t0
    sent = max(seen_ids) - min(seen_ids) + 1 if seen_ids else 0
    report("udp", len(done), nbytes, t, gaps)
    print(f"udp: complete frames {len(done)} of {sent} ids spanned ({100*len(done)/max(sent,1):.0f}%), incomplete dropped {sent-len(done)}")
