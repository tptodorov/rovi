#!/usr/bin/env bash
set -e; cd "$(dirname "$0")/../build"; P=${1:-/dev/ttyACM0}
espflash write-bin -p "$P" 0x0 bootloader/bootloader.bin >/dev/null 2>&1
espflash write-bin -p "$P" 0x8000 partition_table/partition-table.bin >/dev/null 2>&1
espflash write-bin -p "$P" 0x10000 rovi-m9-camera-stream.bin 2>&1 | tail -1
