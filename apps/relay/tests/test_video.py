import asyncio
import time
import tracemalloc
import unittest

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from apps.relay.video import VideoStore, pull, stream_to

BOUNDARY = b"--frame"


def jpeg(n, size=64):
    return b"\xff\xd8" + n.to_bytes(4, "big") + b"x" * size + b"\xff\xd9"


def part(data):
    return BOUNDARY + b"\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n"


def clock():
    return int(time.monotonic() * 1000)


class Camera:
    """A fake camera board: each connection is served by `script(resp, connection_number)`."""
    def __init__(self, script):
        self.script, self.connections = script, 0
        app = web.Application()
        app.router.add_get("/stream", self.handle)
        self.server = TestServer(app)

    async def handle(self, request):
        self.connections += 1
        resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace;boundary=frame"})
        await resp.prepare(request)
        await self.script(resp, self.connections)
        return resp

    async def __aenter__(self):
        await self.server.start_server()
        self.url = str(self.server.make_url("/stream"))
        return self

    async def __aexit__(self, *a):
        await self.server.close()


class Puller:
    def __init__(self, url, store):
        self.frames, self.stop = [], asyncio.Event()
        self.task = asyncio.create_task(pull(url, store, clock, self.frames.append, self.stop))

    async def until(self, pred, timeout=5.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if pred():
                return True
            await asyncio.sleep(0.02)
        return pred()

    async def close(self):
        self.stop.set()
        self.task.cancel()
        await asyncio.gather(self.task, return_exceptions=True)


class PullTests(unittest.IsolatedAsyncioTestCase):
    async def test_parses_frames_and_calls_on_frame(self):
        async def script(resp, n):
            for i in range(5):
                await resp.write(part(jpeg(i)))
                await asyncio.sleep(0.01)
            await asyncio.sleep(10)
        async with Camera(script) as cam:
            store = VideoStore()
            p = Puller(cam.url, store)
            self.assertTrue(await p.until(lambda: len(p.frames) >= 5))
            self.assertEqual(store.latest[1], jpeg(4))
            await p.close()

    async def test_garbage_and_oversized_frames_dropped_memory_bounded(self):
        async def script(resp, n):
            await resp.write(b"not a header at all\r\n\xff\xfe garbage\r\n")
            await resp.write(BOUNDARY + b"\r\nContent-Length: 10485760\r\n\r\n")  # 10 MB frame
            for _ in range(160):
                await resp.write(b"\x00" * 65536)
            await resp.write(b"\r\n" + part(b"not a jpeg"))
            await resp.write(part(jpeg(7)))
            await asyncio.sleep(10)
        async with Camera(script) as cam:
            store = VideoStore(max_frame_bytes=262144)
            tracemalloc.start()
            p = Puller(cam.url, store)
            ok = await p.until(lambda: store.latest is not None and store.latest[1] == jpeg(7))
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            self.assertTrue(ok)
            self.assertGreaterEqual(store.dropped, 2)  # the oversized frame and the non-JPEG
            self.assertLess(peak, 3_000_000)
            await p.close()

    async def test_reconnects_within_5s_after_drop(self):
        async def script(resp, n):
            for i in range(3):
                await resp.write(part(jpeg(n * 10 + i)))
            if n == 1:
                return  # connection closes
            await asyncio.sleep(10)
        async with Camera(script) as cam:
            store = VideoStore()
            p = Puller(cam.url, store)
            self.assertTrue(await p.until(lambda: store.latest is not None and store.latest[1] == jpeg(22), timeout=5.0))
            self.assertEqual(cam.connections, 2)
            await p.close()


class PullSurvivalTests(unittest.IsolatedAsyncioTestCase):
    async def test_puller_survives_an_unexpected_error_and_reconnects(self):
        async def script(resp, n):
            await resp.write(part(jpeg(n)))
            await asyncio.sleep(10)
        calls = []

        def on_frame(_):
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("bug in a frame callback")

        async with Camera(script) as cam:
            store, stop = VideoStore(), asyncio.Event()
            task = asyncio.create_task(pull(cam.url, store, clock, on_frame, stop))
            end = time.monotonic() + 5
            while time.monotonic() < end and not (store.latest and store.latest[1] == jpeg(2)):
                await asyncio.sleep(0.02)
            alive = not task.done()
            stop.set(); task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            self.assertTrue(alive, "the puller task died")
            self.assertEqual(store.latest[1], jpeg(2))


class ServeTests(unittest.IsolatedAsyncioTestCase):
    async def serve(self, store):
        app = web.Application()
        app.router.add_get("/video", lambda r: stream_to(r, store, clock))
        server = TestServer(app)
        await server.start_server()
        return server

    async def test_slow_viewer_gets_latest_not_backlog(self):
        store = VideoStore()

        async def produce():
            for i in range(1, 101):
                store.put(jpeg(i, size=20000), clock())
                await asyncio.sleep(0.01)
        server = await self.serve(store)
        seen = []
        async with aiohttp.ClientSession() as s:
            task = asyncio.create_task(produce())
            async with s.get(server.make_url("/video")) as r:
                buf, end = b"", time.monotonic() + 15
                while time.monotonic() < end and (not seen or seen[-1] < 100):
                    buf += await r.content.read(16384)
                    await asyncio.sleep(0.05)  # a slow reader: about 330 KB/s against 2 MB/s produced
                    while b"\xff\xd8" in buf and b"\xff\xd9" in buf[buf.index(b"\xff\xd8"):]:
                        start = buf.index(b"\xff\xd8")
                        stop = buf.index(b"\xff\xd9", start + 6 + 20000) + 2
                        seen.append(int.from_bytes(buf[start + 2:start + 6], "big")); buf = buf[stop:]
            await task
        await server.close()
        self.assertEqual(seen[-1], 100)            # it caught up to the newest frame
        self.assertEqual(seen, sorted(set(seen)))  # in order, no repeats
        self.assertLess(len(seen), 60)             # and skipped frames instead of queuing all 100

    async def test_single_upstream_connection_for_two_viewers(self):
        async def script(resp, n):
            for i in range(200):
                await resp.write(part(jpeg(i)))
                await asyncio.sleep(0.02)
        async with Camera(script) as cam:
            store = VideoStore()
            p = Puller(cam.url, store)
            server = await self.serve(store)
            async with aiohttp.ClientSession() as s:
                async def view():
                    async with s.get(server.make_url("/video")) as r:
                        got = b""
                        while got.count(b"\xff\xd8") < 3:
                            got += await r.content.read(1024)
                await asyncio.gather(view(), view())
            self.assertEqual(cam.connections, 1)
            await server.close()
            await p.close()


if __name__ == "__main__":
    unittest.main()
