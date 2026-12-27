"""Fake camera board for the integration test: MJPEG at ~15 fps on /stream. SIGSTOP it to stall video."""
import asyncio, sys
from aiohttp import web


async def stream(request):
    resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace;boundary=frame"})
    await resp.prepare(request)
    n = 0
    while True:
        n += 1
        data = b"\xff\xd8" + n.to_bytes(4, "big") + b"x" * 2000 + b"\xff\xd9"
        await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
        await asyncio.sleep(1 / 15)


app = web.Application()
app.router.add_get("/stream", stream)
web.run_app(app, host="127.0.0.1", port=int(sys.argv[1]), print=None)
