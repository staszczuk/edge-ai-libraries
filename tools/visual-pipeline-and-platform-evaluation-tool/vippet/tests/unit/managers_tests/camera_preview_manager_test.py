# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import unittest
from typing import List, Optional
from unittest.mock import MagicMock, patch

from internal_types import (
    InternalCamera,
    InternalCameraProfileInfo,
    InternalCameraType,
    InternalNetworkCameraDetails,
    InternalUSBCameraDetails,
)
from managers.camera_manager import CameraServiceError
from managers.camera_preview_manager import (
    PREVIEW_LEASE_S,
    CameraPreviewError,
    CameraPreviewManager,
    select_preview_profile,
)

NET_ID = "network-camera-192.168.1.100-80"
H264 = InternalCameraProfileInfo(
    name="Main", rtsp_url="rtsp://192.168.1.100:554/main", encoding="H264"
)
H264_SUB = InternalCameraProfileInfo(
    name="Sub", rtsp_url="rtsp://192.168.1.100:554/sub", encoding="H264"
)
JPEG = InternalCameraProfileInfo(
    name="Jpeg", rtsp_url="rtsp://192.168.1.100:554/jpeg", encoding="JPEG"
)


def _details(profiles, best=None) -> InternalNetworkCameraDetails:
    return InternalNetworkCameraDetails(
        ip="192.168.1.100",
        port=80,
        profiles=profiles,
        best_profile=best if best is not None else (profiles[0] if profiles else None),
    )


def _camera(details) -> InternalCamera:
    return InternalCamera(
        device_id=NET_ID,
        device_name="ONVIF Camera 192.168.1.100",
        device_type=InternalCameraType.NETWORK,
        details=details,
    )


class FakeRelay:
    def __init__(self, source_url, username, password, target_url, fail=False):
        self.args = (source_url, username, password, target_url)
        self.fail = fail
        self.running = False
        self.stopped = False

    def start(self):
        if self.fail:
            raise RuntimeError("no element rtspclientsink")
        self.running = True

    def stop(self):
        self.running = False
        self.stopped = True

    def is_running(self):
        return self.running


class TestSelectPreviewProfile(unittest.TestCase):
    def test_prefers_requested_then_best_then_first_h264(self):
        details = _details([JPEG, H264, H264_SUB], best=H264_SUB)

        self.assertIs(select_preview_profile(details, "Main"), H264)
        self.assertIs(select_preview_profile(details, "Jpeg"), H264_SUB)
        self.assertIs(select_preview_profile(details), H264_SUB)
        self.assertIs(select_preview_profile(_details([JPEG, H264], best=JPEG)), H264)

    def test_no_h264_profile(self):
        self.assertIsNone(select_preview_profile(_details([JPEG])))

    def test_unknown_profile(self):
        with self.assertRaises(CameraPreviewError) as ctx:
            select_preview_profile(_details([H264]), "Missing")
        self.assertEqual(ctx.exception.status_code, 404)


