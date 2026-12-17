# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.api.routes import health, sensors
from src.core.camera_manager import CameraNotFoundError, CredentialsNotAvailableError
from src.core.internal_types import (
    InternalCamera,
    InternalCameraProfileInfo,
    InternalCameraType,
    InternalGigECameraDetails,
    InternalGigECapture,
    InternalNetworkCameraDetails,
    InternalPTZLimits,
    InternalPTZRange,
    InternalPTZStatus,
    InternalPTZVector,
    InternalUSBCameraDetails,
    InternalV4L2BestCapture,
)
from src.core.onvif import CameraAuthError, CameraUnreachableError
from src.core.ptz import PTZNotSupportedError, PTZOperationError, PTZOutOfRangeError

NET_ID = "network-camera-192.168.1.100-80"
CREDS = {"username": "admin", "password": "secret"}


def _usb_camera():
    return InternalCamera(
        device_id="usb-camera-integrated-camera-0",
        device_name="Integrated Camera",
        device_type=InternalCameraType.USB,
        details=InternalUSBCameraDetails(
            device_path="/dev/video0",
            best_capture=InternalV4L2BestCapture(fourcc="MJPG", width=1920, height=1080, fps=30),
        ),
    )


def _net_camera(profiles=None):
    profiles = profiles or []
    return InternalCamera(
        device_id=NET_ID,
        device_name="ONVIF Camera 192.168.1.100",
        device_type=InternalCameraType.NETWORK,
        details=InternalNetworkCameraDetails(
            ip="192.168.1.100",
            port=80,
            profiles=profiles,
            best_profile=profiles[0] if profiles else None,
        ),
    )


@pytest.fixture
def manager():
    return MagicMock()


def _gige_camera():
    return InternalCamera(
        device_id="gige-camera-basler-aca1300-30gm-21234567",
        device_name="Basler acA1300-30gm",
        device_type=InternalCameraType.GIGE,
        details=InternalGigECameraDetails(
            ip="192.168.10.20",
            vendor="Basler",
            model="acA1300-30gm",
            serial="21234567",
            current_capture=InternalGigECapture(
                pixel_format="Mono8", width=1280, height=1024, fps=30.0
            ),
        ),
    )


@pytest.fixture
def client(manager):
    app = FastAPI()
    app.include_router(health.router, prefix="/api/v1")
    app.include_router(sensors.router, prefix="/api/v1/sensors")
    app.state.camera_manager = manager
    return TestClient(app)


def test_health(client):
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"healthy": True}


def test_get_sensors(client, manager):
    manager.discover_all_cameras.return_value = [_usb_camera(), _net_camera()]

    response = client.get("/api/v1/sensors")

    assert response.status_code == 200
    data = response.json()
    assert [s["device_type"] for s in data] == ["USB", "NETWORK"]
    assert data[0]["details"] == {
        "device_path": "/dev/video0",
        "best_capture": {"fourcc": "MJPG", "width": 1920, "height": 1080, "fps": 30.0},
    }
    assert data[1]["details"] == {
        "ip": "192.168.1.100",
        "port": 80,
        "profiles": [],
        "best_profile": None,
    }


def test_get_sensors_gige(client, manager):
    manager.discover_all_cameras.return_value = [_gige_camera()]

    data = client.get("/api/v1/sensors").json()

    assert data[0]["device_type"] == "GIGE"
    assert data[0]["details"] == {
        "ip": "192.168.10.20",
        "vendor": "Basler",
        "model": "acA1300-30gm",
        "serial": "21234567",
        "current_capture": {"pixel_format": "Mono8", "width": 1280, "height": 1024, "fps": 30.0},
    }


def test_get_sensors_empty(client, manager):
    manager.discover_all_cameras.return_value = []
    assert client.get("/api/v1/sensors").json() == []


def test_get_sensors_error(client, manager):
    manager.discover_all_cameras.side_effect = RuntimeError("boom")
    response = client.get("/api/v1/sensors")
    assert response.status_code == 500
    assert response.json() == {"message": "Unexpected error when discovering sensors"}


def test_get_sensor(client, manager):
    manager.get_camera_by_id.return_value = _net_camera()
    response = client.get(f"/api/v1/sensors/{NET_ID}")
    assert response.status_code == 200
    assert response.json()["device_id"] == NET_ID
    manager.get_camera_by_id.assert_called_once_with(NET_ID)


