# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
from contextlib import contextmanager
from typing import Annotated, Iterator, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.responses import JSONResponse

import src.api.schemas as schemas
from src.core.camera_manager import (
    CameraManager,
    CameraNotFoundError,
    CredentialsNotAvailableError,
)
from src.core.internal_types import (
    InternalCamera,
    InternalCameraProfileInfo,
    InternalGigECameraDetails,
    InternalNetworkCameraDetails,
    InternalPTZVector,
    InternalUSBCameraDetails,
)
from src.core.onvif import CameraAuthError, CameraUnreachableError
from src.core.ptz import PTZNotSupportedError, PTZOperationError

router = APIRouter()
logger = logging.getLogger("api.routes.sensors")

SensorId = Annotated[
    str,
    Path(
        max_length=schemas.SENSOR_ID_MAX_LENGTH,
        pattern=schemas.SENSOR_ID_PATTERN,
        description="Sensor identifier, e.g. `usb-camera-integrated-camera-0`, "
        "`network-camera-192.168.1.100-80` or `gige-camera-basler-aca1300-30gm-21234567`.",
    ),
]


def get_camera_manager(request: Request) -> CameraManager:
    return request.app.state.camera_manager


Manager = Annotated[CameraManager, Depends(get_camera_manager)]


@router.get(
    "",
    operation_id="get_sensors",
    response_model=List[schemas.Camera],
    summary="Get all sensors",
    responses={500: {"model": schemas.MessageResponse}},
)
def get_sensors(manager: Manager):
    """
    Return all USB cameras (enumerated live with `v4l2-ctl`), ONVIF network cameras
    (from the latest WS-Discovery sweep) and GigE Vision cameras (from the latest Aravis
    sweep). Previously loaded ONVIF profiles are preserved.
    """
    try:
        return [_internal_camera_to_api(cam) for cam in manager.discover_all_cameras()]
    except Exception:
        logger.error("Failed to discover sensors", exc_info=True)
        return JSONResponse(
            content=schemas.MessageResponse(
                message="Unexpected error when discovering sensors"
            ).model_dump(),
            status_code=500,
        )


@router.get(
    "/{sensor_id}",
    operation_id="get_sensor",
    response_model=schemas.Camera,
    summary="Get sensor by ID",
    responses={
        404: {"model": schemas.MessageResponse},
        500: {"model": schemas.MessageResponse},
    },
)
def get_sensor(sensor_id: SensorId, manager: Manager):
    """Return a single sensor by its identifier."""
    try:
        camera = manager.get_camera_by_id(sensor_id)
    except Exception:
        logger.error(f"Failed to retrieve sensor {sensor_id}", exc_info=True)
        return JSONResponse(
            content=schemas.MessageResponse(
                message="Unexpected error when retrieving sensor"
            ).model_dump(),
            status_code=500,
        )
    if camera is None:
        raise HTTPException(status_code=404, detail=f"Sensor with ID '{sensor_id}' not found")
    return _internal_camera_to_api(camera)


