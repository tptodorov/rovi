# rovi-m9-camera-stream — camera board bench spike

Goal: what the ESP32-S3-CAM (N16R8, OV5640) can stream over Wi-Fi, HTTP MJPEG vs chunked UDP. ESP-IDF 5.5 + `espressif/esp32-camera`; not part of the car firmware. Build `bench/build.sh`, flash `bench/flash.sh`, measure `bench/measure.py http|udp HOST`.

## Results (2026-12-27, home Wi-Fi ch 6, board at 192.168.1.103)

* Board: OV5640 (PID 0x5640), Freenove-style pin map works unchanged.
* **Camera ribbon next to the antenna kills Wi-Fi**: 70–100% ping loss, ~1 s latency while the camera runs; 0% loss with the ribbon moved away. Not USB power (same on battery), not core placement (camera init on core 1 changed nothing), not XCLK (10/20/24 MHz only changed severity).
* After the fix, VGA, ~21 KB JPEG frames: HTTP MJPEG 12–14 fps (~270–300 KB/s); UDP (1200 B chunks, unpaced) 16–20 fps complete frames, 74–90% of frames complete, rest dropped on chunk loss.
* The first `/set` sweep was invalid (my zsh loop passed the arguments wrongly), so the VGA-vs-QVGA and quality numbers above are all effectively VGA q12; redo them.
* The stream now has its own server on port 81 (`/stream`); port 80 serves `/status`, `/snapshot`, `/set` (fs, q, vflip, hmirror, wb, ae, bright, sat). One stream on one server task blocked everything else before.
* Image: 180 degree rotation (vflip+hmirror) gives an upright picture; room is dim and the picture stays purple regardless of wb mode 0 or 3, so it is probably IR leakage or low light, not an AWB setting.
* Not measured: latency glass-to-glass, control-jitter coexistence, range, power.

## Coexistence attempt (2026-12-27): inconclusive, link-limited

* Control stand-in: UDP echo on port 7777 plus `bench/coexist.py` (fixed-rate packets, RTT, loss, worst reply gap).
* Results were erratic and independent of the camera: with video off, 20 Hz was clean (0.6% loss) but 50 Hz lost 24% with the camera initialised and 88% with a no-camera build; 100 Hz lost 20%.
* Cause: the laptop is on `yallo_4704289` (5 GHz) and the board on `devolo-899`, a bridge, so every packet crosses the router and the bridge. Not a valid measurement of the board.
* Needed: a direct link (board as its own AP, laptop joined to it) or a wired client on the same bridge.

## Coexistence, valid runs (2026-12-27)

Control stand-in: UDP echo on port 7777 (C spike, not the Rust control stack), video on the same board (camera init on core 1). Video flow verified by client-side received bytes.

**Direct link** (board as its own AP; laptop joined; video flow not verified in these runs):
50 Hz echo: 0.0% loss, RTT p50 2 / p95 9 ms with no video; with HTTP or UDP video 0.0% loss, p95 31-50 ms, worst reply gap 111-141 ms. 100 Hz with HTTP video: 0.1% loss.

**From blackbox** (Wi-Fi client through router and devolo bridge; video verified, 108-135 KB/s):

| Test | Loss | RTT p50 / p95 / p99 / max (ms) | Worst reply gap |
|---|---|---|---|
| 20/50/100 Hz, no video | 0.0% | 5 / 14-20 / 31-36 / 33-92 | 72-103 ms |
| 50 Hz + HTTP video | 0.0% | 12 / 54 / 76 / 98 | 107 ms |
| 50 Hz + UDP video | 3.3% | 8 / 55 / 596 / 792 | 528 ms |
| 100 Hz + HTTP video | 0.2% | 16 / 127 / 200 / 241 | 90 ms |

Video alone from blackbox (scene gave ~9 KB frames): HTTP 13.4 fps, UDP 18.6 fps with 99% of frames complete.

