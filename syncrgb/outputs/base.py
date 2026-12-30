
from __future__ import annotations

from abc import ABC, abstractmethod
import threading
from typing import Optional, Tuple

class OutputFatalError(RuntimeError):
    pass

class OutputDevice(ABC):
    name: str = "output"
    supports_power_state: bool = False
    wants_grid: bool = False

    def grid_hint(self) -> Tuple[int, int]:
        return (1, 1)

    def is_lit(self) -> Optional[bool]:
        return True

    @abstractmethod
    def send_solid(self, r: int, g: int, b: int) -> bool:
        pass

    def send_grid(self, grid, fallback_rgb: Tuple[int, int, int]) -> bool:
        return self.send_solid(*fallback_rgb)

    def close(self) -> None:
        pass

class AsyncOutputWriter:

    def __init__(self, device: OutputDevice):
        self.device = device
        self._cond = threading.Condition()
        self._io_lock = threading.Lock()
        self._pending: Optional[Tuple[str, object]] = None
        self._stop = False
        self._error: Optional[Exception] = None
        self._writes = 0
        self._thread = threading.Thread(
            target=self._worker, name=f"SyncRGB-{device.name}", daemon=True
        )
        self._thread.start()

    @property
    def total_writes(self) -> int:
        return self._writes

    def submit_solid(self, r: int, g: int, b: int) -> None:
        with self._cond:
            if self._error is not None:
                raise self._error
            if self._stop:
                return
            self._pending = ("solid", (int(r), int(g), int(b)))
            self._cond.notify()

    def submit_grid(self, grid, fallback_rgb: Tuple[int, int, int]) -> None:
        with self._cond:
            if self._error is not None:
                raise self._error
            if self._stop:
                return
            self._pending = ("grid", (grid, fallback_rgb))
            self._cond.notify()

    def _worker(self) -> None:
        while True:
            with self._cond:
                while self._pending is None and not self._stop:
                    self._cond.wait()
                if self._stop:
                    return
                job = self._pending
                self._pending = None

            if job is None:
                continue
            kind, payload = job
            try:
                with self._io_lock:
                    if kind == "solid":
                        ok = self.device.send_solid(*payload)
                    else:
                        grid, fb = payload
                        ok = self.device.send_grid(grid, fb)
                    if ok:
                        self._writes += 1
            except OutputFatalError as exc:
                with self._cond:
                    self._error = exc
                    self._stop = True
                return
            except Exception:
                continue

    def close(self, exit_color: Optional[Tuple[int, int, int]] = None) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        self._thread.join(timeout=1.5)
        with self._io_lock:
            if exit_color is not None:
                try:
                    self.device.send_solid(*exit_color)
                except Exception:
                    pass
            try:
                self.device.close()
            except Exception:
                pass
