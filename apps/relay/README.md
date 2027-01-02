# Web remote relay

Lets an allowed person drive Rovi from a browser anywhere on the tailnet, with video.
Design: [ADR-0018](../../docs/adr/0018-web-remote-transport.md); requirements:
[`openspec/changes/add-web-remote-controller`](../../openspec/changes/add-web-remote-controller/).

```
browser (apps/web) ──WebRTC data channels ctl+cmd──▶ relay ──UDP, existing car API──▶ car
        ◀────────── MJPEG over HTTPS (/video) ───────┘  ◀── MJPEG pull ── camera board
```

The relay is an ordinary UDP controller to the car: no firmware change. It listens on
loopback or its tailnet address only. Identity is `tailscale whois` of the connecting
address (plain HTTP is fine: WireGuard encrypts); from loopback it trusts the
`Tailscale-User-Login` header of a local `tailscale serve`.

## Run

```sh
ROVI_RELAY_ALLOW=you@example.com ROVI_CAR=192.168.1.50:7777 \
ROVI_CAMERA=http://rovi-cam.local:81/stream nix-shell --run 'python3 -m apps.relay'
tailscale serve --bg --https=443 http://127.0.0.1:8080
```

On blackbox this is declarative (`hosts/blackbox/modules/rovi-relay.nix` in `~/mycfg`): the relay
listens on loopback only, and its own tailnet node `rovi-blackbox` (a second userspace `tailscaled`)
serves it at `https://rovi-blackbox.tail12b35b.ts.net/`. Without `serve`, set `ROVI_RELAY_HOST` to
this node's tailnet addresses and identity comes from `tailscale whois`.

| Variable | Meaning | Default |
| --- | --- | --- |
| `ROVI_RELAY_ALLOW` | Comma-separated Tailscale logins; required, non-empty | – |
| `ROVI_CAR` | `host:port` of the car's UDP API | – |
| `ROVI_CAMERA` | Camera MJPEG URL; a `.local` name works (the camera board announces `rovi-cam.local`) | – |
| `ROVI_RELAY_FRACTION` | Remote speed fraction of the car's limits | `0.5` |
| `ROVI_RELAY_HOST` | `127.0.0.1` or this node's tailnet addresses, comma-separated (IPv4 and IPv6) | `127.0.0.1` |
| `ROVI_RELAY_PORT` | Port | `8080` |

## Safety

* Every route needs an allowed login; the relay refuses to bind anywhere but loopback or a tailnet address.
* One operator session; a second is refused as busy.
* Hold-to-drive: zero motion 250 ms after the last setpoint; STOP and BYE when the channel
  closes or the page is silent for 3 s (the page pings every second).
* ARM needs fresh video (< 1 s), a zero input and a disarmed car; stale video disarms.
* Setpoints over 100/s are dropped and counted; the page shows the counter.
* A dead relay leaves the car to its lease (≤ lease + 50 ms).

## Tests

```sh
nix-shell --run 'python3 -m unittest discover -s apps/relay/tests -t .'      # unit + aiortc
(cd apps/simcar && cargo build --locked)
ROVI_SIMCAR=1 nix-shell --run 'python3 -m unittest apps.relay.tests.test_simcar apps.relay.tests.test_integration'
(cd apps/web && ROVI_CHROMIUM=$(which chromium) npx playwright test)       # page; needs apps/web/node_modules
```

Host evidence: [evidence/2026-12-27-host-run.md](evidence/2026-12-27-host-run.md). Not yet
measured: blackbox deploy, tailnet latency (targets: control RTT p95 < 150 ms, video
glass-to-glass < 500 ms), DERP fallback, motors on the moving car.

## Observing the physical car

`apps/relay/observe.py` drives the relay like the page does and measures command-to-pixel latency with the camera watching the car (car on a stand, wheels off the ground):

```sh
nix-shell --run 'python3 -m apps.relay.observe pulse http://127.0.0.1:8080 --trials 8'
```

It reports video fps and gaps, the browser-side `cmd` ping, motion onset after each command and motion release after each stop. Pure analysis is unit-tested (`tests/test_observe.py`).

`observe frames <relay-url> [--seconds 8]` checks the video alone (no motors, no session): frame rate, frame gaps and image brightness. The camera's frame period is bistable, about 40 ms or about 75 ms. Capture alone on the board (`/bench`, nothing streaming) shows the same slow mode, exposure and night mode do not change it, so it is not the network, the stream or the relay. Log `frames` over time to see when it flips.
