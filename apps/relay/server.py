"""The relay's web app: access check, WebRTC signalling and data channels, video, page assets."""
import asyncio
import hashlib
import ipaddress
import json
import logging
import pathlib
import re
import time
from dataclasses import dataclass, field

from aiohttp import web
from aiortc import RTCConfiguration, RTCPeerConnection, RTCSessionDescription

from apps.relay.video import pull, stream_to
from apps.teleop.protocol import LinkError

LOG = logging.getLogger("relay")
LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost")
TAILNET_NETS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
TICK_S = 0.05
STATUS_EVERY_MS = 1000
STATIC = pathlib.Path(__file__).resolve().parents[1] / "web"


PAGE_FILES = ("app.js", "hold.js", "style.css")


def _is_tailnet(host):
    try:
        return any(ipaddress.ip_address(host) in net for net in TAILNET_NETS)
    except ValueError:
        return False


def _is_loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def identify(remote, headers, whois):
    """The Tailscale login of a request. From loopback it is the header a local `tailscale serve` adds;
    from anywhere else it is whatever Tailscale says owns the (WireGuard-authenticated) source address,
    and the header is ignored."""
    if _is_loopback(remote):
        return headers.get("Tailscale-User-Login")
    return await whois(remote)


async def tailscale_whois(ip):
    """Login name for a tailnet address via the local tailscale CLI, or None."""
    try:
        proc = await asyncio.create_subprocess_exec("tailscale", "whois", "--json", ip,
                                                    stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), 3)
        return json.loads(out)["UserProfile"]["LoginName"] if proc.returncode == 0 else None
    except (OSError, asyncio.TimeoutError, ValueError, KeyError, TypeError):
        return None


@dataclass(frozen=True)
class Config:
    allow: frozenset
    car: tuple
    camera_url: str
    fraction: float = 0.5
    host: str = "127.0.0.1"  # one address, or several separated by commas (e.g. a tailnet IPv4 and IPv6)
    port: int = 8080
    static_dir: pathlib.Path = field(default=STATIC)
    open_ms: int = 10000  # an offer whose channels never open frees the session slot after this
    silence_ms: int = 3000  # a page that says nothing (no setpoint, no ping) this long is gone

    @classmethod
    def from_env(cls, env):
        allow = frozenset(x.strip() for x in env.get("ROVI_RELAY_ALLOW", "").split(",") if x.strip())
        if not allow:
            raise ValueError("ROVI_RELAY_ALLOW must list at least one Tailscale login")
        host, _, port = env["ROVI_CAR"].rpartition(":")
        return cls(allow=allow, car=(host, int(port)), camera_url=env.get("ROVI_CAMERA", ""),
                   fraction=float(env.get("ROVI_RELAY_FRACTION", "0.5")), port=int(env.get("ROVI_RELAY_PORT", "8080")),
                   host=env.get("ROVI_RELAY_HOST", "127.0.0.1"))

    @property
    def hosts(self):
        return tuple(h.strip() for h in self.host.split(",") if h.strip()) or ("127.0.0.1",)

    def __post_init__(self):
        # Loopback (behind `tailscale serve`) or the node's own tailnet address; never a LAN or wildcard one.
        for host in self.hosts:
            if host not in LOCAL_HOSTS and not _is_tailnet(host):
                raise ValueError(f"the relay must listen on localhost or a tailnet address, not {host!r}")


class WebSession:
    def __init__(self, pc):
        self.pc, self.ctl, self.cmd, self.opened, self.heard = pc, None, None, False, 0
        self.link_rtt_ms = None  # browser-measured ping round trip, as the page last reported it
        self.created = time.monotonic_ns() // 1_000_000


