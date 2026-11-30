"""Notification backends and the mode -> channel dispatcher."""
import logging
from abc import ABC, abstractmethod

from . import db

log = logging.getLogger(__name__)

CHANNELS = {"sms": ("sms",), "call": ("call",), "both": ("sms", "call")}


class Notifier(ABC):
    """Each method returns (ok, details)."""

    @abstractmethod
    def send_sms(self, phone: str, text: str) -> tuple[bool, str]: ...

    @abstractmethod
    def place_call(self, phone: str) -> tuple[bool, str]: ...


class MockNotifier(Notifier):
    """Logs to the console and always succeeds."""

    def send_sms(self, phone, text):
        log.info("[MOCK SMS] to %s: %s", phone, text)
        return True, "mock sms logged"

    def place_call(self, phone):
        log.info("[MOCK CALL] dialing %s", phone)
        return True, "mock call logged"


class SerialGsmNotifier(Notifier):
    """GSM modem over a serial port (SIM800L/SIM900 style). Not implemented yet.

    pyserial is imported lazily so it is only needed once this class is filled in.
    """

    def __init__(self, port: str = "COM3", baudrate: int = 9600):
        self.port = port
        self.baudrate = baudrate

    def send_sms(self, phone, text):
        # TODO: import serial; open self.port at self.baudrate (timeout ~2 s).
        # TODO: send "AT", "AT+CMGF=1", then 'AT+CMGS="<phone>"'; wait for ">".
        # TODO: write the text followed by Ctrl+Z (0x1A); wait for "+CMGS:" / "OK".
        # TODO: return (True, response) on success, (False, error) otherwise.
        raise NotImplementedError("SerialGsmNotifier.send_sms: implement AT+CMGS flow")

    def place_call(self, phone):
        # TODO: open the port, send "ATD<phone>;" and wait for "OK".
        # TODO: keep the call ringing for a few seconds, then hang up with "ATH".
        # TODO: return (True, response) on success, (False, error) otherwise.
        raise NotImplementedError("SerialGsmNotifier.place_call: implement ATD flow")


def dispatch(notifier: Notifier, event: dict, settings: dict) -> None:
    """Send the event through the channels the mode asks for; log one row per channel."""
    phone = settings["phone_number"]
    text = (
        f"ALERT: {event['person_count']} person(s) detected on {event['camera_id']} "
        f"at {event['timestamp']} (confidence {event['confidence']:.2f})"
    )
    for channel in CHANNELS[settings["mode"]]:
        try:
            if not phone:
                ok, details = False, "no phone number configured"
            elif channel == "sms":
                ok, details = notifier.send_sms(phone, text)
            else:
                ok, details = notifier.place_call(phone)
        except Exception as exc:  # a failing channel must not stop the next one
            ok, details = False, f"{type(exc).__name__}: {exc}"
        db.insert_notification(event["id"], channel, phone, "sent" if ok else "failed", details)
