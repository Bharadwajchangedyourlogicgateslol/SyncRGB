
from __future__ import annotations

import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
from typing import Optional, Tuple

from .base import OutputDevice, OutputFatalError

def is_server_listening(host: str = "127.0.0.1", port: int = 6742, timeout: float = 0.08) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            return s.connect_ex((host, int(port))) == 0
    except OSError:
        return False

def find_openrgb_binary() -> Optional[str]:
    for name in ("OpenRGB", "openrgb"):
        found = shutil.which(name)
        if found:
            return found

    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", "")
        candidates = (
            r"C:\Program Files\OpenRGB\OpenRGB.exe",
            r"C:\Program Files (x86)\OpenRGB\OpenRGB.exe",
            os.path.join(local, "Programs", "OpenRGB", "OpenRGB.exe") if local else "",
            os.path.join(local, "OpenRGB", "OpenRGB.exe") if local else "",
        )
    elif sys.platform == "darwin":
        candidates = ("/Applications/OpenRGB.app/Contents/MacOS/OpenRGB",)
    else:
        candidates = ("/usr/bin/openrgb", "/usr/local/bin/openrgb")

    for path in candidates:
        if path and Path(path).exists():
            return path
    return None

class OpenRgbOutput(OutputDevice):

    name = "openrgb"

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 6742,
        device_filter: str = "keyboard",
        layout: str = "spatial",
        auto_launch: bool = True,
    ):
        try:
            from openrgb import OpenRGBClient
            from openrgb import orgb as _orgb
            from openrgb.utils import DeviceType, RGBColor
        except ImportError as exc:
            raise OutputFatalError(
                "openrgb-python is not installed. Run: pip install openrgb-python"
            ) from exc

        if hasattr(_orgb.OpenRGBClient, "update_plugins"):
            _orgb.OpenRGBClient.update_plugins = lambda _self: None

        self._client_cls = OpenRGBClient
        self._device_type_cls = DeviceType
        self._color_cls = RGBColor
        self.host = host
        self.port = int(port)
        self.device_filter = device_filter.strip()
        self.layout = layout
        self._proc: Optional[subprocess.Popen] = None
        self._client = None
        self._devices = []
        self._zone_plans = []
        self._grid_rows = 1
        self._grid_cols = 1
        self.wants_grid = False
        self._next_reconnect = 0.0

        if auto_launch and self.host in ("127.0.0.1", "localhost") and not is_server_listening(self.host, self.port):
            self._auto_start_local_openrgb()

        if not self._connect():
            self._stop_spawned()
            raise OutputFatalError(
                f"Could not connect to local OpenRGB at {self.host}:{self.port} "
                f"(filter={self.device_filter!r}). Install OpenRGB from https://openrgb.org/ "
                "and close conflicting RGB apps (Synapse / G Hub / iCUE / Aura Sync)."
            )

    def grid_hint(self) -> Tuple[int, int]:
        return (self._grid_rows, self._grid_cols)

    def _auto_start_local_openrgb(self) -> None:
        exe = find_openrgb_binary()
        if not exe:
            return
        kwargs = {
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            self._proc = subprocess.Popen(
                [exe, "--server", "--server-port", str(self.port)],
                **kwargs,
            )
        except Exception:
            self._proc = None
            return

        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                return
            if is_server_listening(self.host, self.port, timeout=0.15):
                return
            time.sleep(0.25)

    def _stop_spawned(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=3.0)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def _select_devices(self, client):
        key = self.device_filter.lower()
        if key == "all":
            return list(client.devices)
        if key == "keyboard":
            kbs = list(client.get_devices_by_type(self._device_type_cls.KEYBOARD))
            if kbs:
                return kbs
            laptop_type = getattr(self._device_type_cls, "LAPTOP", None)
            if laptop_type is not None:
                return list(client.get_devices_by_type(laptop_type))
            return []
        return [d for d in client.devices if key in d.name.lower()]

    def _prepare_mode(self, dev) -> None:
        modes = getattr(dev, "modes", []) or []
        by_name = {m.name.lower(): m for m in modes}
        for preferred in ("direct", "custom", "static"):
            if preferred in by_name:
                try:
                    dev.set_mode(by_name[preferred])
                except Exception:
                    pass
                return

    def _build_zone_plans(self, devices) -> None:
        plans = []
        max_h, max_w = 1, 1
        any_spatial = False

        for dev in devices:
            zones = getattr(dev, "zones", None) or []
            if not zones:
                plans.append(("device_solid", dev, 0, None))
                continue

            for zone in zones:
                z_leds = len(getattr(zone, "leds", ()))
                if z_leds <= 0:
                    continue

                if self.layout == "spatial":
                    mat = getattr(zone, "matrix_map", None) or []
                    mat_h = len(mat)
                    mat_w = max((len(row) for row in mat), default=0)
                    pairs = []
                    if mat_h > 0 and mat_w > 0:
                        for r_idx, row in enumerate(mat):
                            for c_idx, led_idx in enumerate(row):
                                if isinstance(led_idx, int) and 0 <= led_idx < z_leds:
                                    pairs.append((led_idx, (r_idx + 0.5) / mat_h, (c_idx + 0.5) / mat_w))
                    if pairs:
                        max_h = max(max_h, mat_h)
                        max_w = max(max_w, mat_w)
                        any_spatial = True
                        plans.append(("matrix", zone, z_leds, pairs))
                        continue
                    if z_leds > 1:
                        max_w = max(max_w, z_leds)
                        any_spatial = True
                        plans.append(("linear", zone, z_leds, None))
                        continue

                plans.append(("zone_solid", zone, z_leds, None))

        self._zone_plans = plans
        self._grid_rows = max_h
        self._grid_cols = max_w
        self.wants_grid = any_spatial

    def _connect(self) -> bool:
        self._disconnect()
        try:
            client = self._client_cls(
                address=self.host, port=self.port, name="SyncRGB", protocol_version=None
            )
        except Exception:
            self._next_reconnect = time.monotonic() + 2.0
            return False

        devices = self._select_devices(client)
        if not devices:
            if sys.stderr is not None:
                all_names = ", ".join(f"{d.name} ({d.type.name})" for d in client.devices) or "none"
                print(
                    f"[openrgb] No devices matched --openrgb-devices={self.device_filter!r}.\n"
                    f"          Detected: {all_names}",
                    file=sys.stderr,
                )
            try:
                client.disconnect()
            except Exception:
                pass
            self._next_reconnect = time.monotonic() + 2.0
            return False

        for dev in devices:
            self._prepare_mode(dev)

        self._build_zone_plans(devices)
        self._client = client
        self._devices = devices
        return True

    def _disconnect(self) -> None:
        if self._client is not None:
            try:
                self._client.disconnect()
            except Exception:
                pass
            self._client = None
        self._devices = []
        self._zone_plans = []

    def _ensure_connected(self) -> bool:
        if self._client is not None and self._devices:
            return True
        if time.monotonic() < self._next_reconnect:
            return False
        return self._connect()

    def send_solid(self, r: int, g: int, b: int) -> bool:
        if not self._ensure_connected():
            return False
        col = self._color_cls(max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))
        try:
            for dev in self._devices:
                dev.set_color(col, fast=True)
            return True
        except Exception:
            self._disconnect()
            self._next_reconnect = time.monotonic() + 2.0
            return False

    def send_grid(self, grid, fallback_rgb: Tuple[int, int, int]) -> bool:
        if not self._ensure_connected():
            return False
        import numpy as np

        color_cls = self._color_cls
        fb = color_cls(*fallback_rgb)
        gh, gw = grid.shape[:2]
        row_avg = None

        try:
            for kind, target, z_leds, pairs in self._zone_plans:
                if kind == "matrix":
                    colors = [fb] * z_leds
                    for led_idx, fy, fx in pairs:
                        gr = min(gh - 1, int(fy * gh))
                        gc = min(gw - 1, int(fx * gw))
                        px = grid[gr, gc]
                        colors[led_idx] = color_cls(int(px[0]), int(px[1]), int(px[2]))
                    target.set_colors(colors, fast=True)
                elif kind == "linear":
                    if row_avg is None:
                        row_avg = np.rint(grid.mean(axis=0)).astype(np.uint8)
                    colors = []
                    for i in range(z_leds):
                        px = row_avg[min(gw - 1, (i * gw) // z_leds)]
                        colors.append(color_cls(int(px[0]), int(px[1]), int(px[2])))
                    target.set_colors(colors, fast=True)
                else:
                    target.set_color(fb, fast=True)
            return True
        except Exception:
            self._disconnect()
            self._next_reconnect = time.monotonic() + 2.0
            return False

    def close(self) -> None:
        self._disconnect()
        self._stop_spawned()