class Relay:
    def __init__(self, cfg, machine, car, store, clock):
        self.cfg, self.machine, self.car, self.store, self.clock = cfg, machine, car, store, clock
        self.session = None
        self._status_at = 0

    # --- session ---
    def attach(self, sess, ch):
        if ch.label == "ctl":
            if ch.ordered or ch.maxRetransmits != 0:
                asyncio.ensure_future(self.end(sess, "bad-channel"))
                return
            sess.ctl = ch
            ch.on("message", lambda m: self.on_ctl(sess, m))
        elif ch.label == "cmd":
            if not ch.ordered or ch.maxRetransmits is not None or ch.maxPacketLifeTime is not None:
                asyncio.ensure_future(self.end(sess, "bad-channel"))
                return
            sess.cmd = ch
            ch.on("message", lambda m: self.on_cmd(sess, m))
        else:
            return
        ch.on("close", lambda: asyncio.ensure_future(self.end(sess, "channel-closed")))
        ch.on("open", lambda: self.maybe_open(sess))
        self.maybe_open(sess)

    def maybe_open(self, sess):
        if (self.session is sess and not sess.opened and sess.ctl and sess.cmd
                and sess.ctl.readyState == "open" and sess.cmd.readyState == "open"):
            sess.opened = True
            now = self.clock()
            sess.heard = now
            self.machine.on_open(now)
            self.car.claim(now)

    async def end(self, sess, reason="closed"):
        if self.session is not sess:
            return
        self.session = None
        if sess.opened:
            self.car.cleanup(self.clock())  # zero, STOP, BYE
        LOG.info("session ended: %s", reason)
        await sess.pc.close()

    # --- messages ---
    def send(self, sess, obj):
        if sess and sess.cmd is not None and sess.cmd.readyState == "open":
            sess.cmd.send(json.dumps(obj))

    def on_ctl(self, sess, raw):
        if self.session is not sess or not sess.opened:
            return
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            msg = None
        sess.heard = self.clock()
        try:
            self.car.apply(sess.heard, self.machine.on_setpoint(sess.heard, msg))
        except LinkError:
            pass  # the ticker sees the dead link and ends the session

    def on_cmd(self, sess, raw):
        if self.session is not sess or not sess.opened:
            return  # control needs both channels open
        sess.heard = self.clock()
        try:
            msg = json.loads(raw)
        except (TypeError, ValueError):
            return
        if not isinstance(msg, dict):
            return
        now = self.clock()
        if msg.get("t") == "ping":
            rtt = msg.get("rtt")
            if isinstance(rtt, (int, float)) and not isinstance(rtt, bool) and 0 <= rtt < 60000:
                sess.link_rtt_ms = rtt
            self.send(sess, {"t": "pong", "id": msg.get("id")})
            return
        for note in self.car.apply(now, self.machine.on_command(now, msg)):
            self.send(sess, note)

    def status(self):
        now = self.clock()
        car = self.car.status
        return {"t": "status", "state": self.machine.state, "rtt_ms": self.car.rtt_ms, "rejected": self.machine.rejected,
                "video_age_ms": None if self.store.latest is None else now - self.store.latest[0],
                "car": None if car is None else {"state": car.state, "reason": car.reason, "error": car.error},
                "link_rtt_ms": self.session.link_rtt_ms if self.session else None,
                "path": None}

    async def ticker(self):
        while True:
            await asyncio.sleep(TICK_S)
            try:
                now = self.clock()
                notes = self.car.step(now)
                sess = self.session
                for note in notes:
                    self.send(sess, note)
                if sess and not sess.opened and time.monotonic_ns() // 1_000_000 - sess.created > self.cfg.open_ms:
                    await self.end(sess, "never-opened")
                elif sess and sess.opened and now - sess.heard > self.cfg.silence_ms:
                    await self.end(sess, "silent")
                elif sess and any(n.get("t") == "ended" for n in notes):
                    await self.end(sess, "car-lost")
                elif sess and sess.opened and now - self._status_at >= STATUS_EVERY_MS:
                    self._status_at = now
                    self.send(sess, self.status())
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("tick failed")


def _page(path):
    """A page file that browsers revalidate on each load (Nix store files are dated 1970, so they would
    otherwise be cached heuristically and an update never seen)."""
    return web.FileResponse(path, headers={"Cache-Control": "no-cache"})


def make_app(cfg, machine, car, store, clock, whois=tailscale_whois):
    relay = Relay(cfg, machine, car, store, clock)

    @web.middleware
    async def access(request, handler):
        login = await identify(request.remote, request.headers, whois)
        if login not in cfg.allow:
            return web.json_response({"error": "forbidden"}, status=403)
        request["login"] = login
        return await handler(request)

    async def offer(request):
        try:
            body = await request.json()
        except ValueError:
            return web.json_response({"error": "bad offer"}, status=400)
        if relay.session is not None:  # check and claim with no await between
            return web.json_response({"error": "busy"}, status=409)
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        sess = relay.session = WebSession(pc)
        await relay.car.refresh()
        pc.on("datachannel", lambda ch: relay.attach(sess, ch))

        @pc.on("connectionstatechange")
        async def _():
            if pc.connectionState in ("failed", "closed"):
                await relay.end(sess, pc.connectionState)
        try:
            await pc.setRemoteDescription(RTCSessionDescription(sdp=body["sdp"], type=body["type"]))
            await pc.setLocalDescription(await pc.createAnswer())
        except Exception:
            LOG.exception("offer failed")
            await relay.end(sess, "bad-offer")
            return web.json_response({"error": "bad offer"}, status=400)
        return web.json_response({"sdp": pc.localDescription.sdp, "type": pc.localDescription.type})

    async def index(request):
        page = cfg.static_dir / "index.html"
        if not page.exists():
            return web.Response(status=404)
        digest = hashlib.sha256()
        for name in PAGE_FILES:
            f = cfg.static_dir / name
            digest.update(f.read_bytes() if f.exists() else b"")
        html = re.sub(r"\?v=\w+", "?v=" + digest.hexdigest()[:10], page.read_text())
        return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-cache"})

    async def whoami(request):
        return web.json_response({"login": request["login"]})

    async def video(request):
        return await stream_to(request, store, clock)

    async def status(request):
        return web.json_response(relay.status())

    async def start(app):
        app["ticker"] = asyncio.create_task(relay.ticker())
        app["stop"] = asyncio.Event()
        if cfg.camera_url:
            app["puller"] = asyncio.create_task(pull(cfg.camera_url, store, clock, machine.on_video, app["stop"]))

    async def stop(app):
        app["stop"].set()
        for name in ("ticker", "puller"):
            if name in app:
                app[name].cancel()
                await asyncio.gather(app[name], return_exceptions=True)
        if relay.session:
            await relay.end(relay.session, "shutdown")

    app = web.Application(middlewares=[access])
    app["relay"] = relay
    app.router.add_get("/", index)
    app.router.add_get("/status", status)
    app.router.add_get("/whoami", whoami)
    app.router.add_get("/video", video)
    app.router.add_post("/offer", offer)
    for name in PAGE_FILES:  # only the page's own files; tests and node_modules stay unpublished
        app.router.add_get("/" + name, lambda request, name=name: _page(cfg.static_dir / name))
    app.on_startup.append(start)
    app.on_cleanup.append(stop)
    return app
