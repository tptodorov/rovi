"""CarLink against the real sim car binary. Skipped unless ROVI_SIMCAR=1 (needs `cargo build` in apps/simcar).

    ROVI_SIMCAR=1 nix-shell --run 'python3 -m unittest apps.relay.tests.test_simcar -v'
"""
import os, pathlib, re, socket, subprocess, tempfile, time, unittest

from apps.relay.car import CarLink
from apps.relay.machine import Machine

BIN = pathlib.Path(__file__).resolve().parents[2] / "simcar/target/debug/simcar"
PORT, LEASE = 17877, 600


def ms():
    return int(time.monotonic() * 1000)


@unittest.skipUnless(os.environ.get("ROVI_SIMCAR") and BIN.exists(), "set ROVI_SIMCAR=1 and build apps/simcar")
class SimCarTests(unittest.TestCase):
    def setUp(self):
        self.log = tempfile.NamedTemporaryFile("w+", suffix=".log")
        self.car = subprocess.Popen([BIN, str(PORT), str(LEASE), "1500", "800"], stdout=self.log, stderr=subprocess.STDOUT)
        time.sleep(0.5)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setblocking(False)
        self.machine, self.notes = Machine(), []
        self.link = CarLink(("127.0.0.1", PORT), self.machine, self.sock, self.notes.append)
        self.seq = 0

    def tearDown(self):
        self.car.kill(); self.car.wait(); self.sock.close(); self.log.close()

    def text(self):
        return pathlib.Path(self.log.name).read_text()

    def run_for(self, duration_ms, until=None, video=True, vx=None):
        end = ms() + duration_ms
        while ms() < end:
            now = ms()
            if video:
                self.machine.on_video(now)
            if vx is not None:
                self.seq += 1
                self.machine.on_setpoint(now, {"t": "sp", "seq": self.seq, "vx": vx, "vy": 0.0, "wz": 0.0})
            self.notes += self.link.step(now)
            if until and until():
                return True
            time.sleep(0.05)
        return until() if until else None

    def drive(self):
        now = ms()
        self.machine.on_open(now)
        self.link.claim(now)
        self.assertTrue(self.run_for(2000, lambda: self.machine.caps is not None), "claim")
        self.run_for(200)
        self.link.apply(ms(), self.machine.on_command(ms(), {"t": "arm"}))
        self.assertTrue(self.run_for(2000, lambda: self.machine.state == "armed"), "arm")

    def test_claim_arm_drive_and_stop(self):
        self.drive()
        self.run_for(400, vx=1.0)
        self.assertRegex(self.text(), r"ev=state state=Armed wheels_pm=(?!0,0,0,0)")
        self.link.apply(ms(), self.machine.on_command(ms(), {"t": "stop"}))
        self.run_for(300)
        self.assertRegex(self.text(), r"ev=stop reason=Stop")
        self.assertEqual(self.machine.state, "disarmed")

    def test_dead_relay_leaves_the_car_to_its_lease(self):
        self.drive()
        self.run_for(300, vx=1.0)
        time.sleep(1.5)  # the relay process "dies": nothing more is sent
        late = re.search(r"ev=stop reason=LeaseExpired lease_late_ms=(\d+)", self.text())
        self.assertIsNotNone(late, self.text()[-600:])
        self.assertLessEqual(int(late.group(1)), 50)


if __name__ == "__main__":
    unittest.main()
