# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import unittest
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routes.camera_preview import router
from internal_types import InternalCameraPreview
from managers.camera_manager import CameraServiceError
from managers.camera_preview_manager import CameraPreviewError

URL = "/cameras/network-camera-192.168.1.100-80/preview"
NET_ID = "network-camera-192.168.1.100-80"


class TestCameraPreviewAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        app = FastAPI()
        app.include_router(router, prefix="/cameras")
        cls.client = TestClient(app)

    @patch("api.routes.camera_preview.CameraPreviewManager")
    def test_start_camera_preview(self, manager_cls):
        manager_cls.return_value.start_preview.return_value = InternalCameraPreview(
            stream_name="stream-camera-preview-x", profile="Main", lease_s=30.0
        )

        response = self.client.post(URL, json={"profile": "Main"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json(),
            {
                "stream_name": "stream-camera-preview-x",
                "profile": "Main",
                "lease_s": 30.0,
            },
        )
        manager_cls.return_value.start_preview.assert_called_once_with(NET_ID, "Main")

        self.client.post(URL, json={})
        manager_cls.return_value.start_preview.assert_called_with(NET_ID, None)

    @patch("api.routes.camera_preview.CameraPreviewManager")
    def test_start_camera_preview_errors(self, manager_cls):
        for error, status in [
            (CameraPreviewError(400, "no H.264 profile"), 400),
            (CameraPreviewError(404, "not found"), 404),
            (CameraPreviewError(409, "not authorized"), 409),
            (CameraPreviewError(500, "Failed to start the camera preview"), 500),
            (CameraServiceError(401, "credentials rejected"), 401),
            (CameraServiceError(500, "Camera service unavailable"), 500),
        ]:
            with self.subTest(error=error.detail):
                manager_cls.return_value.start_preview.side_effect = error
                response = self.client.post(URL, json={})
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["detail"], error.detail)

        manager_cls.return_value.start_preview.side_effect = RuntimeError("boom")
        response = self.client.post(URL, json={})
        self.assertEqual(response.status_code, 500)
        self.assertNotIn("boom", response.text)

    @patch("api.routes.camera_preview.CameraPreviewManager")
    def test_start_camera_preview_validates_profile(self, manager_cls):
        response = self.client.post(URL, json={"profile": "x" * 257})
        self.assertEqual(response.status_code, 422)
        manager_cls.return_value.start_preview.assert_not_called()

    @patch("api.routes.camera_preview.CameraPreviewManager")
    def test_stop_camera_preview(self, manager_cls):
        response = self.client.delete(URL)

        self.assertEqual(response.status_code, 204)
        manager_cls.return_value.stop_preview.assert_called_once_with(NET_ID)


if __name__ == "__main__":
    unittest.main()
