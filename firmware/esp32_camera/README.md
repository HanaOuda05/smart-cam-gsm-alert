# ESP32-CAM camera node

Firmware for the AI-Thinker ESP32-CAM. It joins Wi-Fi and serves an MJPEG stream. The backend
(`app/sources.py` → `MjpegSource`) reads that stream and runs YOLO. No AI runs on the camera.

| URL | Purpose |
| --- | --- |
| `http://<ip>/` | Test page (snapshot, start/stop stream, status); use this as the backend source |
| `http://<ip>/capture` | One JPEG; the backend polls this endpoint automatically |
| `http://<ip>/status` | JSON health: RSSI, heap, PSRAM, sensor, disconnect count, reset reason |
| `http://<ip>:81/stream` | MJPEG stream. Optional backend source; one client at a time. |

## First-time setup

1. Copy `include/secrets.example.h` to `include/secrets.h` and set a **2.4 GHz** SSID and password.
   `secrets.h` is git-ignored. Never commit it, because the repository is public.
2. Check `upload_port` / `monitor_port` in `platformio.ini` (COM7 by default).
3. Build without hardware: `pio run -e cam1`

## Wiring for flashing (CH340G adapter)

| ESP32-CAM | Standalone CH340G USB-TTL adapter | NodeMCU (CH340G on board) used as pass-through |
| --- | --- | --- |
| U0R (GPIO3) | TX (crossed) | RX (straight) |
| U0T (GPIO1) | RX (crossed) | TX (straight) |
| GND | GND | GND |
| 5V | external 5V supply | external 5V supply |
| IO0 | GND while flashing only | GND while flashing only |
| (none) | VCC jumper set to **3.3V** | NodeMCU **EN → GND** (holds the ESP8266 in reset) |

All grounds must be shared: ESP32-CAM, adapter and power supply.

## Flash and run

```
pio run -e cam1 -t upload        # IO0 tied to GND, press RST when "Connecting...." appears
# remove the IO0-GND wire, press RST
pio device monitor -e cam1       # read the IP address
python tools/check_camera.py <ip>   # from repo root, backend NOT reading this camera
```

Then point the backend at the camera's base URL (no restart needed). The backend polls `/capture`, so the dashboard can display frames without occupying the single MJPEG stream connection:

```
curl -X PUT http://localhost:8000/api/cameras/CAM-1 -H "Content-Type: application/json" -d "{\"source\":\"http://<ip>\"}"
```

## Status LED (small red LED on the back)

Solid = on Wi-Fi. Fast blink = connecting at boot. Slow blink = lost Wi-Fi, retrying.
The camera retries every 30 s and reboots after 5 min offline.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `Failed to connect to ESP32: Timed out waiting for packet header` | IO0 not on GND, RST not pressed, TX/RX swapped, or no common GND |
| Garbage characters in the monitor | Wrong baud rate (must be 115200), or IO0 still on GND |
| `Camera initialization FAILED 0x105` / `0x20004` | Ribbon cable not latched, or not an AI-Thinker board |
| `Brownout detector was triggered` / reset reason `brownout` | 5V supply too weak. Use a 5V ≥2A supply, short thick wires |
| `network not found` | Wrong SSID, or the network is 5 GHz only |
| Stream opens in browser but backend shows offline | The browser is holding the single stream slot. Close the tab. |
