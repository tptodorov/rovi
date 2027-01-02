# Stand scenarios (task 7.2), 2027-01-02

Car on a stand with the wheels off the ground, camera on the wheels (lit room, nobody near the car), relay on blackbox, speed fraction 0.5, vector `0.4,0,0`. Runner: `python3 -m apps.relay.stand <scenario> http://127.0.0.1:8080`. Each run arms, drives for 1.5 s, pulls the trigger, and reports how long the wheels kept turning in the video. "Settled" is the first of two consecutive frames at the quiet baseline, so it includes the camera's own frame delay (about 75 ms per frame in the slow camera mode, see `2027-01-02-camera-frame-period.md`).

| Scenario | Trigger | Result | Limit |
| --- | --- | --- | --- |
| release | setpoints go to zero | wheels settled 285 ms after | 1.0 s |
| STOP | `stop` on the command channel | settled 329 ms; relay disarmed, reason `stop` | 1.0 s |
| tab close | peer connection closed with no STOP from the page | settled 305 ms; the next session connected and armed without a busy lease | 1.0 s |
| relay kill | `SIGKILL` of the relay process while driving | settled within 251 ms (upper bound: a second camera connection, queued before the kill, takes over the video only once the relay's connection dies); systemd restarted the relay and video and car link came back | 1.5 s |
| video freeze | the relay's camera connection is dropped by a firewall rule (owner `rovi-relay`, port 81), page channels stay up | relay disarmed with reason `no-video` 1089 ms after the freeze (gate 1 s); car reported `stopped`; rule removed afterwards, video back | 1.5 s |
| BLE takeover | BLE client connects, then claims with an acknowledged STOP while the web session drives | settled 521 ms and 657 ms (two runs) after the claim; the car status after the claim is `03 01 00`; the relay could claim the car again after the BLE release | 1.0 s |

Notes

* The video-freeze run cannot watch the wheels (the video is what froze), so it judges the relay's own disarm and the car's reported state.
* The first relay-kill run was `INVALID` because the runner judged motion-before-trigger from the takeover video; fixed to use the relay's video before the trigger.
* Every run ended with the car stopped and the relay armable again.
