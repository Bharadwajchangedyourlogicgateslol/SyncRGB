from __future__ import annotations

import argparse
import ctypes
from ctypes import wintypes
import signal
import sys
import time
from typing import Tuple

from .color import ColorConfig, parse_hex_color
from .outputs.base import AsyncOutputWriter, OutputDevice, OutputFatalError

OFF_POLL_SEC = 0.50
ON_POLL_SEC = 0.15


def _acquire_single_instance_mutex():
    if sys.platform != "win32":
        return None, True
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    k32.CreateMutexW.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.CloseHandle.restype = wintypes.BOOL

    handle = k32.CreateMutexW(None, False, "Local\\SyncRGB_Singleton")
    if not handle:
        return None, True
    if ctypes.get_last_error() == 183:
        k32.CloseHandle(handle)
        return None, False
    return (k32, handle), True


def _release_mutex(mutex_obj) -> None:
    if mutex_obj is not None:
        k32, handle = mutex_obj
        k32.CloseHandle(handle)


def _enable_windows_ansi() -> None:
    if sys.platform != "win32" or sys.stdout is None:
        return
    try:
        k32 = ctypes.windll.kernel32
        handle = k32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if k32.GetConsoleMode(handle, ctypes.byref(mode)):
            k32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


def _resolve_output_names(args: argparse.Namespace) -> list[str]:
    raw = args.output.strip().lower()
    if raw != "auto":
        return [part.strip() for part in raw.split(",") if part.strip()]

    chosen: list[str] = []
    from .outputs.asus_tuf import AsusTufOutput
    if AsusTufOutput.is_available():
        chosen.append("asus_tuf")

    from .outputs.openrgb_out import find_openrgb_binary, is_server_listening
    if is_server_listening(args.openrgb_host, args.openrgb_port):
        chosen.append("openrgb")
    elif not chosen and not args.no_openrgb_autostart and find_openrgb_binary():
        chosen.append("openrgb")

    return chosen


def _instantiate_outputs(names: list[str], args: argparse.Namespace) -> list[OutputDevice]:
    devices: list[OutputDevice] = []
    try:
        for name in names:
            if name == "asus_tuf":
                from .outputs.asus_tuf import AsusTufOutput
                devices.append(AsusTufOutput(save_to_bios=args.bios_apply))
            elif name == "openrgb":
                from .outputs.openrgb_out import OpenRgbOutput
                devices.append(
                    OpenRgbOutput(
                        host=args.openrgb_host,
                        port=args.openrgb_port,
                        device_filter=args.openrgb_devices,
                        layout=args.layout,
                        auto_launch=not args.no_openrgb_autostart,
                    )
                )
            elif name == "wled":
                from .outputs.wled import WledOutput
                devices.append(
                    WledOutput(host=args.wled_ip, port=args.wled_port, num_leds=args.leds, layout=args.layout)
                )
            elif name == "adalight":
                from .outputs.adalight import AdalightOutput
                devices.append(
                    AdalightOutput(port=args.serial_port, baud=args.baud, num_leds=args.leds, layout=args.layout)
                )
            elif name == "web":
                from .outputs.web_server import WebServerOutput
                devices.append(WebServerOutput(host=args.web_host, port=args.web_port, quiet=args.quiet))
            else:
                raise OutputFatalError(
                    f"Unknown output '{name}'. Choose from: auto, asus_tuf, openrgb, wled, adalight, web"
                )
    except Exception:
        for d in devices:
            try:
                d.close()
            except Exception:
                pass
        raise
    return devices


