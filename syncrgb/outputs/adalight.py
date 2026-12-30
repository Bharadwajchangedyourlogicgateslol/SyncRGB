
from __future__ import annotations

import time
from typing import Tuple

from .base import OutputDevice, OutputFatalError

def _make_header(num_leds: int) -> bytes:
    cnt = num_leds - 1
    hi, lo = (cnt >> 8) & 0xFF, cnt & 0xFF
    return bytes((0x41, 0x64, 0x61, hi, lo, hi ^ lo ^ 0x55))

class AdalightOutput(OutputDevice):
    name = "adalight"

    def __init__(self, *, port: str = "auto", baud: int = 115200, num_leds: int = 16, layout: str = "spatial"):
        try:
            import serial
            import serial.tools.list_ports
        except ImportError as exc:
            raise OutputFatalError("pyserial is not installed. Run: pip install pyserial") from exc

        self.num_leds = max(1, min(65536, int(num_leds)))
        self.wants_grid = (layout == "spatial") and (self.num_leds > 1)
        self._header = _make_header(self.num_leds)
        resolved = self._find_port(port, serial.tools.list_ports.comports())
        try:
            self._ser = serial.Serial(resolved, int(baud), timeout=0, write_timeout=0.1)
        except Exception as exc:
            raise OutputFatalError(f"Could not open serial port {resolved}: {exc}") from exc
        time.sleep(1.8)

    def grid_hint(self) -> Tuple[int, int]:
        return (1, self.num_leds)

    @staticmethod
    def _find_port(requested: str, ports) -> str:
        if requested != "auto":
            return requested
        if not ports:
            raise OutputFatalError("No USB serial ports detected.")
        keywords = ("CH340", "CP210", "ARDUINO", "USB SERIAL", "FTDI", "USB-SERIAL")
        for p in ports:
            desc = f"{p.description} {p.manufacturer or ''}".upper()
            if any(k in desc for k in keywords):
                return p.device
        if len(ports) == 1:
            return ports[0].device
        raise OutputFatalError(
            f"Multiple serial ports found ({', '.join(p.device for p in ports)}); specify --serial-port."
        )

    def send_solid(self, r: int, g: int, b: int) -> bool:
        try:
            self._ser.write(self._header + bytes((r & 0xFF, g & 0xFF, b & 0xFF)) * self.num_leds)
            return True
        except Exception:
            return False

    def send_grid(self, grid, fallback_rgb: Tuple[int, int, int]) -> bool:
        import numpy as np

        row_avg = np.rint(grid.mean(axis=0)).astype(np.uint8)
        gw = row_avg.shape[0]
        buf = bytearray(self.num_leds * 3)
        for i in range(self.num_leds):
            px = row_avg[min(gw - 1, (i * gw) // self.num_leds)]
            off = i * 3
            buf[off], buf[off + 1], buf[off + 2] = int(px[0]), int(px[1]), int(px[2])
        try:
            self._ser.write(self._header + buf)
            return True
        except Exception:
            return False

    def close(self) -> None:
        try:
            self._ser.write(self._header + (b"\x00" * (self.num_leds * 3)))
        except Exception:
            pass
        try:
            self._ser.close()
        except Exception:
            pass
