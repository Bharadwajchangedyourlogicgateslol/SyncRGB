
from __future__ import annotations

import argparse
import sys
from typing import Optional

from . import __version__

def build_startup_args(args: argparse.Namespace) -> list[str]:
    out: list[str] = []
    if args.output != "auto":
        out.extend(["--output", args.output])
    if args.layout != "spatial":
        out.extend(["--layout", args.layout])
    if args.reverse:
        out.append("--reverse")
    if args.mode != "vibrant":
        out.extend(["--mode", args.mode])
    if args.fps != 60:
        out.extend(["--fps", str(args.fps)])
    if args.monitor != 0:
        out.extend(["--monitor", str(args.monitor)])
    if args.openrgb_devices != "keyboard":
        out.extend(["--openrgb-devices", args.openrgb_devices])
    if args.no_openrgb_autostart:
        out.append("--no-openrgb-autostart")
    if args.wled_ip:
        out.extend(["--wled-ip", args.wled_ip, "--leds", str(args.leds)])
    if args.bios_apply:
        out.append("--bios-apply")
    return out

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="syncrgb",
        description="100% local spatial/per-key ambient screen lighting.",
    )
    p.add_argument("--version", action="version", version=f"SyncRGB {__version__}")
    p.add_argument("--output", default="auto", help="auto, asus_tuf, openrgb, wled, adalight, web (comma-separated).")
    p.add_argument("--layout", choices=("spatial", "solid"), default="spatial", help="spatial=2D per-key/zones (default), solid=single color.")
    p.add_argument("--reverse", action="store_true", help="Flip left/right order for reversed strips.")
    p.add_argument("--mode", choices=("vibrant", "average"), default="vibrant", help="Single-zone extraction mode.")
    p.add_argument("--fps", type=int, default=60)
    p.add_argument("--monitor", type=int, default=0)
    p.add_argument("--capture", choices=("auto", "dxcam", "mss", "grim"), default="auto")
    p.add_argument("--list-monitors", action="store_true")

    p.add_argument("--install-startup", action="store_true", help="Enable login auto-start and exit.")
    p.add_argument("--remove-startup", action="store_true", help="Disable login auto-start and exit.")
    p.add_argument("--startup-status", action="store_true", help="Show auto-start status and exit.")

    p.add_argument("--tau", type=float, default=0.08)
    p.add_argument("--saturation", type=float, default=1.45)
    p.add_argument("--gain", type=float, default=1.6)
    p.add_argument("--gamma", type=float, default=0.90)
    p.add_argument("--dark-threshold", type=float, default=10.0)
    p.add_argument("--normalize", action="store_true")
    p.add_argument("--crop", type=float, default=0.12)
    p.add_argument("--step", type=int, default=0)
    p.add_argument("--threshold", type=int, default=2)

    p.add_argument("--bios-apply", action="store_true")
    p.add_argument("--no-standby", action="store_true")
    p.add_argument("--exit-color", type=str, default=None)

    p.add_argument("--openrgb-host", default="127.0.0.1")
    p.add_argument("--openrgb-port", type=int, default=6742)
    p.add_argument("--openrgb-devices", default="keyboard")
    p.add_argument("--no-openrgb-autostart", action="store_true")

    p.add_argument("--wled-ip", default="")
    p.add_argument("--wled-port", type=int, default=21324)
    p.add_argument("--leds", type=int, default=30)
    p.add_argument("--serial-port", default="auto")
    p.add_argument("--baud", type=int, default=115200)

    p.add_argument("--web-host", default="0.0.0.0")
    p.add_argument("--web-port", type=int, default=5000)

    p.add_argument("--allow-multiple", action="store_true")
    p.add_argument("--duration", type=float, default=None)
    p.add_argument("--no-ansi", action="store_true")
    p.add_argument("--quiet", action="store_true")
    return p

def main(argv: Optional[list[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    if args.startup_status:
        from .startup import get_startup_path, is_installed
        print(f"Auto-start: {'ENABLED' if is_installed() else 'DISABLED'} ({get_startup_path()})")
        return 0

    if args.install_startup:
        from .startup import install_startup
        try:
            print(f"Auto-start enabled: {install_startup(build_startup_args(args))}")
            return 0
        except Exception as exc:
            print(f"Failed to enable auto-start: {exc}", file=sys.stderr)
            return 1

    if args.remove_startup:
        from .startup import remove_startup
        print("Auto-start removed." if remove_startup() else "Auto-start was not enabled.")
        return 0

    if args.list_monitors:
        from .capture import list_monitors
        mons = list_monitors()
        if not mons:
            print("No monitors detected.")
            return 1
        for m in mons:
            print(f"  [{m['index']}] {m['width']}x{m['height']}{' (primary)' if m['is_primary'] else ''}")
        return 0

    if not args.quiet:
        from .startup import maybe_prompt_first_run
        maybe_prompt_first_run(build_startup_args(args))

    from .runner import run
    return run(args)
