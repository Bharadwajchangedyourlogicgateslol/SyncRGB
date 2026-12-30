
from __future__ import annotations

import socket
from typing import Tuple

from .base import OutputDevice, OutputFatalError

class WledOutput(OutputDevice):
    name = "wled"

    def __init__(self, *, host: str, port: int = 21324, num_leds: int = 30, layout: str = "spatial"):
        if not host:
            raise OutputFatalError("WLED backend requires --wled-ip <address>.")
        self.host = host.strip()
        self.port = int(port)
        self.num_leds = max(1, min(490, int(num_leds)))
        self.wants_grid = (layout == "spatial") and (self.num_leds > 1)
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def grid_hint(self) -> Tuple[int, int]:
        return (1, self.num_leds)

    def _send_raw(self, rgb_bytes: bytes, timeout_sec: int = 2) -> bool:
        try:
            self._sock.sendto(bytes((2, timeout_sec)) + rgb_bytes, (self.host, self.port))
            return True
        except OSError:
            return False

    def send_solid(self, r: int, g: int, b: int) -> bool:
        return self._send_raw(bytes((r & 0xFF, g & 0xFF, b & 0xFF)) * self.num_leds)

    def send_grid(self, grid, fallback_rgb: Tuple[int, int, int]) -> bool:
        import numpy as np

        row_avg = np.rint(grid.mean(axis=0)).astype(np.uint8)
        gw = row_avg.shape[0]
        buf = bytearray(self.num_leds * 3)
        for i in range(self.num_leds):
            px = row_avg[min(gw - 1, (i * gw) // self.num_leds)]
            off = i * 3
            buf[off], buf[off + 1], buf[off + 2] = int(px[0]), int(px[1]), int(px[2])
        return self._send_raw(bytes(buf))

    def close(self) -> None:
        try:
            self._send_raw(b"\x00" * (self.num_leds * 3), timeout_sec=1)
        finally:
            self._sock.close()
