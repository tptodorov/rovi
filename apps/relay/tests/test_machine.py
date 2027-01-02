import unittest
from collections import namedtuple

from apps.relay.machine import Machine

Caps = namedtuple("Caps", "max_vx max_vy max_wz")
Status = namedtuple("Status", "state reason")
ZERO = ("send_setpoint", (0.0, 0.0, 0.0))


def sp(seq, vx=0.0, vy=0.0, wz=0.0):
    return {"t": "sp", "seq": seq, "vx": vx, "vy": vy, "wz": wz}


def refused(actions):
    return [a[1] for a in actions if a[0] == "notify" and a[1].get("t") == "refused"]


def armed_machine(**kw):
    """An open session, caps known, video fresh, car reporting armed, at t=1000."""
    m = Machine(**kw)
    m.on_open(0)
    m.on_caps(Caps(0.1, 0.1, 0.3))
    m.on_video(900)
    m.tick(950)  # a zero stream has been sent
    assert ("send_arm",) in m.on_command(1000, {"t": "arm"})
    m.on_car_status(1010, Status("armed", None))
    assert m.state == "armed"
    return m


class ScalingTests(unittest.TestCase):
    def test_scales_by_fraction(self):
        m = armed_machine()
        m.on_setpoint(1020, sp(1, vx=1.0))
        self.assertEqual(m.tick(1050), [("send_setpoint", (0.05, 0.0, 0.0))])

    def test_never_exceeds_car_limit(self):
        m = armed_machine(fraction=2.0)
        m.on_setpoint(1020, sp(1, vx=1.0, wz=-1.0))
        self.assertEqual(m.tick(1050), [("send_setpoint", (0.1, 0.0, -0.3))])

    def test_disarmed_streams_zero_even_with_a_setpoint(self):
        m = Machine(); m.on_open(0); m.on_caps(Caps(0.1, 0.1, 0.3))
        m.on_setpoint(10, sp(1, vx=1.0))
        self.assertEqual(m.tick(50), [ZERO])


class ValidationTests(unittest.TestCase):
    def test_rejects_invalid_and_does_not_renew_hold(self):
        bad = [sp(2, vx=float("nan")), sp(2, vx=float("inf")), sp(2, vx="1"), sp(2, vx=True),
               sp(2, vx=1.0001), {**sp(2), "extra": 1}, {"t": "sp", "seq": 2, "vx": 0.0, "vy": 0.0}]
        for msg in bad:
            m = armed_machine()
            m.on_setpoint(1020, sp(1, vx=1.0))
            before = m.rejected
            m.on_setpoint(1200, msg)
            self.assertEqual(m.rejected, before + 1, msg)
            self.assertEqual(m.tick(1270), [ZERO], msg)  # hold from t=1020 expired; the bad one did not renew it

    def test_stale_seq_discarded(self):
        m = armed_machine()
        m.on_setpoint(1020, sp(5, vx=1.0)); m.on_setpoint(1030, sp(5, vx=-1.0)); m.on_setpoint(1031, sp(4, vx=-1.0))
        self.assertEqual(m.rejected, 2)
        self.assertEqual(m.tick(1050), [("send_setpoint", (0.05, 0.0, 0.0))])

    def test_rate_limit_100_per_second(self):
        m = armed_machine()
        for i in range(150):
            m.on_setpoint(1100 + i * 5, sp(i + 1, vx=0.1))  # 200/s
        self.assertGreater(m.rejected, 0)
        m2 = armed_machine()
        for i in range(100):
            m2.on_setpoint(1100 + i * 9, sp(i + 1, vx=0.1))  # 100 messages inside 900 ms: all allowed
        self.assertEqual(m2.rejected, 0)
        m2.on_setpoint(1100 + 99 * 9 + 1, sp(101, vx=0.1))  # the 101st inside the same second is not
        self.assertEqual(m2.rejected, 1)


class HoldTests(unittest.TestCase):
    def test_hold_expires_at_250ms(self):
        m = armed_machine()
        m.on_setpoint(1020, sp(1, vx=1.0))
        self.assertEqual(m.tick(1269), [("send_setpoint", (0.05, 0.0, 0.0))])
        self.assertEqual(m.tick(1270), [ZERO])

    def test_backwards_clock_does_not_extend_hold(self):
        m = armed_machine()
        m.on_setpoint(1020, sp(1, vx=1.0))
        m.tick(1100)
        m.tick(900)  # clock steps back
        m.on_setpoint(950, sp(2, vx=1.0))  # stamped 950 by a stepped-back clock; must count as 1100, not extend past it
        self.assertEqual(m.tick(1349), [("send_setpoint", (0.05, 0.0, 0.0))])
        self.assertEqual(m.tick(1350), [ZERO])

    def test_close_sends_zero_stop_bye(self):
        m = armed_machine()
        self.assertEqual(m.on_close(1100), [ZERO, ("send_stop",), ("send_bye",)])
        self.assertEqual(m.state, "idle")
        self.assertEqual(m.tick(1150), [])


