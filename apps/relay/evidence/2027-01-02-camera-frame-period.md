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

It flipped fast to slow by itself once while watched. The scene was dark (mean luma ~38 of 255) in every slow period seen today. Earlier notes (MILESTONE.md) saw fast frames in daylight and slow in the evening, so light is the lead suspect. Next: log `observe frames` over time with brightness, then test a lit scene.

Effect on control: the slow mode adds about 35 ms on average to command-to-pixel latency (half of one extra frame period) and raises the release-to-still time by the same amount.
