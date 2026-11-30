"""Detection engine: one worker thread per camera, one shared YOLO model."""
import logging
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime

import cv2
import torch
from ultralytics import YOLO

from . import config, db
from .notifiers import Notifier, dispatch
from .sources import make_source

log = logging.getLogger(__name__)


def _log_dispatch_failure(future: Future) -> None:
    if future.exception():
        log.error("notification dispatch crashed", exc_info=future.exception())


class CameraWorker(threading.Thread):
    """Reads one camera, runs detection, keeps the latest annotated JPEG, raises alerts."""

    def __init__(self, camera_id: str, engine: "Engine"):
        super().__init__(name=f"cam-{camera_id}", daemon=True)
        self.camera_id = camera_id
        self.engine = engine
        self.stop_event = threading.Event()
        self.last_alert_time = db.latest_event_time(camera_id)  # survives restarts
        self._source = None
        self._source_location = None
        self._enabled = True
        self._fps = 0.0
        self._last_frame_at = None
        self._seq = 0
        self._jpeg = None
        self._frame_lock = threading.Lock()

    # --- thread loop --------------------------------------------------------

    def run(self):
        while not self.stop_event.is_set():
            try:
                self._tick()
            except Exception:  # keep the camera alive whatever goes wrong
                log.exception("%s: tick failed", self.camera_id)
                self.stop_event.wait(1.0)
        if self._source is not None:
            self._source.close()

    def _tick(self):
        camera = db.get_camera(self.camera_id)
        if camera is None:
            self.stop_event.wait(1.0)
            return
        self._enabled = camera["enabled"]
        if camera["source"] != self._source_location:
            self._swap_source(camera["source"])

        frame = self._source.read()
        if frame is None:
            self._fps, self._last_frame_at = 0.0, None
            self.stop_event.wait(0.1)
            return

        settings = db.get_settings()  # re-read every tick: changes apply instantly
        count, confidence = 0, 0.0
        if camera["enabled"]:
            frame, count, confidence = self.engine.detect(frame)
        self._publish(frame)

        if count and self._cooldown_elapsed(settings["cooldown_seconds"]):
            self._raise_alert(frame, count, confidence, settings)

    def _swap_source(self, location: str):
        if self._source is not None:
            self._source.close()
        self._source = make_source(location)
        self._source_location = location
        log.info("%s: source set to %r", self.camera_id, location)

    # --- frame buffer -------------------------------------------------------

    def _publish(self, frame):
        ok, buffer = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, config.JPEG_QUALITY])
        if not ok:
            return
        now = time.monotonic()
        if self._last_frame_at is not None:
            instant = 1.0 / max(now - self._last_frame_at, 1e-6)
            self._fps = instant if self._fps == 0 else 0.8 * self._fps + 0.2 * instant
        self._last_frame_at = now
        with self._frame_lock:
            self._seq += 1
            self._jpeg = buffer.tobytes()

    def latest(self):
        """Return (sequence number, latest JPEG bytes or None)."""
        with self._frame_lock:
            return self._seq, self._jpeg

    # --- alerts -------------------------------------------------------------

    def _cooldown_elapsed(self, cooldown_seconds: int) -> bool:
        return self.last_alert_time is None or time.time() - self.last_alert_time >= cooldown_seconds

    def _raise_alert(self, frame, count, confidence, settings):
        now = datetime.now()
        self.last_alert_time = now.timestamp()
        snapshot = f"{self.camera_id}_{now:%Y%m%d_%H%M%S_%f}.jpg"
        cv2.imwrite(str(config.SNAPSHOT_DIR / snapshot), frame)
        self.engine.raise_alert(self.camera_id, count, confidence, snapshot, settings)

    def status(self) -> dict:
        return {
            "enabled": self._enabled,
            "fps": round(self._fps, 1),
            "connected": self._source is not None and self._source.connected,
            "last_alert_time": self.last_alert_time,
        }


class Engine:
    """Owns the shared model, the camera workers and the notification pool."""

    def __init__(self, notifier: Notifier):
        self.notifier = notifier
        self.workers: dict[str, CameraWorker] = {}
        self._model = None
        self._device = "cpu"
        self._model_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=config.NOTIFY_WORKERS, thread_name_prefix="notify"
        )

    def start(self):
        self._device = 0 if torch.cuda.is_available() else "cpu"
        self._model = YOLO(config.MODEL_PATH)
        log.info("YOLO loaded on device %s", self._device)
        for camera in db.list_cameras():
            worker = CameraWorker(camera["id"], self)
            self.workers[camera["id"]] = worker
            worker.start()

    def stop(self):
        for worker in self.workers.values():
            worker.stop_event.set()
        for worker in self.workers.values():
            worker.join(timeout=5)
        self._executor.shutdown(wait=True)

    def detect(self, frame):
        """Run person detection; return (annotated frame, person count, max confidence)."""
        with self._model_lock:
            result = self._model(
                frame,
                classes=config.PERSON_CLASSES,
                conf=config.CONF_THRESHOLD,
                device=self._device,
                verbose=False,
            )[0]
        count = len(result.boxes)
        confidence = float(result.boxes.conf.max()) if count else 0.0
        return result.plot(), count, confidence

    def raise_alert(self, camera_id, person_count, confidence, snapshot, settings) -> dict:
        """Record an event and send its notifications in the background."""
        event = db.insert_event(camera_id, person_count, confidence, snapshot)
        future = self._executor.submit(dispatch, self.notifier, event, settings)
        future.add_done_callback(_log_dispatch_failure)
        return event

    def status(self) -> dict[str, dict]:
        return {camera_id: worker.status() for camera_id, worker in self.workers.items()}
