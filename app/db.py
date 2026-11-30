"""SQLite schema and CRUD. Stdlib sqlite3 only: one short-lived connection per call."""
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS cameras (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    source TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS detection_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    camera_id TEXT NOT NULL,
    person_count INTEGER NOT NULL,
    confidence REAL NOT NULL,
    snapshot_path TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_camera ON detection_events (camera_id, id DESC);
CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES detection_events (id),
    channel TEXT NOT NULL,
    target_phone TEXT NOT NULL,
    status TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    details TEXT NOT NULL DEFAULT ''
);
"""

CAMERA_FIELDS = ("name", "source", "enabled")


@contextmanager
def connect():
    """Yield a connection that commits on success and always closes."""
    conn = sqlite3.connect(config.DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init_db() -> None:
    """Create tables and seed defaults on first run (existing rows are kept)."""
    with connect() as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(SCHEMA)
        conn.executemany(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            config.DEFAULT_SETTINGS.items(),
        )
        conn.executemany(
            "INSERT OR IGNORE INTO cameras (id, name, source, enabled) "
            "VALUES (:id, :name, :source, :enabled)",
            config.default_cameras(),
        )


# --- settings -------------------------------------------------------------

def get_settings() -> dict:
    with connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    settings = {row["key"]: row["value"] for row in rows}
    settings["cooldown_seconds"] = int(settings["cooldown_seconds"])
    return settings


def update_settings(changes: dict) -> None:
    with connect() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
            [(key, str(value)) for key, value in changes.items()],
        )


# --- cameras --------------------------------------------------------------

def _camera(row: sqlite3.Row) -> dict:
    camera = dict(row)
    camera["enabled"] = bool(camera["enabled"])
    return camera


def list_cameras() -> list[dict]:
    with connect() as conn:
        return [_camera(r) for r in conn.execute("SELECT * FROM cameras ORDER BY id")]


def get_camera(camera_id: str) -> dict | None:
    with connect() as conn:
        row = conn.execute("SELECT * FROM cameras WHERE id = ?", (camera_id,)).fetchone()
    return _camera(row) if row else None


def update_camera(camera_id: str, changes: dict) -> dict | None:
    """Apply whitelisted column changes (name, source, enabled) and return the row."""
    columns = {k: v for k, v in changes.items() if k in CAMERA_FIELDS and v is not None}
    if "enabled" in columns:
        columns["enabled"] = int(columns["enabled"])
    if columns:
        assignments = ", ".join(f"{column} = ?" for column in columns)
        with connect() as conn:
            conn.execute(
                f"UPDATE cameras SET {assignments} WHERE id = ?",
                (*columns.values(), camera_id),
            )
    return get_camera(camera_id)


# --- events ---------------------------------------------------------------

def insert_event(camera_id: str, person_count: int, confidence: float, snapshot_path: str) -> dict:
    event = {
        "timestamp": now_iso(),
        "camera_id": camera_id,
        "person_count": person_count,
        "confidence": round(confidence, 3),
        "snapshot_path": snapshot_path,
    }
    with connect() as conn:
        cursor = conn.execute(
            "INSERT INTO detection_events (timestamp, camera_id, person_count, confidence, snapshot_path) "
            "VALUES (:timestamp, :camera_id, :person_count, :confidence, :snapshot_path)",
            event,
        )
    return {"id": cursor.lastrowid, **event}


def latest_event_time(camera_id: str) -> float | None:
    """Epoch seconds of the camera's newest event, used to seed the cooldown."""
    with connect() as conn:
        row = conn.execute(
            "SELECT timestamp FROM detection_events WHERE camera_id = ? ORDER BY id DESC LIMIT 1",
            (camera_id,),
        ).fetchone()
    return datetime.fromisoformat(row["timestamp"]).timestamp() if row else None


def list_events(limit: int, camera_id: str | None = None) -> list[dict]:
    query = "SELECT * FROM detection_events"
    params: list = []
    if camera_id:
        query += " WHERE camera_id = ?"
        params.append(camera_id)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with connect() as conn:
        return [dict(r) for r in conn.execute(query, params)]


# --- notifications --------------------------------------------------------

def insert_notification(event_id: int, channel: str, target_phone: str, status: str, details: str) -> None:
    with connect() as conn:
        conn.execute(
            "INSERT INTO notifications (event_id, channel, target_phone, status, timestamp, details) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (event_id, channel, target_phone, status, now_iso(), details),
        )


def list_notifications(limit: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM notifications ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]