def test_get_sensor_not_found(client, manager):
    manager.get_camera_by_id.return_value = None
    assert client.get("/api/v1/sensors/usb-camera-x-9").status_code == 404


def test_get_sensor_rejects_invalid_id(client, manager):
    assert client.get("/api/v1/sensors/bad%20id").status_code == 422
    assert client.get("/api/v1/sensors/" + "a" * 300).status_code == 422
    manager.get_camera_by_id.assert_not_called()


def test_load_sensor_profiles(client, manager):
    profile = InternalCameraProfileInfo(
        name="Main",
        rtsp_url="rtsp://192.168.1.100:554/main",
        resolution="1920x1080",
        encoding="H264",
        framerate=30,
        bitrate=4096,
        token="main-token",
        ptz_supported=True,
    )
    manager.load_camera_profiles.return_value = _net_camera([profile])

    response = client.post(f"/api/v1/sensors/{NET_ID}/profiles", json=CREDS)

    assert response.status_code == 200
    details = response.json()["camera"]["details"]
    assert details["best_profile"]["rtsp_url"] == "rtsp://192.168.1.100:554/main"
    assert details["profiles"][0]["resolution"] == "1920x1080"
    assert details["profiles"][0]["ptz_supported"] is True
    assert "token" not in details["profiles"][0]
    assert "secret" not in response.text
    manager.load_camera_profiles.assert_called_once_with(NET_ID, "admin", "secret")


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (ValueError("Invalid camera_id format"), 400, "Invalid camera_id format"),
        (CameraNotFoundError("not found"), 400, "not found"),
        (CameraAuthError("Sender not Authorized"), 401, "invalid credentials"),
        (CameraUnreachableError("timed out"), 404, "Camera not reachable"),
        (RuntimeError("zeep fault"), 500, "Unexpected error"),
    ],
)
def test_load_sensor_profiles_errors(client, manager, error, status, detail):
    manager.load_camera_profiles.side_effect = error

    response = client.post(f"/api/v1/sensors/{NET_ID}/profiles", json=CREDS)

    assert response.status_code == status
    assert detail in response.json()["detail"]


@pytest.mark.parametrize(
    "body",
    [
        {"password": "secret"},
        {"username": "admin"},
        {"username": "admin", "password": "x" * 257},
    ],
)
def test_load_sensor_profiles_validates_body(client, manager, body):
    response = client.post(f"/api/v1/sensors/{NET_ID}/profiles", json=body)
    assert response.status_code == 422
    manager.load_camera_profiles.assert_not_called()


def test_get_sensor_rtsp_url(client, manager):
    manager.get_authenticated_rtsp_url.return_value = ("Main", "rtsp://admin:secret@h/main")

    response = client.get(f"/api/v1/sensors/{NET_ID}/rtsp-url", params={"profile": "Main"})

    assert response.status_code == 200
    assert response.json() == {"profile": "Main", "rtsp_url": "rtsp://admin:secret@h/main"}
    assert response.headers["cache-control"] == "no-store"
    manager.get_authenticated_rtsp_url.assert_called_once_with(NET_ID, "Main")


def test_get_sensor_rtsp_url_defaults_to_best_profile(client, manager):
    manager.get_authenticated_rtsp_url.return_value = ("Main", "rtsp://admin:secret@h/main")

    assert client.get(f"/api/v1/sensors/{NET_ID}/rtsp-url").status_code == 200
    manager.get_authenticated_rtsp_url.assert_called_once_with(NET_ID, None)


@pytest.mark.parametrize(
    ("error", "status"),
    [
        (ValueError("Invalid camera type"), 400),
        (CameraNotFoundError("not found"), 404),
        (CredentialsNotAvailableError("not authorized"), 409),
        (RuntimeError("boom"), 500),
    ],
)
def test_get_sensor_rtsp_url_errors(client, manager, error, status):
    manager.get_authenticated_rtsp_url.side_effect = error

    response = client.get(f"/api/v1/sensors/{NET_ID}/rtsp-url")

    assert response.status_code == status


def test_get_sensor_rtsp_url_validates_profile(client, manager):
    response = client.get(f"/api/v1/sensors/{NET_ID}/rtsp-url", params={"profile": "x" * 257})
    assert response.status_code == 422
    manager.get_authenticated_rtsp_url.assert_not_called()


PTZ_URL = f"/api/v1/sensors/{NET_ID}/ptz"


