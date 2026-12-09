# AI Smart Surveillance - Phase 1 (software first)

Person detection (YOLO11n) on multiple camera sources, with SMS/call alerts, a FastAPI backend and a plain HTML dashboard. Runs today on video files; ESP32-CAM streams and a real GSM modem plug in later without touching the engine.

## Layout

```
smart_surveillance/
  app/
    config.py     paths, DB path, default settings, camera definitions
    db.py         SQLite schema + CRUD (stdlib sqlite3)
    sources.py    VideoSource + FileSource, MjpegSource, RtspSource (loop / backoff live here)
    engine.py     one thread per camera, shared YOLO + lock, cooldown, alert dispatch
    notifiers.py  Notifier, MockNotifier, SerialGsmNotifier stub, dispatch()
    main.py       FastAPI app (engine starts/stops in lifespan)
    static/       index.html, app.js, style.css
  snapshots/      saved alert frames
  videos/         sample videos (first two become CAM-1 / CAM-2)
  camera_test.py  untouched reference prototype
```

## Setup (Windows PowerShell)

```
cd C:\path\to\smart-cam-gsm-alert
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

If PowerShell blocks activation, use `.venv\Scripts\python.exe -m pip install -r requirements.txt` and `.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000` instead. PyTorch may take a while to download. Put two videos in `videos/`. The first two files, sorted by name, become CAM-1 and CAM-2 the first time the database is created.

## Run

```
cd C:\path\to\smart-cam-gsm-alert
.\.venv\Scripts\Activate.ps1
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000

To stop: Ctrl+C. If it hangs, close the dashboard tab (open MJPEG streams keep the server alive) or press Ctrl+C again.

## Test commands (CMD, curl.exe)

```
curl http://localhost:8000/api/settings
curl -X PUT http://localhost:8000/api/settings -H "Content-Type: application/json" -d "{\"mode\":\"sms\"}"
curl -X PUT http://localhost:8000/api/settings -H "Content-Type: application/json" -d "{\"cooldown_seconds\":10}"
curl -X PUT http://localhost:8000/api/settings -H "Content-Type: application/json" -d "{\"phone_number\":\"+201234567890\"}"

curl http://localhost:8000/api/cameras
curl -X PUT http://localhost:8000/api/cameras/CAM-1 -H "Content-Type: application/json" -d "{\"enabled\":false}"
curl -X PUT http://localhost:8000/api/cameras/CAM-1 -H "Content-Type: application/json" -d "{\"enabled\":true}"

curl "http://localhost:8000/api/events?limit=10"
curl "http://localhost:8000/api/events?limit=10&camera_id=CAM-1"
curl "http://localhost:8000/api/notifications?limit=10"

curl -X POST http://localhost:8000/api/test-alert
```

Streams (open in a browser):
- http://localhost:8000/api/stream/CAM-1
- http://localhost:8000/api/stream/CAM-2

Validation checks (each returns 422): `{"mode":"fax"}`, `{"cooldown_seconds":-5}`, `{"phone_number":"abc"}`.

## End-to-end verification checklist

1. Start the server; both streams show green boxes around people (disabled cameras show the raw frame).
2. Within a few seconds `GET /api/events` has a row per camera that saw a person, and `GET /api/notifications` has an `sms` row and a `call` row per event (mode `both`).
3. `PUT {"mode":"sms"}` then wait for the next alert: only `sms` rows appear. No restart needed.
4. Set `{"cooldown_seconds":60}`: each camera alerts at most once per minute. Restart the server within that minute and it still waits (cooldown is seeded from the last event in the DB).
5. Toggle CAM-1 off: its stream keeps playing without boxes and no new CAM-1 events appear.

## How it works

- **Settings are never cached.** Each tick, a camera worker re-reads its camera row and the settings from SQLite, so mode, phone, cooldown, enable flag and even the camera's source change take effect on the next frame.
- **One thread per camera, one shared model.** Detection runs under a `threading.Lock`; a stalled stream only stalls its own thread.
- **Frame buffer.** Each worker keeps its latest annotated JPEG; `/api/stream/{id}` only serves that buffer.
- **Background notifications.** Alerts go to a thread pool; each channel attempt is written to `notifications` with `sent`/`failed` and details.
- **Cooldown** is per camera, in memory, seeded from the newest `detection_events` row at startup.
- **Sources.** The `cameras.source` string picks the adapter: file path -> `FileSource` (loops), an ESP32-CAM base URL or `/capture` URL -> `SnapshotSource` (polls JPEGs without taking the single-viewer stream slot), other `http(s)://` URLs -> `MjpegSource`, and `rtsp://` -> `RtspSource`. Network sources retry automatically with backoff capped at 5 seconds and bounded connection/read timeouts.
- Snapshots are stored as file names in `detection_events.snapshot_path` and served from `/snapshots/<file>`.
- Tuning lives in `app/config.py` (`CONF_THRESHOLD`, `JPEG_QUALITY`, model path).

## Swapping in real hardware later

**ESP32-CAM.** Set the camera source to its base URL (for example `http://192.168.1.50`). The backend polls `/capture`, so it reconnects when the camera powers on and does not compete for the ESP32's single MJPEG stream slot. To use the MJPEG stream directly instead:

```
curl -X PUT http://localhost:8000/api/cameras/CAM-1 -H "Content-Type: application/json" -d "{\"source\":\"http://192.168.1.50:81/stream\"}"
```

Or edit the `source` column in the `cameras` table. New camera rows need a server restart, since workers are created at startup.

**GSM modem.** Implement `send_sms` (AT+CMGF=1, AT+CMGS) and `place_call` (ATD<number>;, ATH) in `SerialGsmNotifier` (TODOs are in the file), `pip install pyserial`, then in `app/main.py` change:

```python
engine = Engine(SerialGsmNotifier(port="COM3", baudrate=9600))
```

Failures are caught per channel and show up as `failed` rows in the notification history.
