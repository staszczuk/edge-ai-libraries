# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace as NS
from unittest.mock import MagicMock, patch

import pytest
from dlstreamer.onvif import PTZStatus, PTZVector
from pydantic import SecretStr

from src.core.internal_types import InternalPTZLimits, InternalPTZRange, InternalPTZVector
from src.core.onvif import CameraAuthError, CameraUnreachableError
from src.core.ptz import (
    GENERIC_LIMITS,
    GENERIC_PAN_TILT_POSITION_SPACE,
    GENERIC_ZOOM_POSITION_SPACE,
    PTZ_REQUEST_TIMEOUT_S,
    PTZControllerPool,
    PTZOperationError,
    PTZOutOfRangeError,
    PTZTarget,
    limits_from_configuration,
)

CONTROLLER = "src.core.ptz._TimeoutPTZController"
NET_ID = "network-camera-192.168.1.100-80"


def _target(camera_id=NET_ID, profile="Main", username="admin"):
    return PTZTarget(
        camera_id=camera_id,
        hostname="192.168.1.100",
        port=80,
        profile_name=profile,
        profile_token=f"{profile}-token",
        ptz_configuration_token="cfg-0",
        username=username,
        password=SecretStr("secret"),
    )


@pytest.fixture
def created():
    """Patch PTZController so that every construction returns a new mock, recorded here."""
    controllers = []

    def _create(*args):
        controller = MagicMock(args=args)
        controllers.append(controller)
        return controller

    with patch(CONTROLLER, side_effect=_create):
        yield controllers


def test_controller_is_created_once_per_profile(created):
    pool = PTZControllerPool()

    pool.relative_move(_target(), InternalPTZVector(pan=0.1))
    pool.relative_move(_target(), InternalPTZVector(tilt=0.1))
    pool.relative_move(_target(profile="Sub"), InternalPTZVector(zoom=0.1))

    assert [c.args for c in created] == [
        ("192.168.1.100", 80, "Main-token", "admin", "secret"),
        ("192.168.1.100", 80, "Sub-token", "admin", "secret"),
    ]


def test_session_with_other_credentials_is_replaced(created):
    pool = PTZControllerPool()
    pool.relative_move(_target(username="old"), InternalPTZVector())

    pool.relative_move(_target(), InternalPTZVector())
    pool.relative_move(_target(), InternalPTZVector())

    assert [c.args[3] for c in created] == ["old", "admin"]
    created[0].close.assert_called_once()


def test_get_status_maps_library_status():
    with patch(CONTROLLER) as controller_cls:
        controller_cls.return_value.get_status.return_value = PTZStatus(
            position=PTZVector(pan=0.5, tilt=-0.25, zoom=0.1),
            pan_tilt_move_status="IDLE",
            zoom_move_status="MOVING",
            utc_time="2026-12-16T08:00:00Z",
        )

        status = PTZControllerPool().get_status(_target())

    assert status.position == InternalPTZVector(pan=0.5, tilt=-0.25, zoom=0.1)
    assert (status.pan_tilt_move_status, status.zoom_move_status, status.error) == (
        "IDLE",
        "MOVING",
        None,
    )
    assert status.utc_time == "2026-12-16T08:00:00Z"


def test_moves_pass_vectors_and_speed():
    with patch(CONTROLLER) as controller_cls:
        controller = controller_cls.return_value
        pool = PTZControllerPool()

        pool.relative_move(_target(), InternalPTZVector(pan=0.1, tilt=-0.2))
        pool.absolute_move(
            _target(), InternalPTZVector(pan=1, tilt=0, zoom=0.5), InternalPTZVector(1, 1, 0.5)
        )

    controller.relative_move.assert_called_once_with(PTZVector(pan=0.1, tilt=-0.2, zoom=0), None)
    controller.absolute_move.assert_called_once_with(
        PTZVector(pan=1, tilt=0, zoom=0.5), PTZVector(pan=1, tilt=1, zoom=0.5)
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (Exception("Sender not Authorized"), CameraAuthError),
        (ConnectionError("Max retries exceeded"), CameraUnreachableError),
        (Exception("Unknown error: Requested position out of bounds"), PTZOperationError),
    ],
)
def test_failures_are_classified_and_drop_the_session(error, expected):
    with patch(CONTROLLER) as controller_cls:
        controller_cls.return_value.get_status.side_effect = error
        pool = PTZControllerPool()

        with pytest.raises(expected) as exc_info:
            pool.get_status(_target())
        with pytest.raises(expected):
            pool.get_status(_target())

    assert controller_cls.call_count == 2
    assert controller_cls.return_value.close.call_count == 2
    if expected is PTZOperationError:
        assert str(exc_info.value) == "Camera rejected the PTZ request"