def test_get_sensor_ptz_status(client, manager):
    manager.get_ptz_status.return_value = (
        "Main",
        InternalPTZStatus(
            position=InternalPTZVector(pan=0.5, tilt=-0.5, zoom=0.25),
            limits=InternalPTZLimits(
                pan=InternalPTZRange(-1.0, 1.0),
                tilt=InternalPTZRange(-1.0, 1.0),
                zoom=InternalPTZRange(0.0, 0.5),
            ),
            pan_tilt_move_status="IDLE",
            zoom_move_status="IDLE",
        ),
    )

    response = client.get(f"{PTZ_URL}/status", params={"profile": "Main"})

    assert response.status_code == 200
    assert response.json() == {
        "profile": "Main",
        "position": {"pan": 0.5, "tilt": -0.5, "zoom": 0.25},
        "limits": {
            "pan": {"min": -1.0, "max": 1.0},
            "tilt": {"min": -1.0, "max": 1.0},
            "zoom": {"min": 0.0, "max": 0.5},
        },
        "pan_tilt_move_status": "IDLE",
        "zoom_move_status": "IDLE",
        "error": None,
        "utc_time": None,
    }
    manager.get_ptz_status.assert_called_once_with(NET_ID, "Main")


def test_sensor_ptz_relative_move(client, manager):
    response = client.post(f"{PTZ_URL}/relative-move", json={"translation": {"pan": -0.1}})

    assert response.status_code == 204
    manager.ptz_relative_move.assert_called_once_with(
        NET_ID, InternalPTZVector(pan=-0.1, tilt=0.0, zoom=0.0), None, None
    )


def test_sensor_ptz_absolute_move(client, manager):
    body = {
        "profile": "Main",
        "position": {"pan": 1, "tilt": -1, "zoom": 0},
        "speed": {"pan": 0.5, "tilt": 0.5, "zoom": 1},
    }

    response = client.post(f"{PTZ_URL}/absolute-move", json=body)

    assert response.status_code == 204
    manager.ptz_absolute_move.assert_called_once_with(
        NET_ID,
        InternalPTZVector(pan=1, tilt=-1, zoom=0),
        InternalPTZVector(pan=0.5, tilt=0.5, zoom=1),
        "Main",
    )


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("relative-move", {}),
        ("relative-move", {"translation": {"pan": 1.5}}),
        ("relative-move", {"translation": {"zoom": "nan"}}),
        ("relative-move", {"translation": {}, "speed": {"pan": -0.1, "tilt": 0, "zoom": 0}}),
        ("relative-move", {"translation": {}, "profile": "x" * 257}),
        ("absolute-move", {"position": {"pan": 0, "tilt": 0}}),
        ("absolute-move", {"position": {"pan": 0, "tilt": 0, "zoom": -0.1}}),
        ("absolute-move", {"position": {"pan": 0, "tilt": "inf", "zoom": 0}}),
    ],
)
def test_sensor_ptz_move_validates_body(client, manager, path, body):
    assert client.post(f"{PTZ_URL}/{path}", json=body).status_code == 422
    manager.ptz_relative_move.assert_not_called()
    manager.ptz_absolute_move.assert_not_called()


@pytest.mark.parametrize(
    ("error", "status", "detail"),
    [
        (ValueError("Invalid camera type"), 400, "Invalid camera type"),
        (PTZNotSupportedError("does not support PTZ"), 400, "does not support PTZ"),
        (PTZOutOfRangeError("Zoom must be between 0 and 0.5"), 400, "Zoom must be between"),
        (CameraAuthError("Sender not Authorized"), 401, "rejected the stored credentials"),
        (CameraNotFoundError("not found"), 404, "not found"),
        (CameraUnreachableError("timed out"), 404, "Camera not reachable"),
        (CredentialsNotAvailableError("not authorized"), 409, "not authorized"),
        (PTZOperationError("Camera rejected the PTZ request"), 502, "rejected the PTZ request"),
        (RuntimeError("boom"), 500, "Unexpected error"),
    ],
)
def test_sensor_ptz_errors(client, manager, error, status, detail):
    manager.get_ptz_status.side_effect = error
    manager.ptz_relative_move.side_effect = error

    for response in (
        client.get(f"{PTZ_URL}/status"),
        client.post(f"{PTZ_URL}/relative-move", json={"translation": {"pan": 0.1}}),
    ):
        assert response.status_code == status
        assert detail in response.json()["detail"]
