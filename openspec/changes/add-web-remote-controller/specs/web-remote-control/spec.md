## Purpose

Lets one authorized operator drive the Rovi from a browser anywhere on the Tailscale network, with live camera video, through a relay on the home host that acts as an ordinary UDP controller and stops the car whenever the operator, link or video is lost.

## ADDED Requirements

### Requirement: Authorized access only

The relay SHALL listen only on loopback or its own tailnet address and SHALL serve the page, signalling and video only to a Tailscale login on its allow-list. The login SHALL come from Tailscale (the owner of the connecting tailnet address, or the header of a local `tailscale serve` proxy for loopback connections), never from a header sent by a remote peer. It SHALL open no port to other networks.

#### Scenario: Allowed login

- **WHEN** a browser with an allow-listed Tailscale login requests the page
- **THEN** the page, signalling and video are served (over the WireGuard-encrypted tailnet; plain HTTP is accepted)

#### Scenario: Other login or network

- **WHEN** a request carries a login not on the allow-list, or arrives on a non-Tailscale interface
- **THEN** it is refused and no control session, car claim or video stream starts

### Requirement: Single operator session

The relay SHALL hold at most one control session and SHALL claim the car as a UDP controller only for it. A second session SHALL be refused as busy. If the car is taken over (BLE) or reports BUSY, the relay SHALL end the session and tell the page why.

#### Scenario: Second operator

- **GIVEN** an active control session
- **WHEN** another browser asks to control
- **THEN** it is told the relay is busy and sends nothing to the car

#### Scenario: Takeover by BLE

- **GIVEN** an active session driving over UDP
- **WHEN** a BLE controller takes the car
- **THEN** the session ends, the page shows owner-lost, and the relay does not reclaim until the operator asks

### Requirement: Control channels

The page SHALL send setpoints on an unordered WebRTC data channel with no retransmission and SHALL send arm, stop and mode commands on a separate reliable ordered channel. The relay SHALL discard setpoints that are malformed, out of range, older than the latest received, or faster than 100 per second.

#### Scenario: Lost setpoint

- **WHEN** a setpoint is lost in transit
- **THEN** it is not retransmitted and the next setpoint replaces it

#### Scenario: Invalid setpoint

- **WHEN** a setpoint has a value outside -1 to 1 or an unknown field
- **THEN** it is discarded, does not renew the hold, and a counter in the page-visible status increments

### Requirement: Hold-to-drive expiry

Motion SHALL last only while setpoints keep arriving. The relay SHALL send the car zero motion within 250 ms of the last valid setpoint, and SHALL send STOP and BYE when the control channel closes or the page disconnects.

#### Scenario: Operator lets go

- **GIVEN** the car is armed and moving
- **WHEN** no valid setpoint arrives for 250 ms
- **THEN** the relay streams zero setpoints to the car and the car stops

#### Scenario: Page closed

- **WHEN** the browser tab closes or the control channel drops, or the page is silent (no setpoint or ping) for 3 s
- **THEN** the relay sends zero, STOP and BYE to the car within 500 ms

### Requirement: Remote speed limit

The relay SHALL scale each setpoint to a configured fraction of the car's advertised limits, default 50%, and SHALL never exceed those limits.

#### Scenario: Full stick

- **GIVEN** the default fraction and a car limit of L
- **WHEN** the page sends a setpoint of 1.0
- **THEN** the relay sends 0.5 L to the car

### Requirement: Explicit arm and stop

The relay SHALL send ARM only after an explicit arm command on the reliable channel, only while video is fresh and a valid zero-motion setpoint stream is active. A stop command SHALL always be sent at once and SHALL disarm; it SHALL need another explicit arm.

#### Scenario: Arm without video

- **WHEN** the page asks to arm while no video frame is fresh
- **THEN** the relay refuses with reason no-video and sends no ARM

#### Scenario: Stop while driving

- **GIVEN** the car is armed and moving
- **WHEN** the page sends stop
- **THEN** the car receives STOP, motion ends, and driving needs a new arm

### Requirement: Video feed

The relay SHALL hold one upstream MJPEG connection to the camera and serve it to the page over HTTPS from the same origin, dropping frames for a slow viewer instead of queuing them. The page SHALL show the age of the latest frame.

#### Scenario: Slow viewer

- **WHEN** a viewer reads slower than frames arrive
- **THEN** it receives the latest frame and skips older ones, and relay memory use stays bounded

#### Scenario: Camera restarts

- **WHEN** the upstream connection drops
- **THEN** the relay reconnects within 5 s and the page shows no-video until frames resume

### Requirement: Video age gate

If no camera frame arrives for 1 s, the relay SHALL send the car zero motion, disarm it, and tell the page. Driving SHALL resume only after fresh video and a new explicit arm.

#### Scenario: Video freezes while moving

- **GIVEN** the car is armed and moving
- **WHEN** no frame arrives for 1 s
- **THEN** the car is stopped and disarmed, and the page shows no-video and disarmed

### Requirement: Status and latency display

The page SHALL show the car's Status, ownership and network information as last reported, the measured control round trip from an echo through the relay, the video frame age, and the connection path type when known. Disconnected values SHALL be labelled last-reported.

#### Scenario: Round trip shown

- **WHEN** the control channel is open
- **THEN** the page shows a round trip measured at least once per second, from the page to the car's echo and back

### Requirement: Fail-safe on component loss

Loss of the page, relay, camera or link SHALL leave the car stopped by its own lease. After the relay restarts or reconnects to the car, it SHALL start without an owner and disarmed.

#### Scenario: Relay process dies

- **GIVEN** the car is armed and moving under the relay
- **WHEN** the relay process is killed
- **THEN** the car's lease expires and it stops within the lease plus 50 ms

### Requirement: Network mode commands

While connected and disarmed, the page SHALL offer Home Wi-Fi and Car network and the relay SHALL forward them as the existing UDP mode command. Armed or invalid requests SHALL be ignored with a reason.

#### Scenario: Mode request while armed

- **GIVEN** the car is armed
- **WHEN** the page requests a mode change
- **THEN** nothing is sent to the car and the page shows not-disarmed
