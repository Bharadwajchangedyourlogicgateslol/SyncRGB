
from __future__ import annotations

import logging
import socket
import sys
import threading
from typing import Dict, Optional

from .base import OutputDevice, OutputFatalError

MAX_CLIENTS = 16

_INDEX_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>SyncRGB</title>
    <style>
        body {
            margin: 0; width: 100vw; height: 100vh;
            background-color: #000000;
            transition: background-color 0.12s ease-out;
            display: flex; justify-content: center; align-items: center;
            overflow: hidden; font-family: system-ui, -apple-system, sans-serif;
        }
        #controls { text-align: center; z-index: 10; }
        button {
            padding: 15px 30px; font-size: 1.15rem;
            background: rgba(255, 255, 255, 0.12); color: #fff;
            border: 1px solid rgba(255, 255, 255, 0.3); border-radius: 10px;
            cursor: pointer; backdrop-filter: blur(10px);
        }
        #status { margin-top: 10px; color: rgba(255, 255, 255, 0.65); font-size: 0.85rem; }
        .hidden { opacity: 0; pointer-events: none; transition: opacity 0.4s ease; }
    </style>
</head>
<body>
    <div id="controls">
        <button id="fullscreen-btn">Start Sync (Full Screen)</button>
        <div id="status">Connecting...</div>
    </div>
    <script>
        const btn = document.getElementById('fullscreen-btn');
        const controls = document.getElementById('controls');
        const statusEl = document.getElementById('status');
        const hexRe = /^#[0-9a-fA-F]{6}$/;
        let wakeLock = null;
        async function requestWakeLock() {
            try { if ('wakeLock' in navigator) wakeLock = await navigator.wakeLock.request('screen'); } catch (_) {}
        }
        document.addEventListener('visibilitychange', () => {
            if (wakeLock !== null && document.visibilityState === 'visible') requestWakeLock();
        });
        btn.addEventListener('click', async () => {
            if (document.documentElement.requestFullscreen) document.documentElement.requestFullscreen().catch(() => {});
            controls.classList.add('hidden');
            await requestWakeLock();
        });
        document.body.addEventListener('click', (e) => {
            if (e.target !== btn) controls.classList.toggle('hidden');
        });
        const evtSource = new EventSource('/stream');
        evtSource.onopen = () => { statusEl.textContent = 'Connected (tap anywhere to hide/show)'; };
        evtSource.onerror = () => { statusEl.textContent = 'Reconnecting...'; };
        evtSource.onmessage = (event) => {
            if (hexRe.test(event.data)) document.body.style.backgroundColor = event.data;
        };
    </script>
</body>
</html>
"""

def _is_port_busy(host: str, port: int) -> bool:
    target = "127.0.0.1" if host == "0.0.0.0" else host
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.2)
        return s.connect_ex((target, port)) == 0

def _pick_free_port(host: str, preferred: int) -> int:
    if not _is_port_busy(host, preferred):
        return preferred
    for candidate in (8766, 5050, 8080, 0):
        if candidate == 0:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.bind((host, 0))
                return int(s.getsockname()[1])
        if not _is_port_busy(host, candidate):
            return candidate
    return preferred

def _get_lan_ips() -> tuple[Optional[str], list[str]]:
    primary: Optional[str] = None
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            primary = s.getsockname()[0]
    except Exception:
        pass
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                ips.add(ip)
    except Exception:
        pass
    if primary and not primary.startswith("127."):
        ips.add(primary)

    def rank(ip: str) -> tuple:
        is_virtual = ip.startswith("192.168.56.") or ip.startswith("172.") or ip.startswith("100.")
        return (0 if ip == primary else 1, 1 if is_virtual else 0, ip)

    return primary, sorted(ips, key=rank)

class WebServerOutput(OutputDevice):
    name = "web"
    supports_power_state = False
    wants_grid = False

    def __init__(self, *, host: str = "0.0.0.0", port: int = 5000, quiet: bool = False):
        try:
            from flask import Flask, Response, request
        except ImportError as exc:
            raise OutputFatalError("Flask is not installed. Run: pip install flask") from exc

        self.host = host.strip()
        self.port = _pick_free_port(self.host, int(port))
        self._quiet = quiet
        self._cond = threading.Condition(threading.Lock())
        self._color = "#000000"
        self._clients: Dict[int, str] = {}
        self._next_cid = 0
        self._stop = False

        app = Flask(__name__)

        @app.route("/")
        def index():
            return Response(_INDEX_HTML, mimetype="text/html")

        @app.route("/stream")
        def stream():
            with self._cond:
                if len(self._clients) >= MAX_CLIENTS:
                    return Response("Too many clients", status=429)
            return Response(
                self._event_generator(request.remote_addr or "unknown"),
                mimetype="text/event-stream",
            )

        if self._quiet or sys.stdout is None:
            logging.getLogger("werkzeug").setLevel(logging.ERROR)

        if not self._quiet and sys.stdout is not None:
            if self.port != int(port):
                print(f"[web] Port {port} busy; switched to {self.port}.")
            print("=" * 55)
            print(f"[web] PC test URL : http://127.0.0.1:{self.port}")
            if self.host == "0.0.0.0":
                primary, ips = _get_lan_ips()
                print("[web] Phone URLs (same Wi-Fi, Private profile, use http://):")
                for ip in ips:
                    print(f"       http://{ip}:{self.port}{'  <-- Primary LAN' if ip == primary else ''}")
            print("=" * 55)

        self._thread = threading.Thread(
            target=lambda: app.run(
                host=self.host, port=self.port, debug=False, threaded=True, use_reloader=False
            ),
            name="SyncRGB-WebServer",
            daemon=True,
        )
        self._thread.start()

    def _event_generator(self, client_ip: str):
        with self._cond:
            if len(self._clients) >= MAX_CLIENTS:
                return
            self._next_cid += 1
            cid = self._next_cid
            self._clients[cid] = client_ip
            last_sent = self._color
            if not self._quiet and sys.stdout is not None:
                print(f"\n[web] + Connected: {client_ip} (active: {len(self._clients)})")
        try:
            yield f"data: {last_sent}\n\n"
            while True:
                with self._cond:
                    if self._stop:
                        return
                    if self._color == last_sent:
                        self._cond.wait(timeout=2.0)
                    if self._stop:
                        return
                    new_color = self._color
                if new_color != last_sent:
                    last_sent = new_color
                    yield f"data: {last_sent}\n\n"
                else:
                    yield ": keepalive\n\n"
        finally:
            with self._cond:
                self._clients.pop(cid, None)
                if not self._quiet and sys.stdout is not None:
                    print(f"\n[web] - Disconnected: {client_ip} (active: {len(self._clients)})")

    def send_solid(self, r: int, g: int, b: int) -> bool:
        hex_color = f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"
        with self._cond:
            if hex_color != self._color:
                self._color = hex_color
                self._cond.notify_all()
        return True

    def close(self) -> None:
        with self._cond:
            self._stop = True
            self._cond.notify_all()
