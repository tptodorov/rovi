# Web Remote Controller Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A relay on blackbox plus a static web page that let one authorized operator drive the Rovi from a browser anywhere on the tailnet, with live MJPEG video, stopping the car whenever operator, link or video is lost.

**Architecture:** A pure, I/O-free state machine (`apps/relay/machine.py`) decides every car-bound message from timed inputs. Thin drivers wrap it: a UDP driver on the existing teleop `Session`, an MJPEG proxy, and an `aiohttp`/`aiortc` server with two WebRTC data channels. The page is static JS served by the relay.

**Tech Stack:** Python 3.14 (`nix-shell`), `aiohttp`, `aiortc`, `rovi_protocol` binding, plain JS + Chromium tests (as `apps/iphone`), `unittest`.

**Spec:** `openspec/changes/add-web-remote-controller/` (`proposal.md`, `design.md`, `specs/web-remote-control/spec.md`, `tasks.md`). Host work only: tasks 1-5 there. Deploy (6) and physical runs (7) are out of this plan and need Todor's separate go.

## Global Constraints

* Hold-to-drive expiry **250 ms**; zero setpoints sent to the car within that; STOP + BYE within **500 ms** of control channel close.
* Car tick **50 ms**; echo every **250 ms**, reply timeout **500 ms** (as `apps/teleop`); lease at least 500 ms, claim window at least 1000 ms (`rp.meets_client_minimum`).
* Setpoint values in **-1..1**; relay discards malformed, out-of-range, unknown-field, stale-`seq`, or faster than **100/s**.
* Remote speed fraction default **0.5** of the car's advertised `max_vx`, `max_vy`, `max_wz`; never above them.
* Video age gate **1 s** (relay clock only); upstream reconnect within **5 s**; one upstream camera connection.
* Channels: `ctl` unordered, `maxRetransmits: 0`; `cmd` reliable ordered. JSON messages as in design D2.
* ARM only after explicit `arm`, with fresh video and a live zero-motion stream; STOP always sent at once and needs a fresh arm.
* No third-party scripts in the page. Relay listens on localhost only; access by `Tailscale-User-Login` against `ROVI_RELAY_ALLOW`.
* Test-first for every behaviour; strict `rtk npm run spec:check` must stay green; run Python as `nix-shell --run 'python3 -m unittest discover -s apps/relay/tests -t . -v'`.
* Prefix shell commands with `rtk`. Never touch the laptop's network; no flashing, no motor runs.

## Review Focus

* A setpoint with `NaN`, `inf`, a string, a boolean or a huge float must be discarded and must not renew the hold (Task 2).
* Clock steps backwards or two events share a timestamp: hold and gate deadlines must not extend or wrap (Task 2).
* Phone tab hidden or screen locked while a control is held: the page must stop sending and the relay zero within 250 ms (Tasks 2, 6).
* Reconnect storms: close and reopen of the session during arming, or `cmd` channel never opening, must leave the car disarmed with no owner (Tasks 3, 5).
* Camera sends partial, oversized or garbage multipart data: bounded memory, no crash, gate still fires (Task 4).
* A request with a spoofed `Tailscale-User-Login` header reaching a non-localhost listener must be impossible: the server refuses to bind off localhost (Task 5).

## File Structure

| File | Responsibility |
| --- | --- |
| `apps/relay/machine.py` | Pure state machine; no sockets, no clock reads |
| `apps/relay/car.py` | UDP driver: teleop `Session` + socket, feeds/consumes the machine |
| `apps/relay/video.py` | MJPEG upstream task, single-slot store, per-viewer streaming |
| `apps/relay/server.py` | `aiohttp` app: access check, signalling, data channels, `/video`, static files |
| `apps/relay/__main__.py` | Environment config and startup |
| `apps/relay/tests/` | One test module per file above plus `test_integration.py` |
| `apps/web/` | `index.html`, `app.js`, `hold.js`, `style.css`, `tests/` (Chromium) |
| `docs/adr/0018-web-remote-transport.md` | Decision record |
| `apps/relay/README.md` | How to run and test |

---

### Task 1: Decision record, dependencies, skeleton

**Files:**
- Create: `docs/adr/0018-web-remote-transport.md`, `apps/relay/__init__.py`, `apps/relay/tests/__init__.py`, `apps/relay/tests/test_deps.py`
- Modify: `shell.nix` (add `p.aiohttp`, `p.aiortc` to the Python packages), `openspec/changes/add-web-remote-controller/tasks.md` (check 1.2)

