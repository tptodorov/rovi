#!/usr/bin/env bash
# Build in the ESP-IDF container; Wi-Fi settings come from gopass (never printed). ROVI_NOCAM=1 builds without the camera.
cd "$(dirname "$0")/.." && zsh -ic 'secenv env/rovi/home; podman run --rm -v "$PWD":/project:Z -w /project -e ROVI_HOME_SSID -e ROVI_HOME_PASSWORD -e ROVI_NOCAM -e ROVI_XCLK -e ROVI_CAM_OFF_AFTER -e ROVI_CAM_CORE -e ROVI_AP docker.io/espressif/idf:v5.5 idf.py build 2>&1 | rg -v "DWIFI_PASS|^\[[0-9]+/" | rg -i "error|fatal|build complete|binary size" | cut -c1-200; true'