def _run_active_session(output_names: list[str], args: argparse.Namespace, is_running, check_standby: bool) -> str:
    import numpy as np
    from .capture import ScreenCapturer
    from .color import ColorPipeline, Grid2DPipeline

    devices = _instantiate_outputs(output_names, args)
    capturer = ScreenCapturer(backend=args.capture, monitor_idx=args.monitor, fps=args.fps)

    cfg = ColorConfig(
        mode=args.mode,
        crop_ratio=args.crop,
        step=args.step,
        saturation=args.saturation,
        tonemap_gain=args.gain,
        gamma=args.gamma,
        dark_threshold=args.dark_threshold,
        normalize=args.normalize,
        response_tau=args.tau,
        led_gamma=args.led_gamma,
    )
    solid_pipe = ColorPipeline(cfg)

    need_grid = (args.layout == "spatial") and any(d.wants_grid for d in devices)
    if need_grid:
        hints = [d.grid_hint() for d in devices if d.wants_grid]
        grid_rows = max(6, max(h[0] for h in hints))
        grid_cols = max(24, max(h[1] for h in hints))
        grid_pipe = Grid2DPipeline(grid_rows, grid_cols, cfg, reverse=args.reverse)
    else:
        grid_pipe = None

    writers = [AsyncOutputWriter(d) for d in devices]
    last_solid: dict[int, Tuple[int, int, int]] = {}
    last_grid: dict[int, object] = {}

    interval = 1.0 / max(1, args.fps)
    last_pwr_check = last_print = 0.0
    stat_start = start_time = time.perf_counter()
    frames = 0
    fps_est = 0.0
    reason = "exit"
    exit_rgb = parse_hex_color(args.exit_color) if args.exit_color else None

    if not args.quiet and sys.stdout is not None:
        layout_tag = f"spatial ({grid_pipe.rows}x{grid_pipe.cols})" if grid_pipe else "solid"
        print(
            f"\n[ON] {capturer.backend_name} -> [{', '.join(d.name for d in devices)}] "
            f"| Monitor {args.monitor} | {layout_tag} | Mode: {args.mode}"
        )

    try:
        while is_running():
            t0 = time.perf_counter()
            if args.duration is not None and (t0 - start_time) >= args.duration:
                break

            if check_standby and (t0 - last_pwr_check) >= ON_POLL_SEC:
                last_pwr_check = t0
                if all(d.is_lit() is False for d in devices):
                    reason = "off"
                    break

            frame, order = capturer.read()
            if frame is None:
                time.sleep(0.05)
                continue

            sr, sg, sb = solid_pipe.process_frame(frame, channel_order=order, now=t0)
            grid = grid_pipe.process_frame(frame, channel_order=order, now=t0) if grid_pipe else None

            for idx, w in enumerate(writers):
                if grid is not None and w.device.wants_grid:
                    prev_g = last_grid.get(idx)
                    if prev_g is None or int(np.max(np.abs(grid.astype(np.int16) - prev_g.astype(np.int16)))) >= args.threshold:
                        w.submit_grid(grid, (sr, sg, sb))
                        last_grid[idx] = grid
                else:
                    prev = last_solid.get(idx)
                    if prev is None or (
                        max(abs(sr - prev[0]), abs(sg - prev[1]), abs(sb - prev[2])) >= args.threshold
                        or ((sr, sg, sb) == (0, 0, 0) and prev != (0, 0, 0))
                    ):
                        w.submit_solid(sr, sg, sb)
                        last_solid[idx] = (sr, sg, sb)

            frames += 1
            now = time.perf_counter()
            if (now - stat_start) >= 0.5:
                fps_est = frames / (now - stat_start)
                stat_start = now
                frames = 0

            if not args.quiet and sys.stdout is not None and (now - last_print) >= 0.10:
                last_print = now
                swatch = "   " if args.no_ansi else f"\033[48;2;{sr};{sg};{sb}m    \033[0m"
                sys.stdout.write(f"\r{swatch} #{sr:02x}{sg:02x}{sb:02x}  {fps_est:4.1f} fps   ")
                sys.stdout.flush()

            sleep_time = interval - (time.perf_counter() - t0)
            if sleep_time > 0.001:
                time.sleep(sleep_time)
    finally:
        capturer.close()
        for w in writers:
            w.close(exit_color=(exit_rgb if reason == "exit" else None))

    return reason


def run(args: argparse.Namespace) -> int:
    _enable_windows_ansi()
    if args.exit_color:
        parse_hex_color(args.exit_color)

    mutex_obj = None
    if not args.allow_multiple:
        mutex_obj, is_first = _acquire_single_instance_mutex()
        if not is_first:
            if not args.quiet and sys.stdout is not None:
                print("SyncRGB is already running (pass --allow-multiple to override).")
            return 0

    running = True

    def _stop(_sig, _frm):
        nonlocal running
        running = False

    signal.signal(signal.SIGINT, _stop)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _stop)

    try:
        output_names = _resolve_output_names(args)
        if not output_names:
            if sys.stderr is not None:
                print(
                    "No local RGB keyboard backend found.\n"
                    "  - Non-ASUS-TUF keyboards (Razer, Logitech, Corsair, ROG, MSI, Lenovo, Keychron...):\n"
                    "    Install OpenRGB (https://openrgb.org/) — SyncRGB auto-launches it locally!\n"
                    "  - Phone/tablet browser lamp: python -m syncrgb --output web\n"
                    "  - WLED / Arduino strips: --output wled --wled-ip <IP>  or  --output adalight",
                    file=sys.stderr,
                )
            return 1

        use_standby = (not args.no_standby) and (output_names == ["asus_tuf"])
        if not use_standby:
            _run_active_session(output_names, args, lambda: running, check_standby=False)
            return 0

        from .outputs.asus_tuf import AsusTufOutput

        printed_off = warned_none = False
        while running:
            level = AsusTufOutput.probe_brightness()
            if level is None:
                if not warned_none and not args.quiet and sys.stderr is not None:
                    print("Warning: Could not read backlight brightness; retrying...", file=sys.stderr)
                    warned_none = True
                time.sleep(OFF_POLL_SEC)
                continue

            warned_none = False
            if level == 0:
                if not printed_off and not args.quiet and sys.stdout is not None:
                    print("[OFF] Backlight is off — capture closed, sleeping.")
                    printed_off = True
                time.sleep(OFF_POLL_SEC)
                continue

            printed_off = False
            if _run_active_session(output_names, args, lambda: running, check_standby=True) == "exit":
                break
            time.sleep(OFF_POLL_SEC)
    except OutputFatalError as exc:
        if sys.stderr is not None:
            print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        _release_mutex(mutex_obj)
        if not args.quiet and sys.stdout is not None:
            print("\nStopped.")
    return 0