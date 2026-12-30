# SyncRGB

100% local, low-latency **spatial / per-key** ambient screen lighting for RGB keyboards, LED strips, and phone/tablet browsers.

- **Spatial 2D per-key matching (`--layout spatial`, default):** Red on the left of your screen turns the left keys red while blue on the right turns the right keys blue—simultaneously at 60 FPS—using OpenRGB's real 2D key matrix (`matrix_map`). 4-zone keyboards and LED strips automatically map left-to-right.
- **Single-zone flash precision:** Single-zone keyboards (like ASUS TUF F15) physically display one color at a time and automatically receive a fast vibrant dominant-hue flash with temporal hysteresis (no strobing) and soft Reinhard tone mapping.
- **Runs locally on any PC:** Native `asus_tuf` backend (`\\.\ATKACPI` volatile `0xB3` RAM / Linux `asus-nb-wmi`), plus auto-launched local offline **OpenRGB** (`127.0.0.1`) for Razer, Logitech G, Corsair, SteelSeries, HyperX, ASUS ROG, MSI, Lenovo, Keychron, Ducky, QMK, and more.
- **Zero-GPU standby (ASUS TUF):** Automatically closes screen capture whenever the backlight is off.
- **Self-contained LAN web server (`--output web`):** Zero external templates; turns any phone or tablet browser into a live ambient lamp over Wi-Fi (or Android USB `adb reverse`).
- **Private & safe:** Zero cloud calls, zero telemetry, zero saved screenshots.

## One-Command Windows Install (No Python Needed)

```powershell
irm https://raw.githubusercontent.com/Bharadwajchangedyourlogicgateslol/SyncRGB/main/install.ps1 | iex
```
*(Or download the repo ZIP first, inspect `install.ps1`, and run `powershell -ExecutionPolicy Bypass -File install.ps1`.)*

## Manual Quick Start

```bash
git clone https://github.com/Bharadwajchangedyourlogicgateslol/SyncRGB.git
cd SyncRGB
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python run.py
```

## Common Commands

```bash
python -m syncrgb                                                # Auto-detect (native ASUS TUF and/or local OpenRGB)
python -m syncrgb --output openrgb --openrgb-devices all         # Sync keyboard + mouse + RAM + fans via local OpenRGB
python -m syncrgb --layout solid                                 # Force single dominant color across all devices
python -m syncrgb --output asus_tuf,web                          # Laptop keyboard + phone/tablet browser lamp
python -m syncrgb --output wled --wled-ip 192.168.1.50 --leds 60 # WLED Wi-Fi strip (multi-zone)
python -m syncrgb --output adalight --leds 16                    # Arduino Nano USB WS2812B strip
python -m syncrgb --install-startup                              # Enable login auto-start
python -m syncrgb --remove-startup                               # Remove login auto-start
```

## Troubleshooting

- **Keys not changing on Windows:** Turn **OFF** `Settings -> Personalization -> Dynamic Lighting` and close conflicting RGB apps (Armoury Crate Aura Sync, Razer Synapse, Logitech G Hub, Corsair iCUE).
- **Phone browser (`--output web`) not loading:** Ensure both devices share the same Wi-Fi, set the Windows Wi-Fi profile to **Private**, and type `http://` explicitly (`http://<LAN-IP>:5000`). On Android over USB: `adb reverse tcp:5000 tcp:5000` and open `http://127.0.0.1:5000`.
- **Linux ASUS TUF permissions:** Save `/etc/udev/rules.d/99-asus-tuf-rgb.rules`:
  ```udev
  ACTION=="add|change", SUBSYSTEM=="leds", KERNEL=="asus::kbd_backlight", TAG+="uaccess"
  ACTION=="add|change", SUBSYSTEM=="platform", DRIVER=="asus-nb-wmi", TAG+="uaccess"
  ```
  then run `sudo udevadm control --reload-rules && sudo udevadm trigger --action=add --subsystem-match=leds --subsystem-match=platform`.

## License

MIT — see [LICENSE](LICENSE).
