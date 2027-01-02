"""The relay's control state machine: pure, no sockets, no clock reads.

Every input carries `now` in integer milliseconds from an injected clock; every method returns the
actions the caller must perform. Actions:
  ("send_setpoint", (vx, vy, wz)) | ("send_arm",) | ("send_stop",) | ("send_bye",)
  ("send_mode", "home" | "car")   | ("notify", {"t": ..., ...})   (to the page)
"""
import math
from collections import deque

SP_KEYS = {"t", "seq", "vx", "vy", "wz"}


def _number(v):
    return type(v) in (int, float) and math.isfinite(v) and abs(v) <= 1.0


class Machine:
    def __init__(self, *, fraction=0.5, hold_ms=250, gate_ms=1000, max_rate_hz=100):
        self.fraction = min(fraction, 1.0)
        self.hold_ms, self.gate_ms, self.max_rate = hold_ms, gate_ms, max_rate_hz
        self.rejected = 0
        self._reset()
        self._now = 0
        self._video = None

    def _reset(self):
        self._open = False
        self._caps = None
        self._armed = False      # as reported by the car
        self._ticked = False
        self._last_seq = -1
        self._sp = None          # (time, normalised vector) of the latest valid setpoint
        self._times = deque()

    @property
    def state(self):
        if not self._open:
            return "idle"
        return "armed" if self._armed else "disarmed"

    @property
    def caps(self):
        return self._caps

    def _clock(self, now):
        self._now = max(self._now, now)  # a clock that steps back never extends a deadline
        return self._now

    def on_caps(self, caps):
        self._caps = caps

    def on_open(self, now):
        self._clock(now)
        self._reset()
        self._open = True
        return []

    def on_close(self, now):
        self._clock(now)
        if not self._open:
            return []
        self._reset()
        return [("send_setpoint", (0.0, 0.0, 0.0)), ("send_stop",), ("send_bye",)]

    def on_video(self, now):
        self._video = self._clock(now)

    def _video_fresh(self, now):
        return self._video is not None and now - self._video < self.gate_ms

    def _fresh_sp(self, now):
        return self._sp is not None and now - self._sp[0] < self.hold_ms

    def on_setpoint(self, now, msg):
        now = self._clock(now)
        if not self._open:
            return []
        while self._times and now - self._times[0] >= 1000:
            self._times.popleft()
        limited = len(self._times) >= self.max_rate
        self._times.append(now)
        seq = msg.get("seq") if isinstance(msg, dict) else None
        valid = (isinstance(msg, dict) and set(msg) == SP_KEYS and msg["t"] == "sp"
                 and type(seq) is int and seq >= 0
                 and all(_number(msg[k]) for k in ("vx", "vy", "wz")))
        if limited or not valid or seq <= self._last_seq:
            self.rejected += 1
            return []
        self._last_seq = seq
        self._sp = (now, (msg["vx"], msg["vy"], msg["wz"]))
        return self._drive(now)  # forward on arrival; the tick only repeats it

    def on_command(self, now, msg):
        now = self._clock(now)
        kind = msg.get("t") if isinstance(msg, dict) else None
        if not self._open:
            return []

        def refuse(reason):
            return [("notify", {"t": "refused", "cmd": kind, "reason": reason})]

        if kind == "stop":
            self._armed = False
            return [("send_stop",), ("notify", {"t": "state", "state": "disarmed", "reason": "stop"})]
        if kind == "arm":
            if not self._video_fresh(now):
                return refuse("no-video")
            if not self._ticked:
                return refuse("no-stream")
            if self._fresh_sp(now) and any(self._sp[1]):
                return refuse("not-zero")
            return [("send_arm",)]
        if kind == "mode":
            if msg.get("mode") not in ("home", "car"):
                return refuse("invalid")
            if self._armed:
                return refuse("not-disarmed")
            return [("send_mode", msg["mode"])]
        return refuse("invalid")

    def on_car_status(self, now, status):
        self._clock(now)
        if not self._open:
            return []
        if status.state == "armed":
            self._armed = True
            return [("notify", {"t": "state", "state": "armed"})]
        if self._armed:
            self._armed = False
            return [("notify", {"t": "state", "state": "disarmed", "reason": status.reason})]
        return []

    def on_car_lost(self, now, reason):
        self._clock(now)
        was_open = self._open
        self._reset()
        return [("notify", {"t": "ended", "reason": reason})] if was_open else []

    def tick(self, now):
        now = self._clock(now)
        if not self._open:
            return []
        self._ticked = True
        zero = ("send_setpoint", (0.0, 0.0, 0.0))
        if self._armed and not self._video_fresh(now):
            self._armed = False
            return [zero, ("send_stop",),
                    ("notify", {"t": "state", "state": "disarmed", "reason": "no-video"})]
        return self._drive(now) or [zero]

    def _drive(self, now):
        """The car setpoint for the page's latest one while armed, else nothing."""
        if self._armed and self._caps and self._fresh_sp(now):
            vx, vy, wz = self._sp[1]
            c, f = self._caps, self.fraction
            return [("send_setpoint", (vx * f * c.max_vx, vy * f * c.max_vy, wz * f * c.max_wz))]
        return []
