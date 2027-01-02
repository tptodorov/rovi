"""Run the relay: ROVI_RELAY_ALLOW=you@example.com ROVI_CAR=192.168.1.50:7777 ROVI_CAMERA=http://cam:81/stream python3 -m apps.relay"""
import asyncio
import ipaddress
import logging
import os
import socket
import time

from aiohttp import web

from apps.relay.car import CarLink
from apps.relay.machine import Machine
from apps.relay.server import Config, make_app
from apps.relay.video import VideoStore


def clock():
    return int(time.monotonic() * 1000)


def main():
    logging.basicConfig(level=logging.INFO)
    cfg = Config.from_env(os.environ)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setblocking(False)
    machine = Machine(fraction=cfg.fraction)
    host, port = cfg.car
    try:
        ipaddress.ip_address(host)
        resolver = None
    except ValueError:  # a name such as rovi-car.local: look it up per session, never on the send path
        async def resolver():
            info = await asyncio.get_running_loop().getaddrinfo(host, port, family=socket.AF_INET, type=socket.SOCK_DGRAM)
            return info[0][4][:2]
    link = CarLink(cfg.car if resolver is None else (None, port), machine, sock, logging.getLogger("car").info, resolver)
    web.run_app(make_app(cfg, machine, link, VideoStore(), clock), host=list(cfg.hosts), port=cfg.port)


if __name__ == "__main__":
    main()
