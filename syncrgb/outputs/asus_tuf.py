
from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import os
import struct
import sys
import time
from typing import Optional

from ..color import parse_hex_color
from .base import OutputDevice, OutputFatalError

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_FILE_SHARE_READ = 0x00000001
_FILE_SHARE_WRITE = 0x00000002
_OPEN_EXISTING = 3
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

_ATKACPI_PATH = r"\\.\ATKACPI"
_IOCTL_ATKACPI = 0x0022240C
_METHOD_DSTS = 0x53545344
_METHOD_DEVS = 0x53564544

_DEVID_TUF_KB = 0x00100056
_DEVID_TUF_KB2 = 0x0010005A
_DEVID_TUF_KB_BRIGHTNESS = 0x00050021
_DSTS_PRESENCE_BIT = 0x00010000

_CMD_APPLY_VOLATILE = 0xB3
_CMD_APPLY_AND_SAVE = 0xB4
_MODE_STATIC = 0x00
_SPEED_SLOW = 0xE1

_LINUX_RGB_PATHS = (
    "/sys/devices/platform/asus-nb-wmi/kbd_rgb_mode",
    "/sys/class/leds/asus::kbd_backlight/kbd_rgb_mode",
)
_LINUX_BRIGHTNESS_PATH = "/sys/class/leds/asus::kbd_backlight/brightness"