@router.post(
    "/{sensor_id}/profiles",
    operation_id="load_sensor_profiles",
    response_model=schemas.CameraAuthResponse,
    summary="Load ONVIF profiles of a network sensor",
    responses={
        400: {
            "model": schemas.MessageResponse,
            "description": "Invalid sensor ID or sensor not found.",
        },
        401: {"model": schemas.MessageResponse, "description": "Invalid credentials."},
        404: {"model": schemas.MessageResponse, "description": "Camera not reachable."},
        500: {"model": schemas.MessageResponse},
    },
)
def load_sensor_profiles(
    sensor_id: SensorId, request: schemas.CameraProfilesRequest, manager: Manager
):
    """
    Connect to an ONVIF network camera with the supplied credentials, read its media
    profiles and select the best one. On success the credentials are kept in memory for
    as long as the camera stays discovered, so that `GET /sensors/{sensor_id}/rtsp-url`
    can return authenticated RTSP URLs. They are never written to disk or logged.
    """
    try:
        camera = manager.load_camera_profiles(
            sensor_id, request.username, request.password.get_secret_value()
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except CameraNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except CameraAuthError:
        raise HTTPException(
            status_code=401, detail="Failed to load profiles - invalid credentials"
        ) from None
    except CameraUnreachableError:
        raise HTTPException(status_code=404, detail="Camera not reachable") from None
    except Exception:
        logger.error(f"Failed to load profiles for sensor {sensor_id}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="Unexpected error when loading camera profiles"
        ) from None

    return schemas.CameraAuthResponse(camera=_internal_camera_to_api(camera))


@router.get(
    "/{sensor_id}/rtsp-url",
    operation_id="get_sensor_rtsp_url",
    response_model=schemas.AuthenticatedRtspUrlResponse,
    summary="Get the authenticated RTSP URL of a network sensor profile",
    responses={
        400: {"model": schemas.MessageResponse, "description": "Not a network sensor."},
        404: {"model": schemas.MessageResponse, "description": "Sensor or profile not found."},
        409: {"model": schemas.MessageResponse, "description": "Profiles were not loaded."},
        500: {"model": schemas.MessageResponse},
    },
)
def get_sensor_rtsp_url(
    sensor_id: SensorId,
    manager: Manager,
    response: Response,
    profile: Annotated[
        Optional[str],
        Query(
            max_length=schemas.PROFILE_NAME_MAX_LENGTH,
            description="ONVIF profile name; the best profile is used when omitted.",
        ),
    ] = None,
):
    """
    Return the RTSP URL of an ONVIF profile with the credentials stored by
    `POST /sensors/{sensor_id}/profiles` embedded as percent-encoded `user:password@`.
    The response contains a secret: it is never cached (`Cache-Control: no-store`) and the
    service must not be exposed to untrusted networks.
    """
    try:
        profile_name, rtsp_url = manager.get_authenticated_rtsp_url(sensor_id, profile)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except CredentialsNotAvailableError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except CameraNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except Exception:
        logger.error(f"Failed to get RTSP URL for sensor {sensor_id}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="Unexpected error when getting RTSP URL"
        ) from None

    response.headers["Cache-Control"] = "no-store"
    return schemas.AuthenticatedRtspUrlResponse(profile=profile_name, rtsp_url=rtsp_url)


PTZ_PROFILE_DESCRIPTION = (
    "ONVIF profile name; when omitted, the best profile is used if it supports PTZ, "
    "otherwise the first PTZ-capable profile."
)

PTZ_RESPONSES: dict = {
    400: {
        "model": schemas.MessageResponse,
        "description": "Not a network sensor, or the profile does not support PTZ.",
    },
    401: {"model": schemas.MessageResponse, "description": "Stored credentials rejected."},
    404: {
        "model": schemas.MessageResponse,
        "description": "Sensor or profile not found, or camera not reachable.",
    },
    409: {"model": schemas.MessageResponse, "description": "Profiles were not loaded."},
    500: {"model": schemas.MessageResponse},
    502: {"model": schemas.MessageResponse, "description": "Camera rejected the PTZ request."},
}


@contextmanager
def _ptz_errors(sensor_id: str) -> Iterator[None]:
    """Map PTZ errors of CameraManager to HTTP errors."""
    try:
        yield
    except (ValueError, PTZNotSupportedError) as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    except CameraAuthError:
        raise HTTPException(
            status_code=401,
            detail="Camera rejected the stored credentials - load its profiles again",
        ) from None
    except CredentialsNotAvailableError as e:
        raise HTTPException(status_code=409, detail=str(e)) from None
    except CameraNotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from None
    except CameraUnreachableError:
        raise HTTPException(status_code=404, detail="Camera not reachable") from None
    except PTZOperationError as e:
        raise HTTPException(status_code=502, detail=str(e)) from None
    except Exception:
        logger.error(f"PTZ request failed for sensor {sensor_id}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="Unexpected error when controlling PTZ"
        ) from None


def _ptz_vector(
    vector: schemas.PTZPosition | schemas.PTZTranslation | schemas.PTZSpeed,
) -> InternalPTZVector:
    return InternalPTZVector(pan=vector.pan, tilt=vector.tilt, zoom=vector.zoom)


@router.get(
    "/{sensor_id}/ptz/status",
    operation_id="get_sensor_ptz_status",
    response_model=schemas.PTZStatusResponse,
    summary="Get the PTZ status of a network sensor",
    responses=PTZ_RESPONSES,
)
def get_sensor_ptz_status(
    sensor_id: SensorId,
    manager: Manager,
    profile: Annotated[
        Optional[str],
        Query(max_length=schemas.PROFILE_NAME_MAX_LENGTH, description=PTZ_PROFILE_DESCRIPTION),
    ] = None,
):
    """
    Read the current pan/tilt/zoom position and movement state of an ONVIF camera with the
    credentials stored by `POST /sensors/{sensor_id}/profiles`.
    """
    with _ptz_errors(sensor_id):
        profile_name, status = manager.get_ptz_status(sensor_id, profile)
    return schemas.PTZStatusResponse(
        profile=profile_name,
        position=schemas.PTZVector(
            pan=status.position.pan, tilt=status.position.tilt, zoom=status.position.zoom
        ),
        limits=schemas.PTZLimits(
            pan=schemas.PTZRange(min=status.limits.pan.min, max=status.limits.pan.max),
            tilt=schemas.PTZRange(min=status.limits.tilt.min, max=status.limits.tilt.max),
            zoom=schemas.PTZRange(min=status.limits.zoom.min, max=status.limits.zoom.max),
        ),
        pan_tilt_move_status=status.pan_tilt_move_status,
        zoom_move_status=status.zoom_move_status,
        error=status.error,
        utc_time=status.utc_time,
    )


@router.post(
    "/{sensor_id}/ptz/relative-move",
    operation_id="sensor_ptz_relative_move",
    status_code=204,
    summary="Move a network sensor relative to its current PTZ position",
    responses=PTZ_RESPONSES,
)
def sensor_ptz_relative_move(
    sensor_id: SensorId, request: schemas.PTZRelativeMoveRequest, manager: Manager
):
    """
    Send an ONVIF `RelativeMove`. The call returns once the camera has accepted the command;
    use `GET /sensors/{sensor_id}/ptz/status` to follow the movement.
    """
    with _ptz_errors(sensor_id):
        manager.ptz_relative_move(
            sensor_id,
            _ptz_vector(request.translation),
            _ptz_vector(request.speed) if request.speed else None,
            request.profile,
        )
    return Response(status_code=204)


@router.post(
    "/{sensor_id}/ptz/absolute-move",
    operation_id="sensor_ptz_absolute_move",
    status_code=204,
    summary="Move a network sensor to an absolute PTZ position",
    responses=PTZ_RESPONSES,
)
def sensor_ptz_absolute_move(
    sensor_id: SensorId, request: schemas.PTZAbsoluteMoveRequest, manager: Manager
):
    """
    Send an ONVIF `AbsoluteMove`. The position must lie within the `limits` reported by
    `GET /sensors/{sensor_id}/ptz/status` (400 otherwise). The call returns once the camera has
    accepted the command; use `GET /sensors/{sensor_id}/ptz/status` to follow the movement.
    """
    with _ptz_errors(sensor_id):
        manager.ptz_absolute_move(
            sensor_id,
            _ptz_vector(request.position),
            _ptz_vector(request.speed) if request.speed else None,
            request.profile,
        )
    return Response(status_code=204)


def _internal_profile_to_api(profile: InternalCameraProfileInfo) -> schemas.CameraProfileInfo:
    return schemas.CameraProfileInfo(
        name=profile.name,
        rtsp_url=profile.rtsp_url,
        resolution=profile.resolution,
        encoding=profile.encoding,
        framerate=profile.framerate,
        bitrate=profile.bitrate,
        ptz_supported=profile.ptz_supported,
    )


def _internal_camera_to_api(camera: InternalCamera) -> schemas.Camera:
    if isinstance(camera.details, InternalUSBCameraDetails):
        best_capture = None
        if camera.details.best_capture is not None:
            best_capture = schemas.V4L2BestCapture(
                fourcc=camera.details.best_capture.fourcc,
                width=camera.details.best_capture.width,
                height=camera.details.best_capture.height,
                fps=camera.details.best_capture.fps,
            )
        details: (
            schemas.USBCameraDetails | schemas.NetworkCameraDetails | schemas.GigECameraDetails
        ) = schemas.USBCameraDetails(
            device_path=camera.details.device_path,
            best_capture=best_capture,
        )
    elif isinstance(camera.details, InternalNetworkCameraDetails):
        best_profile = None
        if camera.details.best_profile is not None:
            best_profile = _internal_profile_to_api(camera.details.best_profile)
        details = schemas.NetworkCameraDetails(
            ip=camera.details.ip,
            port=camera.details.port,
            profiles=[_internal_profile_to_api(p) for p in camera.details.profiles],
            best_profile=best_profile,
        )
    elif isinstance(camera.details, InternalGigECameraDetails):
        current_capture = None
        if camera.details.current_capture is not None:
            current_capture = schemas.GigECapture(
                pixel_format=camera.details.current_capture.pixel_format,
                width=camera.details.current_capture.width,
                height=camera.details.current_capture.height,
                fps=camera.details.current_capture.fps,
            )
        details = schemas.GigECameraDetails(
            ip=camera.details.ip,
            vendor=camera.details.vendor,
            model=camera.details.model,
            serial=camera.details.serial,
            current_capture=current_capture,
        )
    else:
        raise ValueError(f"Unknown camera details type: {type(camera.details)}")

    return schemas.Camera(
        device_id=camera.device_id,
        device_name=camera.device_name,
        device_type=schemas.CameraType(camera.device_type.value),
        details=details,
    )
