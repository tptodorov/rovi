# Camera frame period is bistable (2027-01-02)

Relay on blackbox, camera board `rovi-cam` (OV5640, firmware `exp/camera-stream-throughput`: capture on core 1, stream on core 0). Measured with `observe frames` and the board's `/status` and `/bench`.

| Observation | Result |
| --- | --- |
| Frame gap through the relay | Either ~38 ms (~24 fps) or ~75 ms (~13.5 fps); each state lasted minutes to hours |
| Board `cap` counter vs frames sent, slow mode | Both 13.4 fps: the board captures at the slow rate, the network is not the limit |
| `/bench` (capture only, relay stopped), slow mode | 13.7 fps, worst gap 75 ms: the slow mode exists without streaming |
| Night mode (`/set?night=0/1`) toggled six times | No change in either state |
| Manual exposure 100 / 300 / 600 vs auto | No change (slow in all) |
| `xclk=24` re-applied six times | No change |
| Sensor registers in fast and slow state (VTS 0x380e/f = 984, exposure 0x3501/2, gain 0x350a/b, extra lines 0x350c/d = 0) | Identical, so the sensor's own timing registers do not show the difference |
| Laptop over the tailnet (direct path, 5 ms ping) | 13.5 fps, same as the camera: the earlier ~7 fps no longer reproduces |

## Follow-up (same day, later)

The light theory was wrong. A two-hour log (frame rate and brightness every 20 s) showed about ten fast bursts of 20–40 s with the scene equally dark in both modes (mean luma 21–33), and a lit scene later stayed slow too.

| Test | Result |
| --- | --- |
| Raw VSYNC interrupts counted in the camera driver (local diagnostic patch, reverted) | VSYNC rate equals the capture rate (14.2/s in slow mode). The sensor itself emits a frame every ~75 ms; the ESP is not dropping frames |
| Same VSYNC rate with no stream client (relay stopped) | 12.2/s: independent of streaming and of the relay |
| Boot state | random: a few boots came up fast (25/s) and turned slow within ~20 s, most came up slow |
| Register dump in fast vs slow (0x3000–0x3040, 0x3500–0x3510, 0x3800–0x3830, 0x3a00–0x3a26, 0x3c00–0x3c10, 0x4000–0x4060, 0x4300–0x4310, 0x4400–0x4412, 0x4700–0x4740, 0x4800–0x4840, 0x5000–0x5010, 0x5300–0x5310) | Only 0x3c0f differs, and it is a counter-like status register of the flicker detector (it changes on every read) |
| Re-lock kicks: xclk 12–26 MHz and back (8 sequences), sensor standby toggle (6×), banding and auto-detect bits, night mode | No effect |
| xclk fixed at an integer divisor of 80 MHz (20, 16 MHz) | Still half rate (11 and 9 fps, nominal 21 and 17) |
| Manual exposure and gain combinations | Rate jumps to 24–27 fps for a few seconds after a write, then falls back; a hold of 90 s at manual exposure 300 / auto gain alternated between 13 and 24 fps window by window |

Conclusion: the sensor flips between its nominal frame rate and exactly half of it, and nothing settable through the camera driver (clock, exposure, gain, banding, night mode, standby) holds it at the nominal rate. Open: a sensor PLL or JPEG-output interaction that the register dump does not show. Practical effect is the ~35 ms average latency cost noted above; control latency otherwise is in the stand results (`2027-01-02-stand-scenarios.md`).
