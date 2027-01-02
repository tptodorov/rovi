import struct
import unittest

import rovi_protocol as rp

from apps.relay.car import CarLink
from apps.relay.machine import Machine
from apps.teleop.protocol import ACK, ARM, BUSY, BYE, ECHO, SETPOINT, STATUS, STOP, frame, parse
from apps.teleop.tests.test_protocol import CAPS

PEER = ("192.168.1.50", 7777)


class Sock:
    """A UDP socket double: records parsed outgoing frames, replays queued incoming ones."""
    def __init__(self):
        self.sent, self.inbox = [], []

    def sendto(self, data, peer):
        assert peer == PEER
        self.sent.append(parse(data))

    def recvfrom(self, n):
        if not self.inbox:
            raise BlockingIOError
        return self.inbox.pop(0), PEER

    def kinds(self):
        return [k for k, *_ in self.sent]


class CarLinkTests(unittest.TestCase):
    def setUp(self):
        self.sock, self.machine, self.out = Sock(), Machine(), []
        self.link = CarLink(PEER, self.machine, self.sock, self.out.append)

    def claimed(self, now=0):
        self.machine.on_open(now)
        self.link.claim(now)
        hello = self.sock.sent[-1]
        self.sock.inbox.append(frame(ACK, 42, hello[2], CAPS))
        self.link.step(now + 1)
        self.sock.sent.clear()
        return now + 1

    def test_claim_then_caps_reach_machine(self):
        self.machine.on_open(0)
        self.link.claim(0)
        self.assertEqual(self.sock.kinds(), [1])  # HELLO
        self.assertIsNone(self.machine.caps)
        self.sock.inbox.append(frame(ACK, 42, self.sock.sent[0][2], CAPS))
        self.link.step(5)
        self.assertEqual(self.machine.caps.max_vx, rp.capabilities_decode(CAPS)["max_vx"])

    def test_setpoint_stream_every_50ms_and_scaled_when_armed(self):
        t = self.claimed()
        self.machine.on_video(t)
        self.link.step(t + 50)
        self.machine.on_command(t + 60, {"t": "arm"})
        self.link.apply(t + 60, [("send_arm",)])
        arm = [f for f in self.sock.sent if f[0] == ARM][0]
        self.sock.inbox.append(frame(STATUS, 42, arm[2], b"\x02\x00\x00"))
        self.link.step(t + 100)
        self.assertEqual(self.machine.state, "armed")
        self.machine.on_video(t + 120)
        self.machine.on_setpoint(t + 120, {"t": "sp", "seq": 1, "vx": 1.0, "vy": 0.0, "wz": 0.0})
        self.sock.sent.clear()
        for k in range(1, 4):
            self.machine.on_video(t + 120 + k * 50)
            self.link.step(t + 120 + k * 50)
        sps = [f for f in self.sock.sent if f[0] == SETPOINT]
        self.assertEqual(len(sps), 3)
        limit = rp.capabilities_decode(CAPS)["max_vx"]
        self.assertAlmostEqual(rp.setpoint_decode(sps[0][3])["vx"], 0.5 * limit, places=5)

    def test_step_returns_only_page_notifications_as_dicts(self):
        t = self.claimed()
        self.machine.on_video(t)
        self.link.step(t + 50)
        self.link.apply(t + 60, self.machine.on_command(t + 60, {"t": "arm"}))
        arm = [f for f in self.sock.sent if f[0] == ARM][0]
        self.sock.inbox.append(frame(STATUS, 42, arm[2], b"\x02\x00\x00"))
        notes = self.link.step(t + 100)
        self.assertTrue(all(isinstance(n, dict) for n in notes), notes)
        self.assertIn({"t": "state", "state": "armed"}, notes)

    def test_echo_every_250ms_and_reply_timeout_500ms_ends_session(self):
        t = self.claimed()
        for now in range(t + 50, t + 251, 50):
            self.link.step(now)
        self.assertEqual(self.sock.kinds().count(ECHO), 1)
        notes = []
        for now in range(t + 300, t + 801, 50):
            notes += self.link.step(now)
        self.assertIn({"t": "ended", "reason": "link"}, notes)
        self.assertEqual(self.machine.state, "idle")

    def test_echo_reply_gives_round_trip(self):
        t = self.claimed()
        for now in range(t + 50, t + 301, 50):
            self.link.step(now)
        echo = [f for f in self.sock.sent if f[0] == ECHO][0]
        self.sock.inbox.append(frame(ECHO, 42, echo[2], echo[3]))
        self.link.step(t + 320)
        sent_at = struct.unpack("<QI", echo[3])[0]  # the nonce carries the send time
        self.assertEqual(self.link.rtt_ms, t + 320 - sent_at)

    def test_busy_reply_ends_session_busy(self):
        self.machine.on_open(0)
        self.link.claim(0)
        self.sock.inbox.append(frame(BUSY, 0, self.sock.sent[0][2], b""))
        self.assertIn({"t": "ended", "reason": "busy"}, self.link.step(5))
        self.assertEqual(self.machine.state, "idle")

    def test_owner_lost_status_ends_session(self):
        t = self.claimed()
        self.sock.inbox.append(frame(STATUS, 42, 0, b"\x03\x03\x00"))
        self.assertIn({"t": "ended", "reason": "owner-lost"}, self.link.step(t + 10))
        self.assertEqual(self.machine.state, "idle")
        self.sock.sent.clear()
        self.link.step(t + 60)
        self.assertEqual(self.sock.sent, [])  # no reclaim, nothing sent

    def test_cleanup_sends_zero_stop_bye_in_order(self):
        t = self.claimed()
        self.link.cleanup(t + 10)
        self.assertEqual(self.sock.kinds(), [SETPOINT, STOP, BYE])
        self.assertEqual(rp.setpoint_decode(self.sock.sent[0][3])["vx"], 0.0)
        self.assertEqual(self.machine.state, "idle")


if __name__ == "__main__":
    unittest.main()