class ArmTests(unittest.TestCase):
    def fresh(self):
        m = Machine(); m.on_open(0); m.on_caps(Caps(0.1, 0.1, 0.3)); m.on_video(900); m.tick(950)
        return m

    def test_arm_refused_without_video(self):
        m = Machine(); m.on_open(0); m.on_caps(Caps(0.1, 0.1, 0.3)); m.tick(50)
        out = m.on_command(100, {"t": "arm"})
        self.assertNotIn(("send_arm",), out)
        self.assertEqual(refused(out)[0]["reason"], "no-video")

    def test_arm_refused_with_stale_video(self):
        m = self.fresh()
        self.assertEqual(refused(m.on_command(1900, {"t": "arm"}))[0]["reason"], "no-video")  # last frame at 900: age 1000

    def test_arm_requires_zero_stream_and_explicit_command(self):
        m = Machine(); m.on_open(0); m.on_caps(Caps(0.1, 0.1, 0.3)); m.on_video(10)
        self.assertEqual(refused(m.on_command(20, {"t": "arm"}))[0]["reason"], "no-stream")  # no setpoint tick yet
        m.tick(50)
        m.on_setpoint(60, sp(1, vx=1.0))
        self.assertEqual(refused(m.on_command(70, {"t": "arm"}))[0]["reason"], "not-zero")
        self.assertEqual(m.on_command(400, {"t": "arm"}), [("send_arm",)])
        self.assertEqual(m.state, "disarmed")  # armed only when the car says so
        m.on_car_status(410, Status("armed", None))
        self.assertEqual(m.state, "armed")

    def test_stop_always_sent_and_disarms_needs_new_arm(self):
        m = armed_machine()
        out = m.on_command(1100, {"t": "stop"})
        self.assertIn(("send_stop",), out)
        self.assertEqual(m.state, "disarmed")
        m.on_setpoint(1110, sp(9, vx=1.0))
        self.assertEqual(m.tick(1150), [ZERO])
        m.on_car_status(1160, Status("stopped", "stop"))
        self.assertEqual(m.tick(1200), [ZERO])

    def test_video_gate_at_1000ms_zeroes_and_disarms(self):
        m = armed_machine()
        m.on_video(1100)
        m.on_setpoint(2000, sp(1, vx=1.0))
        self.assertEqual(m.tick(2099), [("send_setpoint", (0.05, 0.0, 0.0))])
        out = m.tick(2100)
        self.assertEqual(out[:2], [ZERO, ("send_stop",)])
        self.assertTrue(any(a[0] == "notify" and a[1].get("reason") == "no-video" for a in out))
        self.assertEqual(m.state, "disarmed")

    def test_resume_needs_fresh_video_and_new_arm(self):
        m = armed_machine()
        m.tick(2100)  # gate fires: last frame at 900
        m.on_setpoint(2110, sp(1, vx=1.0))
        self.assertEqual(m.tick(2150), [ZERO])
        self.assertEqual(refused(m.on_command(2200, {"t": "arm"}))[0]["reason"], "no-video")
        m.on_video(2300)
        m.tick(2350); m.tick(2600)  # hold from 2110 has expired: the vector is zero
        self.assertEqual(m.on_command(2610, {"t": "arm"}), [("send_arm",)])


class OwnershipTests(unittest.TestCase):
    def test_takeover_ends_session_notify_owner_lost_no_reclaim(self):
        m = armed_machine()
        out = m.on_car_lost(1100, "owner-lost")
        self.assertTrue(any(a[0] == "notify" and a[1].get("reason") == "owner-lost" for a in out))
        self.assertEqual(m.state, "idle")
        self.assertEqual(m.tick(1150), [])  # no setpoints, so no reclaim


class ModeTests(unittest.TestCase):
    def test_mode_forwarded_when_disarmed(self):
        m = Machine(); m.on_open(0); m.on_caps(Caps(0.1, 0.1, 0.3))
        self.assertEqual(m.on_command(10, {"t": "mode", "mode": "home"}), [("send_mode", "home")])
        self.assertEqual(m.on_command(20, {"t": "mode", "mode": "car"}), [("send_mode", "car")])

    def test_mode_refused_when_armed(self):
        m = armed_machine()
        out = m.on_command(1100, {"t": "mode", "mode": "home"})
        self.assertEqual(out, [("notify", {"t": "refused", "cmd": "mode", "reason": "not-disarmed"})])

    def test_unknown_command_and_mode_refused(self):
        m = Machine(); m.on_open(0)
        self.assertEqual(refused(m.on_command(10, {"t": "dance"}))[0]["reason"], "invalid")
        self.assertEqual(refused(m.on_command(10, {"t": "mode", "mode": "x"}))[0]["reason"], "invalid")


if __name__ == "__main__":
    unittest.main()
