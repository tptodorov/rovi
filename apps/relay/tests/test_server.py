import asyncio
import dataclasses
import pathlib
import json
import time
import unittest

import aiohttp
import rovi_protocol as rp
from aiohttp.test_utils import TestServer
from aiortc import RTCPeerConnection, RTCSessionDescription

from apps.relay.car import CarLink
from apps.relay.machine import Machine
from apps.relay.server import Config, identify, make_app
from apps.relay.video import VideoStore
from apps.teleop.protocol import ACK, ARM, BYE, ECHO, HELLO, SETPOINT, STATUS, STOP, frame, parse
from apps.teleop.tests.test_protocol import CAPS

PEER = ("192.168.1.50", 7777)


def clock():
    return int(time.monotonic() * 1000)


class FakeCarSock:
    """A car that claims, arms, stops and echoes as the real one does."""
    def __init__(self):
        self.sent, self.inbox = [], []

    def sendto(self, data, peer):
        kind, session, seq, payload = f = parse(data)
        self.sent.append(f)
        reply = {HELLO: lambda: frame(ACK, 42, seq, CAPS), ECHO: lambda: frame(ECHO, 42, seq, payload),
                 ARM: lambda: frame(STATUS, 42, seq, b"\x02\x00\x00"), STOP: lambda: frame(STATUS, 42, seq, b"\x03\x01\x00")}.get(kind)
        if reply:
            self.inbox.append(reply())

    def recvfrom(self, n):
        if not self.inbox:
            raise BlockingIOError
        return self.inbox.pop(0), PEER

    def kinds(self):
        return [f[0] for f in self.sent]