def test_retain_cameras_and_invalidate_drop_sessions(created):
    other = "network-camera-192.168.1.101-80"
    pool = PTZControllerPool()
    pool.relative_move(_target(), InternalPTZVector())
    pool.relative_move(_target(camera_id=other), InternalPTZVector())

    pool.retain_cameras([other])
    created[0].close.assert_called_once()
    created[1].close.assert_not_called()

    pool.invalidate(other)
    created[1].close.assert_called_once()

    pool.relative_move(_target(camera_id=other), InternalPTZVector())
    assert len(created) == 3


def test_onvif_session_uses_request_timeout():
    with patch("src.core.ptz.ONVIFCamera") as camera_cls:
        PTZControllerPool().get_status(_target())

    args, kwargs = camera_cls.call_args
    assert args == ("192.168.1.100", 80, "admin", "secret")
    assert kwargs["transport"].operation_timeout == PTZ_REQUEST_TIMEOUT_S
    camera_cls.return_value.create_ptz_service.return_value.GetStatus.assert_called_once_with(
        {"ProfileToken": "Main-token"}
    )


def _configuration(config_id="cfg-0", zoom_max=0.499949992, zoom_uri=GENERIC_ZOOM_POSITION_SPACE):
    return NS(
        token=config_id,
        PanTiltLimits=NS(
            Range=NS(
                URI=GENERIC_PAN_TILT_POSITION_SPACE,
                XRange=NS(Min=-0.5, Max=2.0),
                YRange=NS(Min=-1.0, Max=1.0),
            )
        ),
        ZoomLimits=NS(Range=NS(URI=zoom_uri, XRange=NS(Min=0.0, Max=zoom_max))),
    )


def test_limits_from_configuration():
    assert limits_from_configuration(_configuration()) == InternalPTZLimits(
        pan=InternalPTZRange(-0.5, 1.0),
        tilt=InternalPTZRange(-1.0, 1.0),
        zoom=InternalPTZRange(0.0, 0.499949992),
    )
    other_space = _configuration(zoom_uri="http://example.com/ZoomSpaces/Millimeter")
    assert limits_from_configuration(other_space).zoom == GENERIC_LIMITS.zoom
    assert limits_from_configuration(NS(PanTiltLimits=None, ZoomLimits=None)) == GENERIC_LIMITS


def test_status_reports_limits_of_the_profile_configuration():
    with patch(CONTROLLER) as controller_cls:
        controller = controller_cls.return_value
        controller.get_status.return_value = PTZStatus()
        controller.get_configurations.return_value = [
            _configuration(config_id="cfg-1", zoom_max=1.0),
            _configuration(config_id="cfg-0"),
        ]
        pool = PTZControllerPool()

        first = pool.get_status(_target())
        second = pool.get_status(_target())

    assert first.limits.zoom == InternalPTZRange(0.0, 0.499949992)
    assert second.limits == first.limits
    controller.get_configurations.assert_called_once()


def test_limits_fall_back_to_generic_when_configurations_fail():
    with patch(CONTROLLER) as controller_cls:
        controller = controller_cls.return_value
        controller.get_configurations.side_effect = Exception("Unknown error: Action failed")
        pool = PTZControllerPool()

        assert pool.get_status(_target()).limits == GENERIC_LIMITS
        pool.get_status(_target())

    assert controller.get_configurations.call_count == 2
    controller.close.assert_not_called()


def test_absolute_move_is_checked_against_limits():
    with patch(CONTROLLER) as controller_cls:
        controller = controller_cls.return_value
        controller.get_configurations.return_value = [_configuration()]
        pool = PTZControllerPool()

        with pytest.raises(PTZOutOfRangeError, match="Zoom must be between 0 and 0.5"):
            pool.absolute_move(_target(), InternalPTZVector(zoom=0.6))
        controller.absolute_move.assert_not_called()
        controller.close.assert_not_called()

        pool.absolute_move(_target(), InternalPTZVector(pan=-0.5, zoom=0.5))

    controller.absolute_move.assert_called_once_with(
        PTZVector(pan=-0.5, tilt=0.0, zoom=0.499949992), None
    )