**Interfaces:** Produces: importable package `apps.relay`; `aiohttp` and `aiortc` available in `nix-shell`.

- [ ] **Step 1: Write failing test** `test_deps.py::DepsTests::test_imports` asserting `import aiohttp, aiortc, rovi_protocol` succeed.
- [ ] **Step 2: Run it** with the nix-shell command above; expect `ModuleNotFoundError: aiortc`.
- [ ] **Step 3: Add the two packages to `shell.nix`; write ADR-0018** in the existing ADR format (status accepted): hybrid transport (data channels for control, MJPEG over HTTPS for video, Tailscale-only), options A/B/C from the proposal with reasons, consequences (DERP fallback, Python now / Rust client later).
- [ ] **Step 4: Run test** (new `nix-shell`); expect PASS. Run `rtk npm run spec:check`; expect all pass.
- [ ] **Step 5: Check task 1.2 in `tasks.md`; commit** `feat(relay): ADR-0018 and relay skeleton`.

### Task 2: Pure state machine (`machine.py`)

**Files:** Create `apps/relay/machine.py`, `apps/relay/tests/test_machine.py`.

**Interfaces:** Produces (all times are integer ms from an injected clock; every method returns `list[Action]`):

```python
Action = tuple  # ("send_setpoint", (vx, vy, wz)) | ("send_arm",) | ("send_stop",) | ("send_bye",)
                # | ("send_mode", "home"|"car") | ("notify", dict)   # dict has "t" and a "reason" where refused
class Machine:
    def __init__(self, *, fraction=0.5, hold_ms=250, gate_ms=1000, max_rate_hz=100): ...
    def on_caps(self, caps) -> None            # caps has max_vx, max_vy, max_wz
    def on_open(self, now) -> list[Action]     # control session opened
    def on_close(self, now) -> list[Action]    # -> zero, stop, bye
    def on_setpoint(self, now, msg: dict) -> list[Action]   # msg: {"t":"sp","seq":int,"vx","vy","wz"}
    def on_command(self, now, msg: dict) -> list[Action]    # t in arm|stop|mode
    def on_video(self, now) -> None            # a frame arrived
    def on_car_status(self, now, status) -> list[Action]    # status.state, .reason
    def on_car_lost(self, now, reason: str) -> list[Action] # takeover, timeout
    def tick(self, now) -> list[Action]        # every 50 ms
    state: str                                  # "idle" | "disarmed" | "armed"
    rejected: int                               # discarded-setpoint counter
```

- [ ] **Step 1: Write failing tests** in `test_machine.py` (fake clock = the `now` arguments), one test per line, each asserting exact actions:
  `test_scales_by_fraction` (caps max_vx=0.1, setpoint vx=1.0 armed → `("send_setpoint",(0.05,0,0))`); `test_never_exceeds_car_limit` (fraction 2.0 still ≤ cap); `test_rejects_invalid` for `nan`, `inf`, `"1"`, `True`, `1.0001`, unknown field, missing field → `rejected` increments and hold not renewed; `test_stale_seq_discarded`; `test_rate_limit_100_per_second`; `test_hold_expires_at_250ms` (tick at +250 → zero setpoint, not before +249); `test_backwards_clock_does_not_extend_hold`; `test_close_sends_zero_stop_bye`; `test_arm_refused_without_video` → notify reason `no-video`; `test_arm_requires_zero_stream_and_explicit_command`; `test_stop_always_sent_and_disarms_needs_new_arm`; `test_video_gate_at_1000ms_zeroes_and_disarms`; `test_resume_needs_fresh_video_and_new_arm`; `test_takeover_ends_session_notify_owner_lost_no_reclaim`; `test_mode_only_when_disarmed` (armed → notify `not-disarmed`, nothing sent).
- [ ] **Step 2: Run them**; expect `ImportError`/FAIL on every test.
- [ ] **Step 3: Implement the class above** in `machine.py` with the constants as defaults. Validation is a single `_valid(msg)` helper using `math.isfinite` and `type(v) in (int, float)` (so booleans fail).
- [ ] **Step 4: Run tests**; expect all PASS.
- [ ] **Step 5: Commit** `feat(relay): pure control state machine`. Check task 2.1 in `tasks.md`.

### Task 3: UDP car driver (`car.py`)

**Files:** Create `apps/relay/car.py`, `apps/relay/tests/test_car.py`.