class TestCameraPreviewManager(unittest.TestCase):
    def setUp(self):
        CameraPreviewManager._instance = None
        self.camera_manager = MagicMock()
        self.camera_manager.get_camera_by_id.return_value = _camera(_details([H264]))
        self.camera_manager.get_rtsp_credentials.return_value = ("admin", "p@ss")
        patcher = patch(
            "managers.camera_preview_manager.CameraManager",
            return_value=self.camera_manager,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

        self.relays: List[FakeRelay] = []
        self.fail_start = False
        self.now = 1000.0
        self.manager = CameraPreviewManager()
        self.manager._relay_factory = self._make_relay
        self.manager._clock = lambda: self.now
        # The reaper is driven explicitly with reap_expired().
        self.manager._ensure_reaper = lambda: None

    def tearDown(self):
        CameraPreviewManager._instance = None

    def _make_relay(self, *args) -> FakeRelay:
        relay = FakeRelay(*args, fail=self.fail_start)
        self.relays.append(relay)
        return relay

    def test_start_relays_profile_with_credentials(self):
        preview = self.manager.start_preview(NET_ID)

        stream = "stream-camera-preview-network-camera-192.168.1.100-80"
        self.assertEqual(
            (preview.stream_name, preview.profile, preview.lease_s),
            (stream, "Main", PREVIEW_LEASE_S),
        )
        self.assertEqual(
            self.relays[0].args,
            (
                "rtsp://192.168.1.100:554/main",
                "admin",
                "p@ss",
                f"rtsp://mediamtx:8554/{stream}",
            ),
        )
        self.camera_manager.get_rtsp_credentials.assert_called_once_with(
            "rtsp://192.168.1.100:554/main"
        )

    def test_renew_keeps_relay_and_extends_lease(self):
        self.manager.start_preview(NET_ID)
        self.now += PREVIEW_LEASE_S - 1
        self.manager.start_preview(NET_ID)
        self.now += PREVIEW_LEASE_S - 1

        self.manager.reap_expired()

        self.assertEqual(len(self.relays), 1)
        self.assertTrue(self.relays[0].is_running())
        self.camera_manager.get_rtsp_credentials.assert_called_once()

    def test_expired_lease_stops_relay(self):
        self.manager.start_preview(NET_ID)
        self.now += PREVIEW_LEASE_S

        self.manager.reap_expired()

        self.assertTrue(self.relays[0].stopped)
        self.manager.start_preview(NET_ID)
        self.assertEqual(len(self.relays), 2)

    def test_profile_change_or_stopped_relay_restarts(self):
        self.camera_manager.get_camera_by_id.return_value = _camera(
            _details([H264, H264_SUB])
        )
        self.manager.start_preview(NET_ID)
        self.manager.start_preview(NET_ID, "Sub")
        self.assertTrue(self.relays[0].stopped)
        self.assertEqual(self.relays[1].args[0], "rtsp://192.168.1.100:554/sub")

        self.relays[1].running = False
        self.assertEqual(self.manager.start_preview(NET_ID, "Sub").profile, "Sub")
        self.assertEqual(len(self.relays), 3)

    def test_stop_preview(self):
        self.manager.start_preview(NET_ID)

        self.manager.stop_preview(NET_ID)
        self.manager.stop_preview(NET_ID)

        self.assertTrue(self.relays[0].stopped)

    def test_stop_all(self):
        self.manager.start_preview(NET_ID)
        self.manager.stop_all()
        self.assertTrue(self.relays[0].stopped)

    def _assert_error(self, status: int, camera: Optional[InternalCamera]):
        self.camera_manager.get_camera_by_id.return_value = camera
        with self.assertRaises(CameraPreviewError) as ctx:
            self.manager.start_preview(NET_ID)
        self.assertEqual(ctx.exception.status_code, status)
        self.assertEqual(self.relays, [])

    def test_errors(self):
        self._assert_error(404, None)
        self._assert_error(
            400,
            InternalCamera(
                device_id=NET_ID,
                device_name="USB",
                device_type=InternalCameraType.USB,
                details=InternalUSBCameraDetails(device_path="/dev/video0"),
            ),
        )
        self._assert_error(409, _camera(_details([])))
        self._assert_error(400, _camera(_details([JPEG])))

    def test_credentials_error_propagates(self):
        self.camera_manager.get_rtsp_credentials.side_effect = CameraServiceError(
            409, "not authorized"
        )
        with self.assertRaises(CameraServiceError):
            self.manager.start_preview(NET_ID)
        self.assertEqual(self.relays, [])

    def test_relay_start_failure(self):
        self.fail_start = True
        with self.assertRaises(CameraPreviewError) as ctx:
            self.manager.start_preview(NET_ID)
        self.assertEqual(ctx.exception.status_code, 500)
        self.fail_start = False
        self.manager.start_preview(NET_ID)
        self.assertTrue(self.relays[-1].is_running())


if __name__ == "__main__":
    unittest.main()
