"""Fake camera board for the integration test: MJPEG at ~15 fps on /stream. SIGSTOP it to stall video."""
import asyncio, io, sys, time
from aiohttp import web


def frame(n):
    """A real JPEG (moving box and counter) when Pillow is available, else a placeholder."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return b"\xff\xd8" + n.to_bytes(4, "big") + b"x" * 2000 + b"\xff\xd9"
    img = Image.new("RGB", (640, 480), (24, 52, 44))
    d = ImageDraw.Draw(img)
    x = 40 + (n * 8) % 520
    d.rectangle((x, 180, x + 80, 260), fill=(240, 160, 40))
    d.text((20, 20), f"fake camera  frame {n}  {time.strftime('%H:%M:%S')}", fill=(255, 255, 255))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=70)
    return out.getvalue()


async def stream(request):
    resp = web.StreamResponse(headers={"Content-Type": "multipart/x-mixed-replace;boundary=frame"})
    await resp.prepare(request)
    n = 0
    while True:
        n += 1
        data = frame(n)
        await resp.write(b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
        await asyncio.sleep(1 / 15)


app = web.Application()
app.router.add_get("/stream", stream)
web.run_app(app, host="127.0.0.1", port=int(sys.argv[1]), print=None)
