"""Bench check for one ESP32-CAM before it is handed to the backend.

Checks, in order:
  1. GET /status   -> camera is on the network and reports its health
  2. GET /capture  -> a valid JPEG comes back (saved as bench_<name>.jpg)
  3. :81/stream    -> OpenCV reads frames from the MJPEG stream, the same way
                      app/sources.py MjpegSource does in the backend

Run it while the backend is NOT reading this camera (the stream serves one client).

Usage (from the repository root, venv active):
    python tools/check_camera.py 192.168.1.50
    python tools/check_camera.py 192.168.1.50 --seconds 30 --show
"""
import argparse
import json
import sys
import time
import urllib.request
from pathlib import Path

import cv2

MIN_OK_FPS = 3.0


def fail(message: str) -> None:
    print(f"FAIL  {message}")
    sys.exit(1)


def check_status(base: str) -> dict:
    try:
        with urllib.request.urlopen(f"{base}/status", timeout=5) as response:
            status = json.load(response)
    except Exception as exc:
        fail(f"/status unreachable: {exc}. Is the IP right, and is the PC on the same Wi-Fi?")
    print(
        f"OK    /status  name={status['name']} sensor={status['sensor']} frame={status['frame_size']} "
        f"psram={status['psram']} rssi={status['rssi']} dBm reset={status['reset_reason']}"
    )
    if status["sensor"] != "OV2640":
        print(f"WARN  sensor is {status['sensor']}, expected OV2640 on an AI-Thinker board")
    if not status["psram"]:
        print("WARN  no PSRAM detected: the camera falls back to QVGA with one frame buffer")
    if status["rssi"] < -75:
        print("WARN  weak Wi-Fi signal (below -75 dBm): expect dropped frames; move the camera or router closer")
    if status["reset_reason"] == "brownout":
        print("WARN  last reset was a BROWNOUT: the 5V supply is too weak")
    if status["stream_clients"]:
        print("WARN  another client is holding the stream; the stream check below will hang until it lets go")
    return status


def check_capture(base: str, name: str) -> None:
    try:
        with urllib.request.urlopen(f"{base}/capture", timeout=10) as response:
            content_type = response.headers.get("Content-Type", "")
            data = response.read()
    except Exception as exc:
        fail(f"/capture failed: {exc}")
    if not content_type.startswith("image/jpeg") or data[:2] != b"\xff\xd8":
        fail(f"/capture did not return a JPEG (Content-Type {content_type!r}, {len(data)} bytes)")
    out = Path.cwd() / f"bench_{name}.jpg"
    out.write_bytes(data)
    print(f"OK    /capture {len(data) / 1024:.1f} KB saved to {out.name}")


def check_stream(ip: str, seconds: float, show: bool) -> None:
    url = f"http://{ip}:81/stream"
    cap = cv2.VideoCapture(
        url,
        cv2.CAP_FFMPEG,
        [cv2.CAP_PROP_OPEN_TIMEOUT_MSEC, 8000, cv2.CAP_PROP_READ_TIMEOUT_MSEC, 8000],
    )
    if not cap.isOpened():
        fail(f"OpenCV could not open {url}")

    frames, started, shape = 0, time.monotonic(), None
    try:
        while time.monotonic() - started < seconds:
            ok, frame = cap.read()
            if not ok:
                fail(f"stream stopped after {frames} frames")
            frames += 1
            shape = frame.shape
            if show:
                cv2.imshow("check_camera (q to stop)", frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
    finally:
        cap.release()
        cv2.destroyAllWindows()

    elapsed = time.monotonic() - started
    fps = frames / elapsed if elapsed else 0.0
    print(f"OK    stream   {frames} frames in {elapsed:.1f} s = {fps:.1f} FPS, frame size {shape[1]}x{shape[0]}")
    if fps < MIN_OK_FPS:
        print(f"WARN  below {MIN_OK_FPS} FPS: check Wi-Fi signal and power before connecting the backend")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("ip", help="camera IP printed on the serial monitor")
    parser.add_argument("--seconds", type=float, default=15, help="how long to read the stream")
    parser.add_argument("--show", action="store_true", help="show the frames in a window")
    args = parser.parse_args()

    base = f"http://{args.ip}"
    status = check_status(base)
    check_capture(base, status["name"])
    check_stream(args.ip, args.seconds, args.show)
    print(f"\nPASS  {status['name']} is ready. Backend source: http://{args.ip}:81/stream")


if __name__ == "__main__":
    main()
