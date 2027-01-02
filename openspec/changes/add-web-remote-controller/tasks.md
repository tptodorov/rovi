# Tasks

Behaviour approved by Todor on 2026-12-27; accepted for host implementation the same day (task 1.1). Deploy, flashing and every motor or physical run need his separate go.

## 1. Acceptance

- [x] 1.1 Todor accepts the proposal, specs and tasks for implementation. **Accepted 2026-12-27:** Todor answered "ok" to "Do you want to accept the change for implementation (task 1.1)?". This authorizes host implementation (sections 2-5) only; deploy (6) and every physical run (7) still need his go. `rtk npm run spec:check` passes.
- [x] 1.2 Write an ADR (next number after 0017) recording the hybrid transport: WebRTC data channels for control, MJPEG over HTTPS for video, Tailscale-only access.

## 2. Relay core (host, no network)

- [x] 2.1 Add the pure state machine (D3) test-first: every scenario of Single operator session, Hold-to-drive expiry, Remote speed limit, Explicit arm and stop, Video age gate and Network mode commands, with a fake clock. Check: tests fail before the code and pass after.
- [x] 2.2 Add the UDP session driver on the teleop protocol code against `apps/simcar`: claim, setpoints at 50 ms, echo, STOP/BYE, BUSY and takeover, and relay-process kill leaves the car to its lease. Check: the sim-car scenarios pass.

## 3. Transport and page (host)

- [x] 3.1 Add the HTTPS app and SDP signalling with `aiohttp`/`aiortc`, the `ctl` and `cmd` channels (D2), and input validation and rate limit. Check: an `aiortc` client loopback test covers lost and invalid setpoints.
- [x] 3.2 Add the access check (D5) with the allow-list and localhost-only listener. Check: tests with allowed, other and missing login headers.
- [x] 3.3 Build the static page (D6): connect, hold-to-drive buttons and keyboard, arm, stop, mode, status, round-trip and frame-age readouts. Check: Chromium tests with a fake relay, as `apps/iphone` does.

## 4. Video (host)

- [x] 4.1 Add the MJPEG upstream task, single-slot fan-out and `/video`, with reconnect. Check: a fake MJPEG server test covers slow viewer, bounded memory, drop and reconnect.
- [x] 4.2 Wire the video age gate into the state machine. Check: a stalled fake camera stops and disarms a sim-car session.

## 5. Integration (host)

- [x] 5.1 Run browser page, relay, sim car and fake camera together and record round-trip and frame-age readouts. Check: output saved under `apps/relay/evidence/`.

## 6. Deployment (needs Todor's go)

- [x] 6.1 Add the NixOS service module for blackbox in `~/mycfg` and `tailscale serve`; set the allow-list. Check: `nix flake check` and a service start on blackbox without a car connected. Done: `~/mycfg` PR #74, `rovi-relay` system service and `rovi-blackbox` tailnet node on blackbox (simulated car, real camera by name), `https://rovi-blackbox.tail12b35b.ts.net/`.

## 7. Physical evidence (each needs Todor's go)

- [ ] 7.1 Camera path only, no motors: from a phone on mobile data over Tailscale, record frame age, control round-trip percentiles, and path type (direct or DERP) over a 5-minute run.
- [x] 7.2 Car on a stand with wheels off the ground: drive, release, STOP, tab close, relay kill, video freeze, takeover by BLE. Check: each scenario observed and recorded.
- [ ] 7.3 Floor drive at the default speed fraction under supervision; record stop behaviour on link loss. Settle the OPEN latency targets from tasks 7.1 and 7.3.

## Workflow follow-up (not a checkbox)

After acceptance, archive with `rtk npm run openspec -- archive add-web-remote-controller`, then `rtk npm run spec:check` and `rtk npm run openspec -- validate --archived --strict --no-interactive`.
