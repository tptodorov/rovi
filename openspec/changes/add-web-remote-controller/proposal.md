# Web remote controller with live video

**Status: accepted 2026-12-27 for host implementation (tasks 1-5).** Deploy, flashing and every motor or physical run need Todor's separate go.

## Why

Today the car is driven by an iPhone page over Web Bluetooth (range of a few metres), a laptop terminal client on the car's Wi-Fi, or ROS 2 tools. None gives remote driving with a picture. Todor wants to drive the Rovi from another location, from a browser, with live video, using the full control set (drive, arm, stop, mode).

## What changes

A **relay** on the always-on host (blackbox) and a **web page** it serves, reached over Tailscale.

* The page shows the camera feed and drives the car. It runs on a phone or a laptop with no install beyond Tailscale.
* Control travels over a **WebRTC data channel**: setpoints on an unordered, no-retransmit channel (a lost setpoint is replaced by the next, as UDP does); arm, stop and mode on a second reliable channel.
* Video is **MJPEG over HTTPS** from the relay, same origin as the page. The relay pulls the camera board's stream once and fans it out.
* The relay speaks the car's **existing UDP protocol** as an ordinary UDP controller (HELLO, setpoints every 50 ms, echo, STOP, BYE). Car firmware and the camera spike need no change for the first version.

```
browser  --HTTPS/Tailscale-->  relay (blackbox)  --UDP 7777-->  car   (home Wi-Fi)
   ^  data channels: setpoints (unreliable), commands/status (reliable)
   '--- /video  <-- MJPEG proxy <-- camera board :81
```

## Approaches considered

* **A. WebSocket relay.** Simplest, but TCP stalls all control behind one lost packet on a poor link. Rejected for control.
* **B. WebRTC for control and video.** Lowest latency, but video needs transcoding MJPEG to a video track on blackbox. Deferred for video.
* **C. ROS bridge** (`rosbridge` + `web_video_server`). Needs video as ROS images and ROS software at every layer. Rejected.
* **Chosen: hybrid.** WebRTC data channels for control (where loss-tolerance matters and safety lives), MJPEG over HTTPS for video (simple, isolated: a video stall cannot delay control). Video can move to WebRTC later without changing the page's control code.

## Goals

* Drive, arm, stop and switch network mode from a browser, from anywhere on the tailnet.
* Live video with a visible age, and driving that stops if the operator is blind.
* Reuse the accepted car protocol and session rules; the relay is one more UDP controller.
* Measured numbers: control round trip and video glass-to-glass over the tailnet, recorded as bench evidence.

## Non-goals

Public-internet exposure; more than one operator at a time; autonomy; audio; video recording; WebRTC video; changing the camera or car firmware; the one-board camera-plus-control design (its pin budget is a separate decision, see `experiments/rovi-m9-camera-stream/MILESTONE.md`).

## Anti-goals (failure even if it "works")

A car that keeps moving when the link, relay, page or video dies; two operators driving at once; control reachable by anyone outside the allowed Tailscale users.

## Decisions (mine unless noted)

* **Relay language: Python**, on `apps/teleop/protocol.py` and `apps/client/wire.py` (the `rovi_protocol` binding, ADR-0017), with `aiohttp` and `aiortc`. Fastest path to a working relay on proven session code. Revisit when the shared Rust client (#108) lands.
* **Page: static JS served by the relay**, not GitHub Pages, so video and signalling are same-origin HTTPS. Input reuses the interpreter ideas in `apps/iphone/hold.js`: touch buttons and keyboard first; phone-motion control deferred.
* **Transport to the car: UDP over the home LAN.** The relay claims as UDP (takeover rank BLE > UDP > ROS); a BLE takeover releases it and the page says so.
* **Access: Tailscale only**, HTTPS via `tailscale serve`, allow-list of Tailscale logins read from the identity headers. No port is opened to the internet.
* **Remote safety defaults:**
  * Hold-to-drive: setpoints expire 250 ms after the last one, as the laptop client does. The relay zeroes the car on expiry and sends STOP and BYE when the control channel closes.
  * Remote speed cap: configurable, default 50% of the car's existing cap.
  * **Video age gate:** if no fresh frame for 1 s, the relay zeroes motion and the page shows "no video" until frames resume and the operator re-arms.
  * Setpoints are validated and rate-limited in the relay before encoding; arm needs an explicit page action.
* **Signalling:** one HTTPS POST of the SDP offer to the relay, one answer back. No third-party signalling or TURN service; ICE uses the tailnet addresses.
* **Camera:** the relay opens one upstream MJPEG connection (the camera serves two clients at most) and drops frames for slow viewers.

## Impact

* New: `apps/relay/` (Python), `apps/web/` (static page), a NixOS service module for blackbox in `~/mycfg` (separate repository), new capability spec `web-remote-control`.
* Modified: none of the accepted specs; the relay is a UDP controller under the existing contract.
* Dependencies to add to the project shell: `aiohttp`, `aiortc`.

## Open items

* **OPEN: latency targets.** Candidate bounds: control round trip p95 under 150 ms on a direct Tailscale path; video glass-to-glass under 500 ms. Settled by measurement on the tailnet from a phone on mobile data; blocks acceptance, not the first build.
* **OPEN: DERP-relayed paths.** If Tailscale falls back to a relay (TCP-like behaviour), control latency may degrade. Settled by the same measurement; the relay reports the path type if the API allows.
* **OPEN: blackbox network.** Its cable was down when tested (Wi-Fi only), so the LAN hop to the car and camera is wireless. A DHCP reservation and cable are Todor's to arrange.
* **OPEN: camera board.** The camera spike is ESP-IDF C, announced as `rovi-cam.local`, with a 9-21 KB/frame MJPEG stream of 11-13 fps in the evening and up to ~26 fps in daylight with the sensor clock at 24 MHz (see `experiments/rovi-m9-camera-stream/MILESTONE.md`, PR #144), and a ribbon routed away from the antenna. Whether it becomes product firmware, or merges with the car board, is outside this change.
