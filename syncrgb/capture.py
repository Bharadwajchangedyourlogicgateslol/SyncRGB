
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from typing import Optional, Tuple

_np = None
_dxcam = None
_mss = None

def _ensure_capture_libs() -> None:
    global _np, _dxcam, _mss
    if _np is None:
        import numpy as np
        _np = np
    if _dxcam is None:
        try:
            import dxcam
            _dxcam = dxcam
        except Exception:
            _dxcam = False
    if _mss is None:
        try:
            import mss
            _mss = mss
        except Exception:
            _mss = False

def _parse_ppm(raw_bytes: bytes):
    pos, length = 0, len(raw_bytes)

    def next_token() -> bytes:
        nonlocal pos
        while pos < length and raw_bytes[pos : pos + 1] in (b" ", b"\t", b"\r", b"\n"):
            pos += 1
        if pos < length and raw_bytes[pos : pos + 1] == b"#":
            while pos < length and raw_bytes[pos : pos + 1] not in (b"\r", b"\n"):
                pos += 1
            return next_token()
        start = pos
        while pos < length and raw_bytes[pos : pos + 1] not in (b" ", b"\t", b"\r", b"\n"):
            pos += 1
        return raw_bytes[start:pos]

    if next_token() != b"P6":
        return None
    w, h, _ = int(next_token()), int(next_token()), next_token()
    if w <= 0 or h <= 0:
        return None
    if pos < length and raw_bytes[pos : pos + 1] in (b" ", b"\t", b"\r", b"\n"):
        pos += 1
    expected = w * h * 3
    data = raw_bytes[pos : pos + expected]
    if len(data) < expected:
        return None
    return _np.frombuffer(data, dtype=_np.uint8).reshape((h, w, 3))

def _resolve_wayland_output(monitor_idx: int) -> Optional[str]:
    try:
        res = subprocess.run(["hyprctl", "monitors", "-j"], capture_output=True, text=True, timeout=2)
        if res.returncode == 0:
            mons = json.loads(res.stdout)
            if 0 <= monitor_idx < len(mons):
                return mons[monitor_idx].get("name")
    except Exception:
        pass
    return None

def _probe_dxcam(monitor_idx: int) -> bool:
    code = (
        "import dxcam; "
        f"kw={{'output_idx':{int(monitor_idx)},'output_color':'BGRA'}}; "
        "try: c=dxcam.create(**kw, processor_backend='numpy')\n"
        "except TypeError: c=dxcam.create(**kw)\n"
        "assert c is not None; "
        "c.start(target_fps=30, video_mode=True); c.get_latest_frame(); c.stop()"
    )
    kwargs = {"capture_output": True, "timeout": 5}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.run([sys.executable, "-c", code], **kwargs).returncode == 0
    except Exception:
        return False

def list_monitors() -> list[dict]:
    _ensure_capture_libs()
    if _mss:
        try:
            mss_factory = getattr(_mss, "MSS", _mss.mss)
            with mss_factory() as sct:
                return [
                    {"index": i, "width": int(m["width"]), "height": int(m["height"]), "is_primary": i == 0}
                    for i, m in enumerate(sct.monitors[1:])
                ]
        except Exception:
            pass
    if sys.platform == "win32" and _dxcam:
        try:
            info = _dxcam.output_info()
            return [
                {
                    "index": int(m.group(1)),
                    "width": int(m.group(2)),
                    "height": int(m.group(3)),
                    "is_primary": m.group(4) == "True",
                }
                for m in re.finditer(
                    r"Output\[(\d+)\]:\s*Res:\((\d+),\s*(\d+)\).*?Primary:(True|False)",
                    info,
                )
            ]
        except Exception:
            pass
    return []

class ScreenCapturer:

    def __init__(self, backend: str = "auto", monitor_idx: int = 0, fps: int = 60):
        _ensure_capture_libs()
        self.monitor_idx = max(0, int(monitor_idx))
        self.fps = max(1, int(fps))
        self.backend_name = ""
        self._dxcam = None
        self._sct = None
        self._mss_monitor = None
        self._grim_cmd = None
        self._none_since: Optional[float] = None
        self._auto_fallback = backend == "auto"

        if backend == "dxcam" or (backend == "auto" and sys.platform == "win32" and _dxcam):
            if (backend == "dxcam" or _probe_dxcam(self.monitor_idx)) and self._init_dxcam():
                return
            if backend == "dxcam":
                raise RuntimeError(f"DXCam failed to initialize on monitor {self.monitor_idx}.")

        if backend == "grim" or (
            backend == "auto"
            and sys.platform.startswith("linux")
            and os.environ.get("WAYLAND_DISPLAY")
            and shutil.which("grim")
        ):
            self._init_grim()
            return

        if backend in ("mss", "auto") and _mss:
            self._init_mss()
            return

        raise RuntimeError("No screen capture backend available (install mss or dxcam).")

    def _init_dxcam(self) -> bool:
        try:
            kwargs = {"output_idx": self.monitor_idx, "output_color": "BGRA"}
            try:
                cam = _dxcam.create(**kwargs, processor_backend="numpy")
            except TypeError:
                cam = _dxcam.create(**kwargs)
            if cam is None:
                return False
            cam.start(target_fps=self.fps, video_mode=True)
            self._dxcam = cam
            self.backend_name = "DXCam (BGRA)"
            return True
        except Exception:
            return False

    def _init_mss(self) -> None:
        mss_factory = getattr(_mss, "MSS", _mss.mss)
        self._sct = mss_factory()
        if len(self._sct.monitors) <= 1:
            raise RuntimeError("No monitors detected by MSS.")
        idx = self.monitor_idx + 1
        if idx >= len(self._sct.monitors):
            idx = 1
        self._mss_monitor = self._sct.monitors[idx]
        self.backend_name = "MSS (BGRA)"

    def _init_grim(self) -> None:
        cmd = ["grim", "-t", "ppm"]
        output_name = _resolve_wayland_output(self.monitor_idx)
        if output_name:
            cmd.extend(["-o", output_name])
        cmd.append("-")
        self._grim_cmd = cmd
        self.backend_name = "Grim (Wayland)"

    def _stop_dxcam(self) -> None:
        if self._dxcam is not None:
            try:
                self._dxcam.stop()
            except Exception:
                pass
            self._dxcam = None

    def read(self) -> Tuple[Optional[object], str]:
        if self._dxcam is not None:
            try:
                frame = self._dxcam.get_latest_frame()
            except Exception:
                frame = None

            if frame is None:
                now = time.perf_counter()
                if self._none_since is None:
                    self._none_since = now
                elif self._auto_fallback and _mss and (now - self._none_since) >= 1.5:
                    self._stop_dxcam()
                    self._init_mss()
                    return self.read()
                return None, "BGRA"

            self._none_since = None
            return frame, "BGRA"

        if self._sct is not None and self._mss_monitor is not None:
            try:
                return _np.asarray(self._sct.grab(self._mss_monitor)), "BGRA"
            except Exception:
                return None, "BGRA"

        if self._grim_cmd is not None:
            try:
                res = subprocess.run(self._grim_cmd, capture_output=True, timeout=1.0)
                if res.returncode == 0 and len(res.stdout) > 20:
                    return _parse_ppm(res.stdout), "RGB"
            except Exception:
                pass
            return None, "RGB"

        return None, "BGRA"

    def close(self) -> None:
        self._stop_dxcam()
        if self._sct is not None:
            try:
                self._sct.close()
            except Exception:
                pass
            self._sct = None

    def __enter__(self) -> "ScreenCapturer":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
