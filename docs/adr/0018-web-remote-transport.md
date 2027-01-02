---
status: accepted
---

# Web remote control: data channels for control, MJPEG over HTTPS for video, Tailscale only

Todor wants to drive the Rovi from a browser anywhere, with live video ([proposal](../../openspec/changes/add-web-remote-controller/proposal.md)). We decided (2026-12-27):

* **A relay on blackbox** serves the page and talks to the car as an ordinary UDP controller (ADR-0004, the existing session rules). No firmware change.
* **Control over WebRTC data channels.** Setpoints use an unordered channel with no retransmission, so a lost setpoint is replaced by the next, as on UDP. Arm, stop and mode use a separate reliable channel.
* **Video as MJPEG over HTTPS**, proxied by the relay from the camera board, same origin as the page. A video stall cannot delay control.
* **Access only through Tailscale**: the relay listens on loopback behind `tailscale serve`; on blackbox a dedicated tailnet node (`rovi-blackbox`) serves it over HTTPS, because the host's own HTTPS serve ports are taken. It may instead listen on its own tailnet address over plain HTTP (WireGuard already encrypts). The login comes from `tailscale whois` of the connecting address, and the `Tailscale-User-Login` header is trusted only from loopback. It is checked against an allow-list. Nothing is opened to the internet or the LAN.
* **Python first** (`aiohttp`, `aiortc`) on the teleop session code; revisit when the shared Rust client (#108) exists.

## Considered options

* **WebSocket relay.** Rejected for control: TCP head-of-line blocking freezes control behind one lost packet on a poor link.
* **WebRTC for video too.** Deferred: needs transcoding MJPEG on blackbox. The page's control code does not change if video moves later.
* **ROS bridge (`rosbridge`, `web_video_server`).** Rejected: video would need to become ROS images and ROS software would sit at every layer for a browser job.

## Consequences

* If Tailscale falls back to a relayed path (DERP), control latency rises; the page shows the path type when it can be read, and the bench measures it (task 7 of the change).
* The relay is one more UDP controller: BLE takes the car from it, and a relay crash leaves the car to its lease.
* Blackbox must be up and every controller needs Tailscale.
