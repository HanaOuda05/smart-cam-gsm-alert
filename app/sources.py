"""Video source adapters.

Looping (files) and reconnecting with exponential backoff (URLs) live here, so
the engine only ever calls read() and never knows which source type it has.
"""
import os
import time
from abc import ABC, abstractmethod
from pathlib import Path

import cv2

from . import config


class VideoSource(ABC):
    """read() returns a BGR frame, or None when no frame is available right now."""

    MAX_BACKOFF = 30.0

    def __init__(self, location: str):
        self.location = location
        self._cap = None
        self._delay = 1.0
        self._retry_at = 0.0

    @property
    def connected(self) -> bool:
        return self._cap is not None

    @abstractmethod
    def _open(self) -> cv2.VideoCapture:
        """Create a new capture for self.location."""

    def _pace(self) -> None:
        """Hook called after each good frame (files use it to play at real speed)."""

    def _end_of_stream(self):
        """Hook called when a read fails. Default: drop the link and retry with backoff."""
        self._drop()
        return None

    def read(self):
        if self._cap is None and not self._connect():
            return None
        ok, frame = self._cap.read()
        if not ok:
            return self._end_of_stream()
        self._delay = 1.0
        self._pace()
        return frame

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None

    def _connect(self) -> bool:
        if time.monotonic() < self._retry_at:
            return False
        cap = self._open()
        if not cap.isOpened():
            cap.release()
            self._schedule_retry()
            return False
        self._cap = cap
        return True

    def _drop(self) -> None:
        self.close()
        self._schedule_retry()

    def _schedule_retry(self) -> None:
        self._retry_at = time.monotonic() + self._delay
        self._delay = min(self._delay * 2, self.MAX_BACKOFF)


class FileSource(VideoSource):
    """A video file played at its native frame rate and looped forever."""

    def __init__(self, location: str):
        super().__init__(location)
        self._interval = 1 / 25
        self._next_frame_at = 0.0

    def _open(self):
        cap = cv2.VideoCapture(self.location)
        self._interval = 1 / (cap.get(cv2.CAP_PROP_FPS) or 25)
        self._next_frame_at = time.monotonic()
        return cap

    def _pace(self):
        self._next_frame_at += self._interval
        wait = self._next_frame_at - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        else:  # inference is slower than the video: play slower, never burst
            self._next_frame_at = time.monotonic()

    def _end_of_stream(self):
        self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)  # loop
        ok, frame = self._cap.read()
        return frame if ok else super()._end_of_stream()


class MjpegSource(VideoSource):
    """HTTP MJPEG stream, e.g. an ESP32-CAM at http://<ip>:81/stream."""

    def _open(self):
        return cv2.VideoCapture(self.location)


class RtspSource(VideoSource):
    """RTSP stream (forced to TCP transport, which survives Wi-Fi better)."""

    def _open(self):
        os.environ.setdefault("OPENCV_FFMPEG_CAPTURE_OPTIONS", "rtsp_transport;tcp")
        return cv2.VideoCapture(self.location, cv2.CAP_FFMPEG)


def make_source(location: str) -> VideoSource:
    """Pick the adapter from the camera's configured source string."""
    lowered = location.lower()
    if lowered.startswith("rtsp://"):
        return RtspSource(location)
    if lowered.startswith(("http://", "https://")):
        return MjpegSource(location)
    path = Path(location)
    return FileSource(str(path if path.is_absolute() else config.BASE_DIR / path))
