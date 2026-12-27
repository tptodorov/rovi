# Design

## Context

See [proposal.md](proposal.md) for why and for the approaches considered. The car's accepted contract is [car-control-api](../../specs/car-control-api/spec.md): one owner, latest setpoint wins, explicit arm, lease and watchdog stop. The laptop client in `apps/teleop` already runs that contract over UDP (HELLO, setpoints every 50 ms, echo every 250 ms, STOP, BYE, a 500 ms reply timeout, a lease of at least 500 ms). Setpoints are ROS 2 `TwistStamped` CDR ([ADR-0006](../../../docs/adr/0006-twiststamped-cdr-setpoint.md)), encoded by the `rovi_protocol` binding ([ADR-0017](../../../docs/adr/0017-one-rust-protocol-crate.md)). A bench spike ([`rovi-m9-camera-stream`](../../../experiments/rovi-m9-camera-stream/MILESTONE.md)) streams MJPEG from the camera board at 13-19 fps VGA.

## Goals / Non-Goals

**Goals:** the behaviour in `specs/web-remote-control`; reuse of the existing UDP session code; host tests against the sim car before any car or phone run.

**Non-Goals:** WebRTC video; multiple operators; changes to the car or camera firmware; autonomy; public exposure; phone-motion control.

## Decisions

### D1. The relay is an ordinary UDP controller

It reuses `apps/teleop/protocol.py` and `apps/client/wire.py`, so claim, arm, echo, takeover and BYE behave as the laptop client's do. No firmware change. The relay lives in `apps/relay/`, the page in `apps/web/`.

### D2. Two data channels, JSON messages

`ctl` is unordered with `maxRetransmits: 0` and carries `{"t":"sp","seq":n,"vx":x,"vy":y,"wz":z}` with values in -1..1 at about 20 Hz while a control is held. `cmd` is reliable and ordered and carries `arm`, `stop`, `mode` and `ping`; the relay answers on it with `status`, `refused` and `pong`. JSON keeps the page simple and debuggable; the setpoint rate makes its size irrelevant. The relay, not the page, encodes CDR.

### D3. Relay state machine

States: `idle` (no session) → `connected-disarmed` → `armed` → back to `connected-disarmed` on stop, video loss, takeover or lease loss. Pure transition logic is a module with no I/O, tested first; sockets and WebRTC wrap it. Per tick (50 ms) the relay sends the car either the scaled latest setpoint (if one arrived within 250 ms) or zero, whichever applies, and keeps the car's lease fresh with it. Echo through the relay is the latency probe.

### D4. Video proxy and age gate

One upstream `GET http://<camera>:81/stream` task parses multipart frames, stores only the latest, and serves `/video` as `multipart/x-mixed-replace` per viewer from that single slot, which gives frame dropping for free. The gate timestamps frames on arrival at the relay; "older than 1 s" is the relay's clock only, no camera clock.

### D5. Access control and deployment

`tailscale serve` terminates HTTPS on blackbox and forwards to the relay on localhost with `Tailscale-User-Login`; the relay checks it against `ROVI_RELAY_ALLOW` and listens on localhost only, so nothing else can reach it. WebRTC ICE uses host candidates from `tailscale0`; no STUN or TURN. A NixOS service module in `~/mycfg` (separate repository) runs the relay; configuration is environment: car address, camera URL, allow-list, speed fraction.

### D6. Page

Static JS and CSS, no third-party scripts (as `apps/iphone`). Touch buttons and keyboard drive `sp`; a hold interpreter like `apps/iphone/hold.js` stops sending on release or when the tab is hidden. The video element is an `<img src="/video">` with the frame-age badge fed from a response header or the `status` channel.

## Risks / Trade-offs

* **DERP fallback.** If Tailscale cannot connect directly, WebRTC rides a relayed, TCP-like path and control latency rises. Measured in task 7; the page shows the path type if it can be read.
* **iOS WebRTC over the Tailscale VPN** is unproven for this setup; checked in task 7 on the real phone.
* **`aiortc` CPU and maturity.** Only data channels are used, so load is small; if it misbehaves the relay can move to a Rust WebRTC crate without changing the page or specs.
* **Blackbox on Wi-Fi.** The LAN hop to the car is wireless until the cable is restored; latency numbers must record which.
* **Camera board** serves two clients at most and has no authentication; it is reachable only from the home LAN through the relay.

## Open questions

Latency targets and DERP behaviour are open in the proposal and are settled by task 7. Whether to keep Python or move to the shared Rust client (#108) is decided after both exist.
