"""FastAPI app: REST API, MJPEG streams and the dashboard."""
import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db
from .engine import Engine
from .esp_bridge import EspNotifier

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

# SMS and calls go through the ESP8266 + GSM module (see esp_bridge.py)
esp = EspNotifier()
engine = Engine(esp)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    engine.start()
    yield
    engine.stop()


config.SNAPSHOT_DIR.mkdir(exist_ok=True)
app = FastAPI(title="AI Smart Surveillance", lifespan=lifespan)
app.include_router(esp.make_router())
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
app.mount("/snapshots", StaticFiles(directory=config.SNAPSHOT_DIR), name="snapshots")


class SettingsIn(BaseModel):
    mode: Literal["sms", "call", "both"] | None = None
    phone_number: str | None = Field(None, pattern=r"^\+?[0-9]{7,15}$")
    cooldown_seconds: int | None = Field(None, ge=0)


class CameraIn(BaseModel):
    enabled: bool | None = None
    name: str | None = Field(None, min_length=1)
    source: str | None = Field(None, min_length=1)


def _camera_view(camera: dict) -> dict:
    """DB row (authoritative) merged with the worker's live status."""
    worker = engine.workers.get(camera["id"])
    return {**(worker.status() if worker else {}), **camera}


@app.get("/")
def dashboard():
    return FileResponse(config.STATIC_DIR / "index.html")


@app.get("/api/settings")
def get_settings():
    return db.get_settings()


@app.put("/api/settings")
def put_settings(body: SettingsIn):
    changes = body.model_dump(exclude_none=True)
    if changes:
        db.update_settings(changes)
    return db.get_settings()


@app.get("/api/cameras")
def get_cameras():
    return [_camera_view(camera) for camera in db.list_cameras()]


@app.put("/api/cameras/{camera_id}")
def put_camera(camera_id: str, body: CameraIn):
    camera = db.update_camera(camera_id, body.model_dump(exclude_none=True))
    if camera is None:
        raise HTTPException(404, f"unknown camera {camera_id}")
    return _camera_view(camera)


@app.get("/api/events")
def get_events(limit: int = Query(50, ge=1, le=500), camera_id: str | None = None):
    return db.list_events(limit, camera_id)


@app.get("/api/notifications")
def get_notifications(limit: int = Query(50, ge=1, le=500)):
    return db.list_notifications(limit)


async def _mjpeg(worker):
    """Serve the worker's latest annotated frame; never runs inference."""
    last_seq = -1
    while True:
        seq, jpeg = worker.latest()
        if jpeg is not None and seq != last_seq:
            last_seq = seq
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n"
            )
        await asyncio.sleep(0.03)


@app.get("/api/stream/{camera_id}")
def stream(camera_id: str):
    worker = engine.workers.get(camera_id)
    if worker is None:
        raise HTTPException(404, f"unknown camera {camera_id}")
    return StreamingResponse(_mjpeg(worker), media_type="multipart/x-mixed-replace; boundary=frame")


@app.post("/api/test-alert")
def test_alert():
    """Fire a fake event through the notifier using the current settings."""
    return engine.raise_alert("TEST", 1, 1.0, "", db.get_settings())