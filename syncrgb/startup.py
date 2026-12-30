
from __future__ import annotations

import os
from pathlib import Path
import shlex
import subprocess
import sys
from typing import Iterable, Optional

_SHORTCUT_NAME = "SyncRGB.lnk"
_DESKTOP_NAME = "syncrgb.desktop"

def get_startup_path() -> Optional[Path]:
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if not appdata:
            return None
        return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / _SHORTCUT_NAME
    if sys.platform.startswith("linux"):
        cfg = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
        return Path(cfg) / "autostart" / _DESKTOP_NAME
    return None

def _marker_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "SyncRGB"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")) / "syncrgb"
    return base / ".startup_prompted"

def is_installed() -> bool:
    p = get_startup_path()
    return p is not None and p.exists()

def _resolve_launcher() -> tuple[Path, Path]:
    py_exe = Path(sys.executable).resolve()
    if sys.platform == "win32":
        pyw = py_exe.with_name("pythonw.exe")
        runner = pyw if pyw.exists() else py_exe
    else:
        runner = py_exe
    pkg_parent = Path(__file__).resolve().parent.parent
    work_dir = Path.home() if "site-packages" in pkg_parent.parts else pkg_parent
    return runner, work_dir

def _create_windows_shortcut(lnk_path: Path, target: Path, args: str, work_dir: Path) -> None:
    lnk_path.parent.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["SG_LNK"] = str(lnk_path)
    env["SG_TARGET"] = str(target)
    env["SG_ARGS"] = args
    env["SG_WORKDIR"] = str(work_dir)
    ps_cmd = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$s = $ws.CreateShortcut($env:SG_LNK); "
        "$s.TargetPath = $env:SG_TARGET; "
        "$s.Arguments = $env:SG_ARGS; "
        "$s.WorkingDirectory = $env:SG_WORKDIR; "
        "$s.Description = 'SyncRGB Ambient Screen Lighting'; "
        "$s.Save()"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        env=env,
        check=True,
        capture_output=True,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )

def install_startup(forwarded_args: Iterable[str] = ()) -> Path:
    path = get_startup_path()
    if path is None:
        raise RuntimeError(f"Auto-start helper is not supported on {sys.platform}.")
    runner, work_dir = _resolve_launcher()
    cmd_args = ["-m", "syncrgb", "--quiet", *forwarded_args]

    if sys.platform == "win32":
        _create_windows_shortcut(path, runner, subprocess.list2cmdline(cmd_args), work_dir)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        exec_line = " ".join(shlex.quote(x) for x in (str(runner), *cmd_args))
        safe_wd = str(work_dir).replace("\r", "").replace("\n", "")
        path.write_text(
            "[Desktop Entry]\n"
            "Type=Application\n"
            "Name=SyncRGB\n"
            "Comment=Local ambient screen lighting\n"
            f"Exec={exec_line}\n"
            f"Path={safe_wd}\n"
            "Terminal=false\n"
            "X-GNOME-Autostart-enabled=true\n",
            encoding="utf-8",
        )
    return path

def remove_startup() -> bool:
    path = get_startup_path()
    if path is not None and path.exists():
        path.unlink()
        return True
    return False

def maybe_prompt_first_run(forwarded_args: Iterable[str] = ()) -> None:
    if get_startup_path() is None or is_installed():
        return
    if sys.stdin is None or not sys.stdin.isatty() or sys.stdout is None:
        return
    marker = _marker_path()
    if marker.exists():
        return
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1\n", encoding="utf-8")
    except OSError:
        pass
    try:
        ans = input("Enable auto-start at login (runs silently in background)? [Y/n]: ").strip().lower()
    except EOFError:
        return
    if ans in ("", "y", "yes"):
        try:
            created = install_startup(forwarded_args)
            print(f"[startup] Enabled: {created} (remove anytime with --remove-startup)")
        except Exception as exc:
            print(f"[startup] Could not enable auto-start: {exc}", file=sys.stderr)