Reading: video adds tens of ms of control jitter and, with the UDP stream, occasional 0.5 s gaps; control loss stayed at or below 3.3%. Not tested: BLE with video, the Rust firmware, motors, a moving car, range.

## Stream throughput work (2026-12-30), through the relay on blackbox (Wi-Fi), VGA

* Baseline firmware: 8.6–10 fps, p95 frame gap 215–300 ms (direct from the camera 10–13 fps).
* No effect: smaller frames or lower JPEG quality (QVGA 2 KB frames: still ~10.8 fps), `TCP_NODELAY`, one write per frame, 32 KB TCP window, HT20, lower TX power, night mode, shorter manual exposure. Wi-Fi link: RSSI −28 dBm, channel 11, no power save.
* b/g-only mode (no 11n): 2–3 fps. Do not use.
* Frame rate follows the sensor clock (`/set?xclk=<MHz>` at runtime): 10 MHz 5.5 fps, 20 MHz 10.6, 24–26 MHz 24–26 fps with p95 60–80 ms in daylight (3 runs each); 27 MHz and above stalls (max gaps 600–700 ms). The driver sizes the sensor PLL from the clock given at init, so the firmware initialises at 20 MHz and raises the clock to `XCLK_RUN_MHZ` (24) afterwards.
* Evening (20:00–20:15, indoor light): the same firmware gives a steady 11–13.5 fps (frame period 75 ms, p95 ~80 ms, much tighter than before), whatever the frame size or gain. Frame period halves again in daylight, so it depends on light; not resolved. Writing `0x380e/0x380f` (frame height) stalls the stream.
* Camera init and the stream server run on core 1 (`ROVI_CAM_CORE=1`, `STREAM_CORE`), away from Wi-Fi and the control echo on core 0.
* `/status` now reports `rssi`, `chan`, `bw`, `ps`, `txp`; `/set` takes `ps`, `txp`, `bw`, `proto`, `xclk`, `aec`, `aecv`, `agc`, `gain`, `night`, `reg`/`val`/`mask` and `rd`.
* Build note: `podman` lost its local image once, so the ~7.7 GB ESP-IDF image re-downloaded (silent, looks like a hang).

## Green LED (2026-12-31)

* Not controllable from firmware: an all-zero WS2812 frame on GPIO48 and a high/low sweep of every free GPIO (1, 2, 6, 7, 13, 14, 21, 38-42, 47, 48; 2-3 s per level, two passes) changed nothing. It is a hard-wired power LED. To save its few mA, cover it or remove the LED or its series resistor.

## Two-core pipeline (2027-01-01)

Question: does using both cores help? Yes, and it was the missing piece. Everything before (TCP, Wi-Fi, frame size, exposure) was noise around this.

* `/bench?ms=5000` (grabs frames on the board, sends nothing): **19 fps**. `/blob?kb=1024` (raw send): 1.7 MB/s, so 13 KB takes ~8 ms. Neither the sensor path nor the link was the limit.
* The stream itself ran exactly **12.5 fps** (80 ms) whatever the size. With a counter inside a capture task (`/status` `cap`) the capture itself was 12.7 fps while streaming: the stream server and the camera shared core 1 and slowed each other.
* Fix: a capture task on core 1 copies each JPEG into a latest-frame slot (mutex, two PSRAM slots); the stream server runs on core 0 with Wi-Fi/lwip and sends the newest slot. Result through the relay: 10.7, 17.8, 22.1, 22.1, 17.4 fps (p50 41 ms in the fast mode), up from a constant 12.5.
* Still bistable: a run is either ~40 ms per frame or ~80 ms. `fb_count` 3 is worse (locked at 80 ms); 2 stays. Untried: capture task priority, `GRAB_WHEN_EMPTY`.
* The laptop over the tailnet (HTTPS through the relay) still sees ~7 fps with p95 ~200 ms; that path is a separate limit.
* `/bench` and `/blob` stay in the spike as measurement endpoints.