**Interfaces:** Consumes: `Machine` (Task 2); `apps.teleop.protocol.Session`, `LinkError`, `ARM`, `STOP`, `MODE`, `HOME`, `CAR_NETWORK`. Produces:

```python
class CarLink:
    def __init__(self, peer: tuple[str,int], machine: Machine, sock, clock, emit): ...
    def claim(self, now) -> None                # HELLO; on ACK -> machine.on_caps
    def apply(self, now, actions: list) -> None # executes machine actions on the socket
    def poll(self, now) -> list                 # reads sock, feeds Session.receive, returns notify dicts
    def cleanup(self, now) -> None              # zero, STOP, BYE within 500 ms
```

- [ ] **Step 1: Write failing tests** with a fake UDP car double (same `Sock` pattern as `apps/teleop/tests/test_runtime.py`): `test_claim_then_caps_reach_machine`; `test_setpoint_stream_every_50ms_while_armed`; `test_echo_every_250ms_timeout_500ms_raises_link_lost` (machine gets `on_car_lost`); `test_busy_reply_notifies_busy`; `test_owner_lost_status_calls_on_car_lost`; `test_cleanup_sends_zero_stop_bye_in_order`.
- [ ] **Step 2: Run**; expect FAIL (module missing).
- [ ] **Step 3: Implement `CarLink`** delegating framing and validation to `Session`; map actions to `Session.setpoint`, `Session.control(ARM|STOP|MODE, ...)`, `Session.bye`.
- [ ] **Step 4: Run**; expect PASS.
- [ ] **Step 5: Sim-car check.** Build `apps/simcar` (`cargo build --locked`), start it as `scenarios/conformance.sh` line 24 does (read that line for the argument order), run a script `apps/relay/tests/test_simcar.py` (skipped unless `ROVI_SIMCAR` is set) asserting: claim, arm, 5 setpoints, STOP, BYE against the real sim; and that killing the driver mid-motion makes the sim report `lease-expired` within lease + 50 ms. Run it; expect PASS.
- [ ] **Step 6: Commit** `feat(relay): UDP car driver`. Check task 2.2.

### Task 4: Video proxy (`video.py`)

**Files:** Create `apps/relay/video.py`, `apps/relay/tests/test_video.py`.

**Interfaces:** Produces:

```python
class VideoStore:
    def __init__(self, max_frame_bytes=262144): ...
    def put(self, jpeg: bytes, now_ms: int) -> None
    latest: tuple[int, bytes] | None          # (now_ms, jpeg)
async def pull(url: str, store: VideoStore, clock, on_frame: Callable[[int], None], stop: asyncio.Event) -> None
async def stream_to(request, store, clock) -> web.StreamResponse   # multipart/x-mixed-replace, latest frame only
```

- [ ] **Step 1: Write failing tests** against a fake in-test `aiohttp` MJPEG server: `test_parses_frames_and_calls_on_frame`; `test_garbage_and_oversized_frames_dropped_memory_bounded` (a 10 MB part never held; counter of dropped); `test_slow_viewer_gets_latest_not_backlog`; `test_reconnects_within_5s_after_drop`; `test_single_upstream_connection_for_two_viewers`.
- [ ] **Step 2: Run**; expect FAIL.
- [ ] **Step 3: Implement** the three items. Parse by `Content-Length` of each part; the upstream URL is `http://<camera>:81/stream`; reconnect backoff 1 s.
- [ ] **Step 4: Run**; expect PASS.
- [ ] **Step 5: Commit** `feat(relay): MJPEG proxy`. Check task 4.1.

### Task 5: Server, access check, signalling, channels, wiring

**Files:** Create `apps/relay/server.py`, `apps/relay/__main__.py`, `apps/relay/tests/test_server.py`.

**Interfaces:** Consumes Tasks 2-4. Produces:

```python
def make_app(cfg: Config, machine: Machine, car: CarLink, store: VideoStore, clock) -> web.Application
@dataclass
class Config: allow: frozenset[str]; car: tuple[str,int]; camera_url: str; fraction: float; host="127.0.0.1"; port=8080
# routes: GET / and /static/* (apps/web), POST /offer {sdp,type} -> {sdp,type}, GET /video, GET /status
```

Wiring: a 50 ms task calls `machine.tick`, `machine.on_video` via `pull(..., on_frame=...)`, `car.poll`, and `car.apply`.

