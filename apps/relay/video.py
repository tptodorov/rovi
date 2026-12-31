"""MJPEG proxy: one upstream connection to the camera, the latest frame only, any number of viewers."""
import asyncio
import logging
import re
import socket

import aiohttp
from aiohttp import web

HEADER = re.compile(rb"^content-length:\s*(\d+)\s*$", re.I)
JPEG_START, JPEG_END = b"\xff\xd8", b"\xff\xd9"
LOG = logging.getLogger("video")


class VideoStore:
    """Holds only the newest frame; viewers that read slowly skip older frames."""

    def __init__(self, max_frame_bytes=262144):
        self.max_frame_bytes = max_frame_bytes
        self.latest = None   # (time_ms, jpeg)
        self.seq = 0
        self.dropped = 0
        self._event = asyncio.Event()

    def put(self, jpeg, now_ms):
        if len(jpeg) > self.max_frame_bytes or not (jpeg.startswith(JPEG_START) and jpeg.endswith(JPEG_END)):
            self.dropped += 1
            return False
        self.latest, self.seq = (now_ms, jpeg), self.seq + 1
        old, self._event = self._event, asyncio.Event()
        old.set()
        return True

    async def wait_newer(self, seq):
        while self.seq <= seq:
            await self._event.wait()
        return self.seq


async def _skip(content, n):
    while n > 0:
        chunk = await content.read(min(n, 65536))
        if not chunk:
            raise ConnectionError("upstream closed")
        n -= len(chunk)


async def _frames(content, store, clock, on_frame):
    """Read multipart parts by their Content-Length; never hold more than `max_frame_bytes`."""
    while True:
        line = await content.readline()
        if not line:
            return  # upstream closed
        m = HEADER.match(line.strip())
        if not m:
            continue
        n = int(m.group(1))
        while (await content.readline()).strip():  # the rest of this part's headers
            pass
        if n > store.max_frame_bytes:
            store.dropped += 1
            await _skip(content, n)
            continue
        data = await content.readexactly(n)
        if store.put(data, clock()):
            on_frame(clock())


async def pull(url, store, clock, on_frame, stop, retry_s=1.0):
    """Keep one upstream connection open, reconnecting after `retry_s` whenever it drops."""
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=3, sock_read=5)
    # System resolver (c-ares skips nss-mdns, so `.local` names fail) and IPv4 only: the camera has no IPv6
    async with aiohttp.ClientSession(timeout=timeout, connector=aiohttp.TCPConnector(family=socket.AF_INET, resolver=aiohttp.ThreadedResolver())) as session:
        failing = False
        while not stop.is_set():
            try:
                async with session.get(url) as resp:
                    await _frames(resp.content, store, clock, on_frame)
            except (aiohttp.ClientError, asyncio.TimeoutError, ConnectionError, ValueError, asyncio.IncompleteReadError) as exc:
                if not failing:  # once per outage, not once per retry
                    LOG.warning("camera stream failed: %s", exc)
                failing = True
            else:
                failing = False
            try:
                await asyncio.wait_for(stop.wait(), retry_s)
            except asyncio.TimeoutError:
                pass


async def stream_to(request, store, clock):
    """Serve `store` to one viewer as multipart/x-mixed-replace, always sending the newest frame."""
    resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace; boundary=frame",
                                       "Cache-Control": "no-store"})
    await resp.prepare(request)
    sock = request.transport.get_extra_info("socket") if request.transport else None
    if sock is not None:  # a slow viewer may lag by a few frames, not by the kernel's whole send buffer
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)
    seen = 0
    try:
        while True:
            seen = await store.wait_newer(seen)
            _, jpeg = store.latest
            await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpeg)).encode()
                             + b"\r\n\r\n" + jpeg + b"\r\n")
    except (ConnectionResetError, asyncio.CancelledError):
        pass
    return resp
