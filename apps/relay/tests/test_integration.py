"""Relay + sim car + fake camera + Chromium page, end to end. Skipped unless ROVI_SIMCAR=1.

    cargo build in apps/simcar, `npm i` available in apps/iphone, chromium on PATH (or ROVI_CHROMIUM):
    ROVI_SIMCAR=1 python3 -m unittest apps.relay.tests.test_integration -v
Each scenario must leave the sim car stopped; a stalled camera must disarm.
"""
import os, pathlib, re, shutil, signal, subprocess, sys, tempfile, time, unittest, urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[3]
BIN = ROOT / "apps/simcar/target/debug/simcar"
CAR, CAM, WEB = 17977, 17978, 17979
NODE = shutil.which("node")
CHROMIUM = os.environ.get("ROVI_CHROMIUM") or shutil.which("chromium")


@unittest.skipUnless(os.environ.get("ROVI_SIMCAR") and BIN.exists() and NODE and CHROMIUM
                     and (ROOT / "apps/web/node_modules").exists(), "needs ROVI_SIMCAR=1, simcar build, node, chromium")
class IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.log = tempfile.NamedTemporaryFile("w+", suffix=".log")
        self.procs = []
        self.car = self.spawn([BIN, str(CAR), "600", "1500", "800"], stdout=self.log)
        self.cam = self.spawn([sys.executable, str(ROOT / "apps/relay/tests/fake_camera.py"), str(CAM)])
        env = dict(os.environ, ROVI_RELAY_ALLOW="test@example.com", ROVI_CAR=f"127.0.0.1:{CAR}",
                   ROVI_CAMERA=f"http://127.0.0.1:{CAM}/stream", ROVI_RELAY_PORT=str(WEB), PYTHONPATH=str(ROOT))
        self.relay = self.spawn([sys.executable, "-m", "apps.relay"], env=env, cwd=ROOT)
        for _ in range(50):
            try:
                urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{WEB}/status",
                                       headers={"Tailscale-User-Login": "test@example.com"}), timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        else:
            self.fail("relay did not start")

    def spawn(self, argv, stdout=subprocess.DEVNULL, **kw):
        p = subprocess.Popen(argv, stdout=stdout, stderr=subprocess.STDOUT, **kw)
        self.procs.append(p)
        return p

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.send_signal(signal.SIGCONT); p.kill()
            p.wait()
        self.log.close()

    def sim(self):
        return pathlib.Path(self.log.name).read_text()

    def page(self, scenario):
        env = dict(os.environ, ROVI_CHROMIUM=CHROMIUM)
        p = subprocess.Popen([NODE, "tests/drive.mjs", f"http://127.0.0.1:{WEB}/", scenario], cwd=ROOT / "apps/web",
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        self.procs.append(p)
        return p

    def wait_line(self, p, prefix, timeout=40):
        end, seen = time.monotonic() + timeout, []
        while time.monotonic() < end:
            line = p.stdout.readline()
            if line.startswith(prefix):
                print(line.strip())
                return line
            seen.append(line)
            if line.startswith("FAIL") or not line and p.poll() is not None:
                self.fail("page script: " + "".join(seen)[-1500:])
        self.fail(f"no {prefix}")

    def assertDrovedThenStopped(self, reason=None, within=3.0):
        self.assertRegex(self.sim(), r"ev=state state=Armed wheels_pm=(?!0,0,0,0)")
        end = time.monotonic() + within
        while time.monotonic() < end and not re.search(r"ev=stop reason=" + (reason or r"\w+"), self.sim()):
            time.sleep(0.1)
        self.assertRegex(self.sim(), r"ev=stop reason=" + (reason or r"\w+"), self.sim()[-800:])

    def test_drive_release_stop(self):
        p = self.page("stop"); self.wait_line(p, "DRIVING"); self.wait_line(p, "DONE")
        self.assertDrovedThenStopped("Stop")

    def test_tab_close_stops_the_car(self):
        p = self.page("tab-close"); self.wait_line(p, "DRIVING"); self.wait_line(p, "DONE")
        self.assertDrovedThenStopped()

    def test_killed_relay_leaves_the_car_to_its_lease(self):
        p = self.page("hold"); self.wait_line(p, "DRIVING")
        self.relay.kill(); self.relay.wait()
        self.assertDrovedThenStopped("LeaseExpired")
        late = re.search(r"lease_late_ms=(\d+)", self.sim())
        self.assertLessEqual(int(late.group(1)), 50)
        p.terminate()

    def test_stalled_camera_disarms(self):
        p = self.page("hold"); self.wait_line(p, "DRIVING")
        self.cam.send_signal(signal.SIGSTOP)
        self.assertDrovedThenStopped(within=4.0)
        p.terminate()


if __name__ == "__main__":
    unittest.main()
