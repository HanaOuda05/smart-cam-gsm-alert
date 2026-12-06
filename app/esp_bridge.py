"""Bridge between the backend and the ESP8266 + GSM module.

dispatch() in notifiers.py calls send_sms() / place_call(). This notifier puts
a command in a queue, the ESP8266 picks it up from GET /api/esp/command, runs
it on the GSM modem and reports back with POST /api/esp/result. The
notification row in the database is then marked sent or failed from that report.
"""
import logging
import threading
import time
import uuid
from collections import deque

from fastapi import APIRouter
from pydantic import BaseModel

from .notifiers import Notifier

log = logging.getLogger(__name__)

SMS_TIMEOUT_S = 45     # how long dispatch waits for the ESP8266 to report an SMS
CALL_TIMEOUT_S = 60    # same for a call (it also rings for CALL_RING_SECONDS)
CALL_RING_SECONDS = 15


class ResultIn(BaseModel):
    id: str
    ok: bool
    details: str = ""


class EspNotifier(Notifier):
    def __init__(self):
        self._lock = threading.Lock()
        self._pending: deque[dict] = deque()
        self._waiters: dict[str, tuple[threading.Event, dict]] = {}
        self.last_poll: float | None = None

    # --- Notifier interface (called from the notification worker threads) ----

    def send_sms(self, phone, text):
        return self._submit({"cmd": "sms", "to": phone, "text": text}, SMS_TIMEOUT_S)

    def place_call(self, phone):
        return self._submit(
            {"cmd": "call", "to": phone, "seconds": CALL_RING_SECONDS}, CALL_TIMEOUT_S
        )

    def _submit(self, command: dict, timeout: int) -> tuple[bool, str]:
        command["id"] = uuid.uuid4().hex[:8]
        done, box = threading.Event(), {}
        with self._lock:
            self._pending.append(command)
            self._waiters[command["id"]] = (done, box)
        log.info("queued %s for the ESP8266 (id %s)", command["cmd"], command["id"])

        finished = done.wait(timeout)
        with self._lock:
            self._waiters.pop(command["id"], None)
            if not finished:
                try:
                    self._pending.remove(command)  # never delivered: drop it
                except ValueError:
                    pass  # it was delivered, only the report is missing
        if not finished:
            return False, f"no report from the ESP8266 within {timeout}s"
        return box["ok"], box["details"]

    # --- used by the HTTP routes (called from the ESP8266) -------------------

    def next_command(self) -> dict:
        self.last_poll = time.time()
        with self._lock:
            return self._pending.popleft() if self._pending else {"cmd": "none"}

    def report(self, result: ResultIn) -> bool:
        with self._lock:
            waiter = self._waiters.get(result.id)
        if waiter is None:
            return False  # unknown or already timed out
        done, box = waiter
        box["ok"], box["details"] = result.ok, result.details
        done.set()
        return True

    def make_router(self) -> APIRouter:
        router = APIRouter(prefix="/api/esp", tags=["esp8266"])

        @router.get("/command")
        def command():
            """Polled by the ESP8266. Returns one command, then forgets it."""
            return self.next_command()

        @router.post("/result")
        def result(body: ResultIn):
            return {"accepted": self.report(body)}

        @router.get("/status")
        def status():
            """Handy for checking that the ESP8266 is polling."""
            age = None if self.last_poll is None else round(time.time() - self.last_poll, 1)
            with self._lock:
                return {"seconds_since_last_poll": age, "pending": len(self._pending)}

        return router