class AsusTufOutput(OutputDevice):
    name = "asus_tuf"
    supports_power_state = True
    wants_grid = False

    def __init__(self, *, save_to_bios: bool = False):
        self.save_to_bios = save_to_bios
        self._handle: Optional[int] = None
        self._k32 = None
        self._rgb_devid = _DEVID_TUF_KB
        self._linux_rgb_path: Optional[str] = None
        self._closed = False

        if sys.platform == "win32":
            self._init_windows()
        elif sys.platform.startswith("linux"):
            self._init_linux()
        else:
            raise OutputFatalError(f"asus_tuf backend does not support {sys.platform}.")

    @classmethod
    def is_available(cls) -> bool:
        try:
            dev = cls()
            dev.close()
            return True
        except OutputFatalError:
            return False

    @classmethod
    def probe_brightness(cls) -> Optional[int]:
        dev = cls()
        try:
            return dev.get_brightness()
        finally:
            dev.close()

    def _init_windows(self) -> None:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.DeviceIoControl.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
            wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
        ]
        k32.DeviceIoControl.restype = wintypes.BOOL
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.CloseHandle.restype = wintypes.BOOL

        self._k32 = k32
        handle = k32.CreateFileW(
            _ATKACPI_PATH, _GENERIC_READ | _GENERIC_WRITE,
            _FILE_SHARE_READ | _FILE_SHARE_WRITE, None, _OPEN_EXISTING, 0, None,
        )
        if handle == _INVALID_HANDLE_VALUE or handle is None:
            err = ctypes.get_last_error()
            raise OutputFatalError(
                f"Cannot open {_ATKACPI_PATH} (Win32 error {err}). "
                "Install 'ASUS System Control Interface v3' or use --output openrgb / web."
            )
        self._handle = handle

        st = self._win_dsts(_DEVID_TUF_KB)
        if st is not None and (st & _DSTS_PRESENCE_BIT):
            self._rgb_devid = _DEVID_TUF_KB
            return

        st_alt = self._win_dsts(_DEVID_TUF_KB2)
        if st_alt is not None and (st_alt & _DSTS_PRESENCE_BIT):
            self._rgb_devid = _DEVID_TUF_KB2
            return

        self.close()
        raise OutputFatalError("ASUS TUF RGB interface not present on this device.")

    def _init_linux(self) -> None:
        for path in _LINUX_RGB_PATHS:
            if os.path.exists(path):
                self._linux_rgb_path = path
                return
        raise OutputFatalError("ASUS TUF sysfs interface not found (requires asus-nb-wmi).")

    def _win_call(self, method_id: int, args: bytes) -> Optional[int]:
        if self._handle is None or self._k32 is None:
            raise OutputFatalError("ASUS TUF controller is closed.")
        in_buf = struct.pack("<II", method_id, len(args)) + args
        out_buf = ctypes.create_string_buffer(16)
        returned = wintypes.DWORD(0)
        ok = self._k32.DeviceIoControl(
            self._handle, _IOCTL_ATKACPI, in_buf, len(in_buf),
            out_buf, len(out_buf), ctypes.byref(returned), None,
        )
        if not ok or returned.value < 4:
            return None
        return struct.unpack("<I", out_buf.raw[:4])[0]

    def _win_dsts(self, dev_id: int) -> Optional[int]:
        return self._win_call(_METHOD_DSTS, struct.pack("<I", dev_id))

    def _win_devs(self, dev_id: int, payload: bytes) -> Optional[int]:
        return self._win_call(_METHOD_DEVS, struct.pack("<I", dev_id) + payload)

    def get_brightness(self) -> Optional[int]:
        if sys.platform == "win32":
            val = self._win_dsts(_DEVID_TUF_KB_BRIGHTNESS)
            if val is None or not (val & _DSTS_PRESENCE_BIT):
                return None
            return val & 0x03
        if os.path.exists(_LINUX_BRIGHTNESS_PATH):
            try:
                with open(_LINUX_BRIGHTNESS_PATH, "r", encoding="ascii") as f:
                    return int(f.read().strip())
            except OSError:
                return None
        return None

    def set_brightness(self, level: int) -> bool:
        level = max(0, min(3, int(level)))
        if sys.platform == "win32":
            return self._win_devs(_DEVID_TUF_KB_BRIGHTNESS, struct.pack("<I", 0x80 | level)) == 1
        if os.path.exists(_LINUX_BRIGHTNESS_PATH):
            try:
                with open(_LINUX_BRIGHTNESS_PATH, "w", encoding="ascii") as f:
                    f.write(f"{level}\n")
                return True
            except OSError:
                return False
        return False

    def is_lit(self) -> Optional[bool]:
        level = self.get_brightness()
        return None if level is None else level > 0

    def send_solid(self, r: int, g: int, b: int) -> bool:
        r = max(0, min(255, int(r)))
        g = max(0, min(255, int(g)))
        b = max(0, min(255, int(b)))

        if sys.platform == "win32":
            cmd = _CMD_APPLY_AND_SAVE if self.save_to_bios else _CMD_APPLY_VOLATILE
            packet = bytes((cmd, _MODE_STATIC, r, g, b, _SPEED_SLOW))
            if self._win_devs(self._rgb_devid, packet) == 1:
                return True
            if self._rgb_devid == _DEVID_TUF_KB and self._win_devs(_DEVID_TUF_KB2, packet) == 1:
                self._rgb_devid = _DEVID_TUF_KB2
                return True
            return False

        assert self._linux_rgb_path is not None
        cmd_flag = 1 if self.save_to_bios else 0
        try:
            with open(self._linux_rgb_path, "w", encoding="ascii") as f:
                f.write(f"{cmd_flag} {_MODE_STATIC} {r} {g} {b} 0\n")
        except PermissionError as exc:
            raise OutputFatalError(
                f"Permission denied writing {self._linux_rgb_path}. Configure udev rules (see README)."
            ) from exc
        return True

    def close(self) -> None:
        if not self._closed:
            self._closed = True
            if self._handle is not None and self._k32 is not None:
                self._k32.CloseHandle(self._handle)
                self._handle = None

if __name__ == "__main__":
    p = argparse.ArgumentParser(description="Test ASUS TUF RGB hardware.")
    p.add_argument("--color", type=str)
    p.add_argument("--brightness", type=int, choices=(0, 1, 2, 3))
    p.add_argument("--save", action="store_true")
    a = p.parse_args()
    dev = AsusTufOutput(save_to_bios=a.save)
    try:
        print(f"Brightness: {dev.get_brightness()}")
        if a.brightness is not None:
            print(f"Set brightness: {'OK' if dev.set_brightness(a.brightness) else 'FAILED'}")
        if a.color:
            print(f"Set color: {'OK' if dev.send_solid(*parse_hex_color(a.color)) else 'FAILED'}")
        else:
            for lbl, rgb in (("Red", (255, 0, 0)), ("Green", (0, 255, 0)), ("Blue", (0, 100, 255))):
                t0 = time.perf_counter()
                print(f"  {lbl:5s} -> {'OK' if dev.send_solid(*rgb) else 'FAILED'} ({(time.perf_counter()-t0)*1000:.2f} ms)")
                time.sleep(0.5)
    finally:
        dev.close()
