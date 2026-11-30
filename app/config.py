"""Paths, defaults and camera definitions."""
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
STATIC_DIR = BASE_DIR / "app" / "static"
SNAPSHOT_DIR = BASE_DIR / "snapshots"
VIDEO_DIR = BASE_DIR / "videos"
DB_PATH = BASE_DIR / "surveillance.db"

MODEL_PATH = "yolo11n.pt"
PERSON_CLASSES = [0]          # COCO class 0 = person
CONF_THRESHOLD = 0.4          # minimum detection confidence
JPEG_QUALITY = 80             # quality of frames served over MJPEG
NOTIFY_WORKERS = 4            # background threads that send notifications

DEFAULT_SETTINGS = {
    "mode": "both",                    # sms | call | both
    "phone_number": "+10000000000",    # placeholder, change it from the dashboard
    "cooldown_seconds": "30",
}

VIDEO_EXTENSIONS = {".mp4", ".avi", ".mov", ".mkv"}
DEFAULT_CAMERA_IDS = ("CAM-1", "CAM-2")


def default_cameras() -> list[dict]:
    """CAM-1 and CAM-2 default to the first two videos found in videos/.

    A source is a path (relative to the project folder or absolute) or an
    http/https (MJPEG) / rtsp URL. Missing videos leave the source empty, which
    shows the camera as offline until a source is set via PUT /api/cameras/{id}.
    """
    videos = sorted(p for p in VIDEO_DIR.glob("*") if p.suffix.lower() in VIDEO_EXTENSIONS)
    cameras = []
    for index, camera_id in enumerate(DEFAULT_CAMERA_IDS):
        source = f"videos/{videos[index].name}" if index < len(videos) else ""
        cameras.append({"id": camera_id, "name": camera_id, "source": source, "enabled": 1})
    return cameras