- [ ] **Step 1: Write failing tests** with `aiohttp.test_utils` and an `aiortc` client: `test_refused_without_allowed_login` (no header, wrong login → 403 on `/`, `/offer`, `/video`; no claim sent); `test_config_refuses_non_localhost_bind` (`Config(host="0.0.0.0")` raises `ValueError`); `test_second_offer_busy` (409); `test_ctl_channel_is_unordered_no_retransmit_and_cmd_reliable` (inspect negotiated channel options); `test_setpoint_over_ctl_reaches_car_scaled`; `test_close_channel_sends_stop_bye_within_500ms`; `test_cmd_without_open_ctl_cannot_arm`; `test_status_includes_rejected_counter_and_rtt` (rtt from an echo through the fake car).
- [ ] **Step 2: Run**; expect FAIL.
- [ ] **Step 3: Implement** `make_app` and `__main__` (environment: `ROVI_RELAY_ALLOW` comma list, `ROVI_CAR`, `ROVI_CAMERA`, `ROVI_RELAY_FRACTION`). Identity comes from the `Tailscale-User-Login` header only.
- [ ] **Step 4: Run**; expect PASS.
- [ ] **Step 5: Commit** `feat(relay): server, access check and data channels`. Check tasks 3.1, 3.2, 4.2.

### Task 6: Web page (`apps/web`)

**Files:** Create `apps/web/index.html`, `app.js`, `hold.js`, `style.css`, `tests/page.test.mjs`, `package.json` (Playwright/Chromium as in `apps/iphone/package.json`).

**Interfaces:** Consumes the relay protocol of Task 5. Produces `hold.js`: `createHold({send, now, every=50, expiry=250}) -> {press(vector), release(), hide()}` where `hide()` is called on `visibilitychange` and stops sending.

- [ ] **Step 1: Write failing browser tests** against a fake relay (HTTP + fake data channels): `test_hold_sends_20hz_while_pressed_and_stops_on_release`; `test_hidden_tab_stops_sending`; `test_arm_button_sends_arm_on_cmd`; `test_stop_button_always_enabled`; `test_no_video_badge_when_frame_age_over_1s`; `test_shows_rtt_and_last_reported_when_disconnected`; `test_mode_buttons_disabled_while_armed`; `test_no_third_party_scripts` (all `<script src>` are same-origin).
- [ ] **Step 2: Run** (`npm test` in `apps/web` under `nix-shell`); expect FAIL.
- [ ] **Step 3: Implement** the page: connect (POST `/offer`), `ctl` at about 20 Hz from the hold interpreter, `cmd` buttons, `<img src="/video">`, readouts per the spec's Status requirement.
- [ ] **Step 4: Run**; expect PASS.
- [ ] **Step 5: Commit** `feat(web): remote controller page`. Check task 3.3.

### Task 7: Integration run and docs

**Files:** Create `apps/relay/tests/test_integration.py`, `apps/relay/README.md`, `apps/relay/evidence/2026-12-27-host-run.md`. Modify root `README.md` (component table) and `openspec/changes/add-web-remote-controller/tasks.md` (check 4.2, 5.1).

- [ ] **Step 1: Write the integration test** (skipped unless `ROVI_SIMCAR`): relay + sim car + fake MJPEG camera + Chromium page: drive, release, STOP, tab close, kill relay, stall camera; each leaves the sim car stopped (assert via sim status), and video-stall disarms.
- [ ] **Step 2: Run it**; expect PASS and save the console output with round-trip and frame-age readouts to the evidence file.
- [ ] **Step 3: Write `apps/relay/README.md`** (how to run, environment, `tailscale serve` command, test commands, safety summary) and add one row to the root README component table.
- [ ] **Step 4: Run the whole suite** (`unittest discover` for `apps/relay` and `apps/teleop`, `npm test` in `apps/web`, `rtk npm run spec:check`); expect all pass.
- [ ] **Step 5: Commit** `docs(relay): README, host evidence`. Stop here: deploy and physical runs need Todor's go.

## Self-Review

* **Spec coverage:** access (T5); single session and takeover (T2, T3, T5); channels and validation (T2, T5); hold expiry (T2, T5, T6); speed limit (T2); arm/stop (T2, T6); video and gate (T4, T2, T6); status and latency (T5, T6); fail-safe (T3 sim-car kill, T7); mode (T2, T6). Deploy and physical runs are spec tasks 6-7, excluded by design.
* **Types:** `Machine`, `CarLink`, `VideoStore`, `Config`, `createHold` names and signatures match across tasks; machine action tuples are the only coupling between T2 and T3.
* **Proportion:** each task lists tests and signatures, not bodies.
