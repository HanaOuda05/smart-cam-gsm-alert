import unittest
from unittest.mock import MagicMock, patch
from urllib.error import URLError

import numpy as np

from app.sources import MjpegSource, SnapshotSource, make_source


class SnapshotSourceTests(unittest.TestCase):
    def test_camera_root_uses_capture_endpoint(self):
        source = make_source("http://192.168.100.80/")

        self.assertIsInstance(source, SnapshotSource)
        self.assertEqual(source.location, "http://192.168.100.80/capture")

    def test_snapshot_marks_connected_only_after_decoding_a_frame(self):
        source = SnapshotSource("http://camera/capture")
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {"Content-Type": "image/jpeg"}
        response.read.return_value = b"\xff\xd8jpeg-data"
        frame = np.zeros((2, 2, 3), dtype=np.uint8)

        with patch("app.sources.urlopen", return_value=response) as open_url, patch(
            "app.sources.cv2.imdecode", return_value=frame
        ):
            self.assertFalse(source.connected)
            self.assertIs(source.read(), frame)

        open_url.assert_called_once_with(source.location, timeout=3)
        self.assertTrue(source.connected)

    def test_snapshot_becomes_disconnected_when_frames_go_stale(self):
        source = SnapshotSource("http://camera/capture")
        source._last_frame_at = 0

        with patch("app.sources.time.monotonic", return_value=6):
            self.assertFalse(source.connected)

    def test_transient_snapshot_failure_keeps_recent_frame_connected(self):
        source = SnapshotSource("http://camera/capture")
        source._last_frame_at = 10

        with patch("app.sources.time.monotonic", return_value=11), patch(
            "app.sources.urlopen", side_effect=URLError("temporary network issue")
        ):
            self.assertIsNone(source.read())
            self.assertTrue(source.connected)

    def test_snapshot_retries_after_camera_returns(self):
        source = SnapshotSource("http://camera/capture")
        response = MagicMock()
        response.__enter__.return_value = response
        response.headers = {"Content-Type": "image/jpeg"}
        response.read.return_value = b"\xff\xd8jpeg-data"
        frame = np.zeros((2, 2, 3), dtype=np.uint8)

        with patch("app.sources.urlopen", side_effect=URLError("camera is off")):
            self.assertIsNone(source.read())
        self.assertFalse(source.connected)
        self.assertGreater(source._retry_at, 0)

        source._retry_at = 0
        with patch("app.sources.urlopen", return_value=response), patch(
            "app.sources.cv2.imdecode", return_value=frame
        ):
            self.assertIs(source.read(), frame)
        self.assertTrue(source.connected)

    def test_explicit_mjpeg_url_keeps_stream_adapter(self):
        self.assertIsInstance(make_source("http://192.168.100.80:81/stream"), MjpegSource)


if __name__ == "__main__":
    unittest.main()