async def until(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        await asyncio.sleep(0.02)
    return pred()


class Client:
    def __init__(self, server, login="me"):
        self.server, self.login, self.pc, self.msgs, self.chans, self.status = server, login, RTCPeerConnection(), [], {}, None

    async def connect(self, channels=("ctl", "cmd"), ctl_opts=None):
        if "ctl" in channels:
            self.chans["ctl"] = self.pc.createDataChannel("ctl", **(ctl_opts or {"ordered": False, "maxRetransmits": 0}))
        if "cmd" in channels:
            self.chans["cmd"] = self.pc.createDataChannel("cmd")
            self.chans["cmd"].on("message", lambda m: self.msgs.append(json.loads(m)))
        await self.pc.setLocalDescription(await self.pc.createOffer())
        async with aiohttp.ClientSession(headers={"Tailscale-User-Login": self.login}) as s:
            r = await s.post(self.server.make_url("/offer"), json={"sdp": self.pc.localDescription.sdp, "type": self.pc.localDescription.type})
            self.status = r.status
            if r.status != 200:
                return self
            await self.pc.setRemoteDescription(RTCSessionDescription(**await r.json()))
        await until(lambda: all(c.readyState == "open" for c in self.chans.values()))
        return self

    def send_ctl(self, **kw):
        self.chans["ctl"].send(json.dumps({"t": "sp", **kw}))

    def send_cmd(self, **kw):
        self.chans["cmd"].send(json.dumps(kw))

    async def close(self):
        await self.pc.close()


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sock, self.machine, self.store = FakeCarSock(), Machine(), VideoStore()
        self.link = CarLink(PEER, self.machine, self.sock, lambda *_: None)
        self.cfg = Config(allow=frozenset({"me"}), car=PEER, camera_url="", silence_ms=60000)  # test clients never ping
        self.app = make_app(self.cfg, self.machine, self.link, self.store, clock)
        self.server = TestServer(self.app)
        await self.server.start_server()
        self.relay = self.app["relay"]
        self.clients = []
        self.feed = asyncio.create_task(self.feed_video())

    async def feed_video(self):
        while True:
            self.machine.on_video(clock())
            await asyncio.sleep(0.1)

    async def asyncTearDown(self):
        self.feed.cancel()
        for c in self.clients:
            await c.close()
        await self.server.close()

    async def client(self, login="me", **kw):
        c = Client(self.server, login)
        self.clients.append(c)
        return await c.connect(**kw)

    async def armed_client(self):
        c = await self.client()
        self.assertTrue(await until(lambda: self.machine.caps is not None), "claim")
        await asyncio.sleep(0.15)
        c.send_cmd(t="arm")
        self.assertTrue(await until(lambda: self.machine.state == "armed"), "arm")
        return c

    # --- access ---
    async def test_refused_without_allowed_login(self):
        async with aiohttp.ClientSession() as s:
            for headers in ({}, {"Tailscale-User-Login": "someone-else"}):
                for method, path in (("get", "/"), ("get", "/status"), ("get", "/video"), ("post", "/offer")):
                    r = await getattr(s, method)(self.server.make_url(path), headers=headers)
                    self.assertEqual(r.status, 403, (headers, path))
            r = await s.get(self.server.make_url("/status"), headers={"Tailscale-User-Login": "me"})
            self.assertEqual(r.status, 200)
        self.assertEqual(self.sock.sent, [])  # no claim was ever sent

    async def test_other_login_cannot_start_a_session(self):
        c = await self.client(login="intruder")
        self.assertEqual(c.status, 403)
        self.assertEqual(self.sock.sent, [])

    async def test_page_is_revalidated_on_every_load(self):
        # Nix store files are dated 1970, which browsers heuristically cache forever.
        async with aiohttp.ClientSession() as s:
            for path in ("/", "/app.js", "/hold.js", "/style.css"):
                r = await s.get(self.server.make_url(path), headers={"Tailscale-User-Login": "me"})
                self.assertEqual(r.headers.get("Cache-Control"), "no-cache", path)

    async def test_asset_urls_are_versioned_by_content(self):
        import re, shutil, tempfile
        from dataclasses import replace
        async def versions(cfg):
            app = make_app(cfg, Machine(), self.link, VideoStore(), clock)
            srv = TestServer(app)
            await srv.start_server()
            try:
                async with aiohttp.ClientSession() as s:
                    r = await s.get(srv.make_url("/"), headers={"Tailscale-User-Login": "me"})
                    return re.findall(r'(?:app\.js|style\.css)\?v=(\w+)', await r.text())
            finally:
                await srv.close()
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            for f in self.cfg.static_dir.iterdir():
                if f.is_file():
                    shutil.copy(f, d / f.name)
            cfg = replace(self.cfg, static_dir=d)
            before = await versions(cfg)
            self.assertEqual(len(before), 2)
            self.assertEqual(len(set(before)), 1)
            (d / "app.js").write_text((d / "app.js").read_text() + "\n// changed\n")
            after = await versions(cfg)
            self.assertNotEqual(before, after)

    async def test_whoami_returns_the_login_the_relay_authorised(self):
        async with aiohttp.ClientSession() as s:
            r = await s.get(self.server.make_url("/whoami"), headers={"Tailscale-User-Login": "me"})
            self.assertEqual(await r.json(), {"login": "me"})
            r = await s.get(self.server.make_url("/whoami"), headers={"Tailscale-User-Login": "intruder"})
            self.assertEqual(r.status, 403)

    async def test_page_assets_are_served_where_the_page_links_them(self):
        page_dir = pathlib.Path(__file__).resolve().parents[2] / "web"
        async with aiohttp.ClientSession() as s:
            for name in ("app.js", "hold.js", "style.css"):
                r = await s.get(self.server.make_url("/" + name), headers={"Tailscale-User-Login": "me"})
                self.assertEqual(r.status, 200, name)
                self.assertEqual(await r.read(), (page_dir / name).read_bytes(), name)
            r = await s.get(self.server.make_url("/tests/server.mjs"), headers={"Tailscale-User-Login": "me"})
            self.assertEqual(r.status, 404)  # tests and node_modules are not published

    async def test_identity_from_header_only_on_loopback(self):
        async def whois(ip):
            return {"100.64.0.9": "real@x"}.get(ip)
        self.assertEqual(await identify("127.0.0.1", {"Tailscale-User-Login": "me"}, whois), "me")
        # A tailnet peer cannot choose its own identity with a header.
        self.assertEqual(await identify("100.64.0.9", {"Tailscale-User-Login": "me"}, whois), "real@x")
        self.assertIsNone(await identify("100.64.0.7", {"Tailscale-User-Login": "me"}, whois))
        self.assertIsNone(await identify("192.168.1.5", {}, whois))

    def test_config_host_from_env(self):
        env = {"ROVI_RELAY_ALLOW": "me", "ROVI_CAR": "1.2.3.4:7777", "ROVI_RELAY_HOST": "100.101.122.115"}
        self.assertEqual(Config.from_env(env).host, "100.101.122.115")
        with self.assertRaises(ValueError):
            Config.from_env({**env, "ROVI_RELAY_HOST": "0.0.0.0"})

    def test_config_binds_several_tailnet_addresses(self):
        env = {"ROVI_RELAY_ALLOW": "me", "ROVI_CAR": "1.2.3.4:7777",
               "ROVI_RELAY_HOST": "100.101.122.115, fd7a:115c:a1e0::229:7a74"}
        self.assertEqual(Config.from_env(env).hosts, ("100.101.122.115", "fd7a:115c:a1e0::229:7a74"))
        self.assertEqual(Config(allow=frozenset({"me"}), car=PEER, camera_url="").hosts, ("127.0.0.1",))
        # One bad address refuses the whole list.
        with self.assertRaises(ValueError):
            Config.from_env({**env, "ROVI_RELAY_HOST": "100.101.122.115,192.168.1.165"})

    def test_config_allows_loopback_or_tailnet_address_only(self):
        for host in ("127.0.0.1", "100.101.122.115", "fd7a:115c:a1e0::1"):
            Config(allow=frozenset({"me"}), car=PEER, camera_url="", host=host)
        for host in ("0.0.0.0", "192.168.1.165", "::", "example.com"):
            with self.assertRaises(ValueError, msg=host):
                Config(allow=frozenset({"me"}), car=PEER, camera_url="", host=host)

    def test_config_refuses_non_localhost_bind(self):
        with self.assertRaises(ValueError):
            Config(allow=frozenset({"me"}), car=PEER, camera_url="", host="0.0.0.0")
        Config(allow=frozenset({"me"}), car=PEER, camera_url="", host="127.0.0.1")

    def test_config_from_env(self):
        cfg = Config.from_env({"ROVI_RELAY_ALLOW": "a@x, b@y", "ROVI_CAR": "192.168.1.50:7777",
                               "ROVI_CAMERA": "http://cam:81/stream", "ROVI_RELAY_FRACTION": "0.3", "ROVI_RELAY_PORT": "9000"})
        self.assertEqual((cfg.allow, cfg.car, cfg.camera_url, cfg.fraction, cfg.port),
                         (frozenset({"a@x", "b@y"}), ("192.168.1.50", 7777), "http://cam:81/stream", 0.3, 9000))

    def test_config_from_env_refuses_an_empty_allow_list(self):
        with self.assertRaises(ValueError):
            Config.from_env({"ROVI_CAR": "192.168.1.50:7777"})
        with self.assertRaises(ValueError):
            Config.from_env({"ROVI_RELAY_ALLOW": " , ", "ROVI_CAR": "192.168.1.50:7777"})

    # --- session and channels ---
    async def test_second_offer_busy(self):
        await self.client()
        second = await self.client()
        self.assertEqual(second.status, 409)

    async def test_non_json_offer_is_a_400_and_frees_the_slot(self):
        async with aiohttp.ClientSession(headers={"Tailscale-User-Login": "me"}) as s:
            r = await s.post(self.server.make_url("/offer"), data=b"not json")
            self.assertEqual(r.status, 400)
        self.assertIsNone(self.relay.session)

    async def test_simultaneous_offers_admit_exactly_one(self):
        a, b = Client(self.server), Client(self.server)
        self.clients += [a, b]
        await asyncio.gather(a.connect(), b.connect())
        self.assertEqual(sorted([a.status, b.status]), [200, 409])

    async def test_offer_re_resolves_the_car_name(self):
        async def resolver():
            return ("192.168.1.77", 7777)
        self.link.resolver = resolver
        await self.client()
        self.assertEqual(self.link.peer, ("192.168.1.77", 7777))

    async def test_failed_resolution_keeps_the_last_known_car_address(self):
        async def resolver():
            raise OSError("no such host")
        self.link.resolver = resolver
        c = await self.client()
        self.assertEqual(c.status, 200)
        self.assertEqual(self.link.peer, PEER)

    async def test_an_armed_setpoint_reaches_the_car_on_arrival_not_on_the_next_tick(self):
        await self.armed_client()
        before = len(self.sock.sent)
        self.relay.on_ctl(self.relay.session, json.dumps({"t": "sp", "seq": 1000, "vx": 1.0, "vy": 0.0, "wz": 0.0}))
        new = [f for f in self.sock.sent[before:] if f[0] == SETPOINT]  # no await: a tick cannot have run
        self.assertEqual(len(new), 1)
        self.assertGreater(rp.setpoint_decode(new[0][3])["vx"], 0)

    async def test_a_disarmed_setpoint_is_not_forwarded(self):
        c = await self.client()
        self.assertTrue(await until(lambda: self.machine.caps is not None), "claim")
        await asyncio.sleep(0.15)
        before = len(self.sock.sent)
        self.relay.on_ctl(self.relay.session, json.dumps({"t": "sp", "seq": 1000, "vx": 1.0, "vy": 0.0, "wz": 0.0}))
        self.assertEqual([f for f in self.sock.sent[before:] if f[0] == SETPOINT], [])

    async def test_ctl_channel_is_unordered_no_retransmit_and_cmd_reliable(self):
        await self.client()
        sess = self.relay.session
        self.assertFalse(sess.ctl.ordered)
        self.assertEqual(sess.ctl.maxRetransmits, 0)
        self.assertTrue(sess.cmd.ordered)
        self.assertIsNone(sess.cmd.maxRetransmits)

    async def test_reliable_ctl_channel_is_refused(self):
        await self.client(ctl_opts={"ordered": True})
        self.assertTrue(await until(lambda: self.relay.session is None))
        self.assertNotIn(HELLO, self.sock.kinds())

    async def test_cmd_without_open_ctl_cannot_arm(self):
        c = await self.client(channels=("cmd",))
        c.send_cmd(t="arm")
        await asyncio.sleep(0.4)
        self.assertNotIn(ARM, self.sock.kinds())
        self.assertNotIn(HELLO, self.sock.kinds())

    # --- driving ---
    async def test_setpoint_over_ctl_reaches_car_scaled(self):
        c = await self.armed_client()
        for i in range(1, 30):
            c.send_ctl(seq=i, vx=1.0, vy=0.0, wz=0.0)
            await asyncio.sleep(0.05)
            if any(f[0] == SETPOINT and rp.setpoint_decode(f[3])["vx"] > 0 for f in self.sock.sent):
                break
        limit = rp.capabilities_decode(CAPS)["max_vx"]
        vxs = [rp.setpoint_decode(f[3])["vx"] for f in self.sock.sent if f[0] == SETPOINT]
        self.assertAlmostEqual(max(vxs), 0.5 * limit, places=5)

    async def test_close_channel_sends_stop_bye_within_500ms(self):
        c = await self.armed_client()
        self.sock.sent.clear()
        t0 = time.monotonic()
        await c.close()
        self.assertTrue(await until(lambda: STOP in self.sock.kinds() and BYE in self.sock.kinds(), 0.5))
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertIsNone(self.relay.session)

    async def test_abandoned_offer_does_not_hold_the_session_slot(self):
        self.relay.cfg = dataclasses.replace(self.relay.cfg, open_ms=300)
        pc = RTCPeerConnection()
        pc.createDataChannel("ctl", ordered=False, maxRetransmits=0)
        pc.createDataChannel("cmd")
        await pc.setLocalDescription(await pc.createOffer())
        async with aiohttp.ClientSession(headers={"Tailscale-User-Login": "me"}) as s:
            r = await s.post(self.server.make_url("/offer"), json={"sdp": pc.localDescription.sdp, "type": "offer"})
            self.assertEqual(r.status, 200)  # the answer is never applied: channels never open
        self.assertTrue(await until(lambda: self.relay.session is None, 1.5))
        await pc.close()
        c = await self.client()
        self.assertEqual(c.status, 200)

    async def test_silent_page_is_ended_with_stop_and_bye(self):
        # A closed tab may never deliver a channel-close; silence is the backstop.
        self.relay.cfg = dataclasses.replace(self.relay.cfg, silence_ms=400)
        await self.armed_client()
        self.sock.sent.clear()
        self.assertTrue(await until(lambda: STOP in self.sock.kinds() and BYE in self.sock.kinds(), 1.5))
        self.assertIsNone(self.relay.session)

    async def test_status_includes_rejected_counter_and_rtt(self):
        c = await self.client()
        self.assertTrue(await until(lambda: self.machine.caps is not None))
        c.send_ctl(seq=1, vx=5.0, vy=0.0, wz=0.0)  # out of range
        ok = await until(lambda: any(m.get("t") == "status" and m.get("rejected", 0) >= 1 and m.get("rtt_ms") is not None for m in c.msgs), 5)
        self.assertTrue(ok, c.msgs[-3:])

    async def test_status_carries_the_round_trip_the_page_reports_with_its_ping(self):
        c = await self.client()
        self.assertIsNone(self.relay.status()["link_rtt_ms"])
        c.send_cmd(t="ping", id=1, rtt=37.5)
        self.assertTrue(await until(lambda: self.relay.status()["link_rtt_ms"] == 37.5))
        c.send_cmd(t="ping", id=2, rtt="junk")  # not a number: keep the last good value
        c.send_cmd(t="ping", id=3)
        await asyncio.sleep(0.2)
        self.assertEqual(self.relay.status()["link_rtt_ms"], 37.5)

    async def test_the_reported_round_trip_is_gone_when_the_session_ends(self):
        c = await self.client()
        c.send_cmd(t="ping", id=1, rtt=12)
        self.assertTrue(await until(lambda: self.relay.status()["link_rtt_ms"] == 12))
        await c.close()
        self.assertTrue(await until(lambda: self.relay.session is None))
        self.assertIsNone(self.relay.status()["link_rtt_ms"])


if __name__ == "__main__":
    unittest.main()
