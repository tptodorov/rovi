"""UDP driver: the relay as an ordinary car controller (teleop `Session`) feeding the `Machine`."""
from apps.teleop.protocol import ARM, CAR_NETWORK, HOME, MODE, STOP, ClientError, LinkError, Session

ECHO_EVERY_MS = 250


class CarLink:
    def __init__(self, peer, machine, sock, emit, resolver=None):
        self.peer, self.machine, self.sock, self.emit = peer, machine, sock, emit
        self.resolver = resolver  # async () -> (ip, port); set when the car is addressed by name
        self.session = Session()
        self.alive = False
        self.rtt_ms = None
        self.status = None
        self._echo_at = self._echo_sent = None

    async def refresh(self):
        """Look the car's name up again (its DHCP address may have changed); keep the last address on failure."""
        if self.resolver:
            try:
                self.peer = await self.resolver()
            except OSError as exc:
                self.emit(f"car name unresolved, keeping {self.peer[0]}: {exc}")

    def _send(self, packet):
        try:
            self.sock.sendto(packet, self.peer)
        except OSError as exc:
            raise LinkError(f"UDP send failed: {exc}") from exc

    def claim(self, now):
        self.session = Session()
        self.alive, self.rtt_ms, self.status, self._echo_at = True, None, None, now
        self._send(self.session.start(now))

    def apply(self, now, actions):
        """Run machine actions; returns the notifications for the page."""
        notes = []
        for action in actions:
            kind = action[0]
            if kind == "notify":
                notes.append(action[1])
                continue
            if not self.alive or not self.session.caps:
                continue  # nothing to send to before a claim
            if kind == "send_setpoint":
                self._send(self.session.setpoint(action[1]))
            elif kind == "send_arm":
                self._send(self.session.control(ARM, now))
            elif kind == "send_stop":
                self._send(self.session.control(STOP, now))
            elif kind == "send_mode":
                self._send(self.session.control(MODE, now, bytes([HOME if action[1] == "home" else CAR_NETWORK])))
            elif kind == "send_bye":
                self._send(self.session.bye())
        return notes

    def _lost(self, now, reason):
        self.alive = False
        return self.machine.on_car_lost(now, reason)

    def _receive(self, now):
        notes = []
        while True:
            try:
                data, addr = self.sock.recvfrom(2048)
            except BlockingIOError:
                return notes
            if addr != self.peer:
                continue
            event = self.session.receive(data, now)
            if not event:
                continue
            if event[0] == "claimed":
                self.machine.on_caps(event[1])
            elif event[0] == "echo":
                self.rtt_ms = now - self._echo_sent
            elif event[0] == "status":
                self.status = event[1]
                notes += self.apply(now, self.machine.on_car_status(now, event[1]))

    def step(self, now):
        """One 50 ms tick: read the socket, keep echo going, run the machine, send. Returns notifications."""
        if not self.alive:
            return []
        try:
            notes = self._receive(now)
            self.session.check(now)
            if self.session.caps and now - self._echo_at >= ECHO_EVERY_MS:
                self._echo_sent = self._echo_at = now
                self._send(self.session.echo(now))
            notes += self.apply(now, self.machine.tick(now))
            return notes
        except LinkError as exc:
            reason = "owner-lost" if "took the car" in str(exc) else "busy" if "busy" in str(exc) else "link"
            return self.apply(now, self._lost(now, reason))
        except ClientError:
            return self.apply(now, self._lost(now, "incompatible"))

    def cleanup(self, now):
        """Zero, STOP and BYE: the machine says what to send when the session closes."""
        if self.alive:
            self.apply(now, self.machine.on_close(now))
        self.alive = False
