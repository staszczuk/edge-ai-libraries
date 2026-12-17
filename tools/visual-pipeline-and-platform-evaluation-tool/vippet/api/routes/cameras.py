import logging
from contextlib import contextmanager
from typing import Annotated, Iterator, List, Optional

from fastapi import APIRouter, HTTPException, Query, Response
from fastapi.responses import JSONResponse

import api.api_schemas as schemas
from internal_types import (
    InternalCamera,
    InternalCameraProfileInfo,
    InternalGigECameraDetails,
    InternalNetworkCameraDetails,
    InternalPTZLimits,
    InternalPTZVector,
    InternalUSBCameraDetails,
)
from managers.camera_manager import CameraManager, CameraServiceError

router = APIRouter()
logger = logging.getLogger("api.routes.cameras")


@router.get(
    "",
    operation_id="get_cameras",
    response_model=List[schemas.Camera],
    summary="Get all cameras",
    responses={
        200: {
            "description": "List of all cameras successfully retrieved.",
            "model": List[schemas.Camera],
        },
        500: {
            "description": "Unexpected error when discovering cameras.",
            "model": schemas.MessageResponse,
        },
    },
)
def get_cameras():
    """
    **Get all cameras (USB, network and GigE Vision) available to the system.**

    ## Operation
    Combines results from USB, network and GigE Vision camera discovery to provide
    a comprehensive list of all available camera devices.

    1. Discover all USB cameras using v4l2-ctl or device scanning
    2. Discover all network cameras using various protocols
    3. Discover all GigE Vision cameras using Aravis
    4. Combine and return the complete list

    ## Parameters
    - **Path/Query parameters:** None

    ## Response Codes

    | Code | Description |
    |------|-------------|
    | 200 | JSON array of Camera objects (USB, network and GigE Vision cameras) |
    | 500 | `MessageResponse` - Unexpected error during discovery |

    ## Conditions

    ### ✅ Success
    - At least one discovery method succeeds
    - Results can be combined and returned
    - Empty list is returned if no cameras are found

    ### ❌ Failure
    - Both USB and network discovery fail
    - System error during discovery process

    ## Example Response

    ```json
    [
      {
        "device_id": "usb-camera-0",
        "device_name": "Integrated Camera",
        "device_type": "USB",
        "details": {
          "device_path": "/dev/video0",
          "resolution": "1920x1080"
        }
      },
      {
        "device_id": "network-camera-192.168.1.100-80",
        "device_name": "ONVIF Camera 192.168.1.100",
        "device_type": "NETWORK",
        "details": {
          "ip": "192.168.1.100",
          "port": 80,
          "profiles": []
        }
      },
      {
        "device_id": "gige-camera-basler-12345678",
        "device_name": "Basler acA1920-25gc",
        "device_type": "GIGE",
        "details": {
          "ip": "192.168.1.50",
          "vendor": "Basler",
          "model": "acA1920-25gc",
          "serial": "12345678",
          "current_capture": {
            "pixel_format": "BayerRG8",
            "width": 1920,
            "height": 1080,
            "fps": 25.0
          }
        }
      }
    ]
    ```
    """
    try:
        internal_cameras = CameraManager().discover_all_cameras()
        logger.debug(f"Discovered total {len(internal_cameras)} camera(s)")
        return [_internal_camera_to_api(cam) for cam in internal_cameras]
    except Exception:
        logger.error("Failed to discover cameras", exc_info=True)
        return JSONResponse(
            content=schemas.MessageResponse(
                message="Unexpected error when discovering cameras"
            ).model_dump(),
            status_code=500,
        )


@router.get(
    "/{camera_id}",
    operation_id="get_camera",
    response_model=schemas.Camera,
    summary="Get camera by ID",
    responses={
        200: {
            "description": "Camera successfully retrieved.",
            "model": schemas.Camera,
        },
        404: {
            "description": "Camera not found.",
            "model": schemas.MessageResponse,
        },
        500: {
            "description": "Unexpected error when retrieving camera.",
            "model": schemas.MessageResponse,
        },
    },
)
def get_camera(camera_id: str):
    """
    **Get a specific camera by its ID.**

    ## Operation
    Retrieves information about a single camera device using its unique identifier.
    The camera must be already discovered and cached.

    1. Search for the camera in the cached cameras list
    2. Return camera details if found

    ## Path Parameters
    - `camera_id` - The unique identifier of the camera (e.g., `"usb-camera-0"` or `"network-camera-192.168.1.100-80"`)

    ## Response Codes

    | Code | Description |
    |------|-------------|
    | 200 | JSON object containing camera details |
    | 404 | `MessageResponse` - Camera with the given ID not found |
    | 500 | `MessageResponse` - Unexpected error during retrieval |

    ## Conditions

    ### ✅ Success
    - Camera with the given ID exists in the cache

    ### ❌ Failure
    - Camera with the given ID does not exist → 404
    - System error during retrieval → 500

    ## Example Response

    ```json
    {
      "device_id": "usb-camera-0",
      "device_name": "Integrated Camera",
      "device_type": "USB",
      "details": {
        "device_path": "/dev/video0",
        "resolution": "1920x1080"
      }
    }
    ```
    """
    try:
        internal_camera = CameraManager().get_camera_by_id(camera_id)
        if internal_camera is None:
            logger.debug(f"Camera {camera_id} not found")
            raise HTTPException(
                status_code=404, detail=f"Camera with ID '{camera_id}' not found"
            )
        logger.debug(f"Retrieved camera {camera_id}")
        return _internal_camera_to_api(internal_camera)
    except HTTPException:
        raise
    except Exception:
        logger.error(f"Failed to retrieve camera {camera_id}", exc_info=True)
        return JSONResponse(
            content=schemas.MessageResponse(
                message="Unexpected error when retrieving camera"
            ).model_dump(),
            status_code=500,
        )


@router.post(
    "/{camera_id}/profiles",
    operation_id="load_camera_profiles",
    response_model=schemas.CameraAuthResponse,
    summary="Load camera ONVIF profiles",
    responses={
        200: {
            "description": "Camera profiles loaded successfully.",
            "model": schemas.CameraAuthResponse,
        },
        400: {
            "description": "Invalid camera ID format.",
            "model": schemas.MessageResponse,
        },
        401: {
            "description": "Failed to load profiles - invalid credentials.",
            "model": schemas.MessageResponse,
        },
        404: {
            "description": "Camera not found.",
            "model": schemas.MessageResponse,
        },
        500: {
            "description": "Unexpected error when loading camera profiles.",
            "model": schemas.MessageResponse,
        },
    },
)
def load_camera_profiles(camera_id: str, request: schemas.CameraProfilesRequest):
    """
    **Load ONVIF profiles from a network camera.**

    ## Operation
    Connects to a specific ONVIF-compatible network camera using the provided
    credentials and loads all available media profiles from the camera.

    1. Parse the `camera_id` to extract IP address and port
    2. Establish ONVIF connection with provided credentials
    3. Load all available media profiles from the camera
    4. Update the cached camera with profile information
    5. Return updated camera object

    ## Path Parameters
    - `camera_id` - Unique identifier of the camera (e.g., `"network-camera-192.168.1.100-80"`)

    ## Request Body
    **`CameraProfilesRequest`** with:
    - `username` *(required)* - ONVIF camera username
    - `password` *(required)* - ONVIF camera password

    ## Response Codes

    | Code | Description |
    |------|-------------|
    | 200 | `CameraAuthResponse` with updated camera object containing profiles |
    | 400 | `MessageResponse` - Invalid camera_id format |
    | 401 | `MessageResponse` - Credentials rejected by camera |
    | 404 | `MessageResponse` - Camera not found or not reachable |
    | 500 | `MessageResponse` - Unexpected error during profile loading |

    ## Conditions

    ### ✅ Success
    - Camera is reachable on the network
    - Credentials are valid
    - Camera supports ONVIF protocol

    ### ❌ Failure
    - Invalid camera_id format → 400
    - Camera is offline or unreachable → 404
    - Invalid credentials → 401

    ## Example Response

    ```json
    {
      "camera": {
        "device_id": "network-camera-192.168.1.100-80",
        "device_name": "ONVIF Camera 192.168.1.100",
        "device_type": "NETWORK",
        "details": {
          "ip": "192.168.1.100",
          "port": 80,
          "profiles": [
            {
              "name": "Profile_1",
              "rtsp_url": "rtsp://192.168.1.100:554/stream1",
              "resolution": "1920x1080",
              "encoding": "H264",
              "framerate": 30,
              "bitrate": 4096
            },
            {
              "name": "Profile_2",
              "rtsp_url": "rtsp://192.168.1.100:554/stream2",
              "resolution": "1280x720",
              "encoding": "H264",
              "framerate": 15,
              "bitrate": 2048
            }
          ]
        }
      }
    }
    ```
    """
    try:
        internal_camera = CameraManager().load_camera_profiles(
            camera_id, request.username, request.password
        )

        logger.debug(f"Successfully loaded profiles for camera {camera_id}")
        return schemas.CameraAuthResponse(
            camera=_internal_camera_to_api(internal_camera)
        )

    except CameraServiceError as e:
        status_code = e.status_code if e.status_code in (400, 401, 404) else 500
        logger.warning(
            f"Failed to load profiles for camera {camera_id}: "
            f"HTTP {e.status_code} {e.detail}"
        )
        raise HTTPException(status_code=status_code, detail=e.detail)
    except Exception as e:
        logger.error(f"Failed to load camera profiles: {e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="Unexpected error when loading camera profiles"
        )


# Status codes of sensor-manager PTZ errors that are passed through to the client.
PTZ_PASSTHROUGH_STATUS_CODES = (400, 401, 404, 409, 502)

PTZ_RESPONSES: dict = {
    400: {
        "description": "Not a network camera, or the profile does not support PTZ.",
        "model": schemas.MessageResponse,
    },
    401: {
        "description": "The camera rejected the stored credentials.",
        "model": schemas.MessageResponse,
    },
    404: {
        "description": "Camera or profile not found, or camera not reachable.",
        "model": schemas.MessageResponse,
    },
    409: {
        "description": "Camera not authorized - load its profiles first.",
        "model": schemas.MessageResponse,
    },
    500: {
        "description": "Unexpected error or camera service unavailable.",
        "model": schemas.MessageResponse,
    },
    502: {
        "description": "The camera rejected the PTZ request.",
        "model": schemas.MessageResponse,
    },
}


@contextmanager
def _ptz_errors(camera_id: str) -> Iterator[None]:
    """Map errors of CameraManager PTZ calls to HTTP errors."""
    try:
        yield
    except CameraServiceError as e:
        logger.warning(
            f"PTZ request for camera {camera_id} failed: HTTP {e.status_code} {e.detail}"
        )
        if e.status_code in PTZ_PASSTHROUGH_STATUS_CODES:
            raise HTTPException(status_code=e.status_code, detail=e.detail)
        raise HTTPException(status_code=500, detail=e.detail)
    except Exception as e:
        logger.error(f"PTZ request for camera {camera_id} failed: {e}", exc_info=True)
        raise HTTPException(
            status_code=500, detail="Unexpected error when controlling PTZ"
        )


def _ptz_limits_to_api(limits: InternalPTZLimits) -> schemas.PTZLimits:
    return schemas.PTZLimits(
        pan=schemas.PTZRange(min=limits.pan.min, max=limits.pan.max),
        tilt=schemas.PTZRange(min=limits.tilt.min, max=limits.tilt.max),
        zoom=schemas.PTZRange(min=limits.zoom.min, max=limits.zoom.max),
    )


def _ptz_vector(
    vector: schemas.PTZPosition | schemas.PTZTranslation | schemas.PTZSpeed,
) -> InternalPTZVector:
    return InternalPTZVector(pan=vector.pan, tilt=vector.tilt, zoom=vector.zoom)


@router.get(
    "/{camera_id}/ptz/status",
    operation_id="get_camera_ptz_status",
    response_model=schemas.PTZStatus,
    summary="Get camera PTZ status",
    responses={
        200: {"description": "Current PTZ status.", "model": schemas.PTZStatus},
        **PTZ_RESPONSES,
    },
)
def get_camera_ptz_status(
    camera_id: str,
    profile: Annotated[
        Optional[str],
        Query(
            max_length=schemas.PTZ_PROFILE_NAME_MAX_LENGTH,
            description="ONVIF profile name; by default the best profile is used if it "
            "supports PTZ, otherwise the first PTZ-capable profile.",
        ),
    ] = None,
):
    """
    **Get the pan/tilt/zoom position of an ONVIF network camera.**

    ## Operation
    Reads the PTZ status through sensor-manager, using the credentials supplied
    earlier with `POST /cameras/{camera_id}/profiles`.

    ## Path Parameters
    - `camera_id` - Unique identifier of the camera (e.g., `"network-camera-192.168.1.100-80"`)

    ## Query Parameters
    - `profile` *(optional)* - ONVIF profile name

    ## Response Codes

    | Code | Description |
    |------|-------------|
    | 200 | `PTZStatus` - Current position and movement state |
    | 400 | `MessageResponse` - Not a network camera, or the profile does not support PTZ |
    | 401 | `MessageResponse` - The camera rejected the stored credentials |
    | 404 | `MessageResponse` - Camera or profile not found, or camera not reachable |
    | 409 | `MessageResponse` - Camera not authorized (profiles not loaded) |
    | 422 | Validation error (value out of range, profile name too long) |
    | 500 | `MessageResponse` - Unexpected error or camera service unavailable |
    | 502 | `MessageResponse` - The camera rejected the PTZ request |

    ## Example Response

    ```json
    {
      "profile": "Profile_1",
      "position": {"pan": 0.25, "tilt": -0.1, "zoom": 0.0},
      "limits": {
        "pan": {"min": -1.0, "max": 1.0},
        "tilt": {"min": -1.0, "max": 1.0},
        "zoom": {"min": 0.0, "max": 0.5}
      },
      "pan_tilt_move_status": "IDLE",
      "zoom_move_status": "IDLE",
      "error": null,
      "utc_time": "2026-12-16T08:00:00Z"
    }
    ```
    """
    with _ptz_errors(camera_id):
        status = CameraManager().get_ptz_status(camera_id, profile)
    return schemas.PTZStatus(
        profile=status.profile,
        position=schemas.PTZVector(
            pan=status.position.pan,
            tilt=status.position.tilt,
            zoom=status.position.zoom,
        ),
        limits=_ptz_limits_to_api(status.limits) if status.limits else None,
        pan_tilt_move_status=status.pan_tilt_move_status,
        zoom_move_status=status.zoom_move_status,
        error=status.error,
        utc_time=status.utc_time,
    )


@router.post(
    "/{camera_id}/ptz/relative-move",
    operation_id="camera_ptz_relative_move",
    status_code=204,
    summary="Move camera relative to its current PTZ position",
    responses={204: {"description": "The camera accepted the move."}, **PTZ_RESPONSES},
)
def camera_ptz_relative_move(camera_id: str, request: schemas.PTZRelativeMoveRequest):
    """
    **Move an ONVIF network camera relative to its current PTZ position.**

    ## Operation
    Sends an ONVIF `RelativeMove` through sensor-manager. The call returns once the
    camera has accepted the command; poll `GET /cameras/{camera_id}/ptz/status`
    to follow the movement.

    ## Request Body
    **`PTZRelativeMoveRequest`** with:
    - `translation` *(required)* - Offset of each axis in [-1, 1]
    - `speed` *(optional)* - Speed of each axis in [0, 1]
    - `profile` *(optional)* - ONVIF profile name

    ## Response Codes

    | Code | Description |
    |------|-------------|
    | 204 | The camera accepted the move |
    | 400 | `MessageResponse` - Not a network camera, or the profile does not support PTZ |
    | 401 | `MessageResponse` - The camera rejected the stored credentials |
    | 404 | `MessageResponse` - Camera or profile not found, or camera not reachable |
    | 409 | `MessageResponse` - Camera not authorized (profiles not loaded) |
    | 422 | Validation error (value out of range, profile name too long) |
    | 500 | `MessageResponse` - Unexpected error or camera service unavailable |
    | 502 | `MessageResponse` - The camera rejected the PTZ request |
    """
    with _ptz_errors(camera_id):
        CameraManager().ptz_relative_move(
            camera_id,
            _ptz_vector(request.translation),
            _ptz_vector(request.speed) if request.speed else None,
            request.profile,
        )
    return Response(status_code=204)


@router.post(
    "/{camera_id}/ptz/absolute-move",
    operation_id="camera_ptz_absolute_move",
    status_code=204,
    summary="Move camera to an absolute PTZ position",
    responses={204: {"description": "The camera accepted the move."}, **PTZ_RESPONSES},
)
def camera_ptz_absolute_move(camera_id: str, request: schemas.PTZAbsoluteMoveRequest):
    """
    **Move an ONVIF network camera to an absolute PTZ position.**

    ## Operation
    Sends an ONVIF `AbsoluteMove` through sensor-manager. The call returns once the
    camera has accepted the command; poll `GET /cameras/{camera_id}/ptz/status`
    to follow the movement.

    ## Request Body
    **`PTZAbsoluteMoveRequest`** with:
    - `position` *(required)* - Pan and tilt in [-1, 1], zoom in [0, 1]; the camera may
      allow only part of these ranges (`limits` of `GET /cameras/{camera_id}/ptz/status`),
      and positions outside its limits are rejected with 400
    - `speed` *(optional)* - Speed of each axis in [0, 1]
    - `profile` *(optional)* - ONVIF profile name

    ## Response Codes

    | Code | Description |
    |------|-------------|
    | 204 | The camera accepted the move |
    | 400 | `MessageResponse` - Not a network camera, or the profile does not support PTZ |
    | 401 | `MessageResponse` - The camera rejected the stored credentials |
    | 404 | `MessageResponse` - Camera or profile not found, or camera not reachable |
    | 409 | `MessageResponse` - Camera not authorized (profiles not loaded) |
    | 422 | Validation error (value out of range, profile name too long) |
    | 500 | `MessageResponse` - Unexpected error or camera service unavailable |
    | 502 | `MessageResponse` - The camera rejected the PTZ request |
    """
    with _ptz_errors(camera_id):
        CameraManager().ptz_absolute_move(
            camera_id,
            _ptz_vector(request.position),
            _ptz_vector(request.speed) if request.speed else None,
            request.profile,
        )
    return Response(status_code=204)


# ------------------------------------------------------------------
# Conversion helpers: internal types -> API types
#
# These functions convert internal types returned by CameraManager
# into API schema types for HTTP responses. CameraManager works
# exclusively with internal types; conversion to API types happens
# only here in the route layer.
# ------------------------------------------------------------------


def _internal_profile_to_api(
    profile: InternalCameraProfileInfo,
) -> schemas.CameraProfileInfo:
    """
    Convert InternalCameraProfileInfo to API CameraProfileInfo.

    Args:
        profile: Internal camera profile.

    Returns:
        CameraProfileInfo ready for API response.
    """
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
    """
    Convert InternalCamera to API Camera.

    Converts internal camera details (USB, network or GigE Vision) to the
    corresponding API detail type.

    Args:
        camera: Internal camera object.

    Returns:
        Camera ready for API response.
    """
    api_details: (
        schemas.USBCameraDetails
        | schemas.NetworkCameraDetails
        | schemas.GigECameraDetails
    )
    if isinstance(camera.details, InternalUSBCameraDetails):
        best_capture = None
        if camera.details.best_capture is not None:
            best_capture = schemas.V4L2BestCapture(
                fourcc=camera.details.best_capture.fourcc,
                width=camera.details.best_capture.width,
                height=camera.details.best_capture.height,
                fps=camera.details.best_capture.fps,
            )
        api_details = schemas.USBCameraDetails(
            device_path=camera.details.device_path,
            best_capture=best_capture,
        )
    elif isinstance(camera.details, InternalNetworkCameraDetails):
        api_profiles = [_internal_profile_to_api(p) for p in camera.details.profiles]
        best_profile = None
        if camera.details.best_profile is not None:
            best_profile = _internal_profile_to_api(camera.details.best_profile)
        api_details = schemas.NetworkCameraDetails(
            ip=camera.details.ip,
            port=camera.details.port,
            profiles=api_profiles,
            best_profile=best_profile,
        )
    elif isinstance(camera.details, InternalGigECameraDetails):
        capture = camera.details.current_capture
        api_details = schemas.GigECameraDetails(
            ip=camera.details.ip,
            vendor=camera.details.vendor,
            model=camera.details.model,
            serial=camera.details.serial,
            current_capture=schemas.GigECapture(
                pixel_format=capture.pixel_format,
                width=capture.width,
                height=capture.height,
                fps=capture.fps,
            )
            if capture is not None
            else None,
        )
    else:
        raise ValueError(f"Unknown camera details type: {type(camera.details)}")

    return schemas.Camera(
        device_id=camera.device_id,
        device_name=camera.device_name,
        device_type=schemas.CameraType(camera.device_type.value),
        details=api_details,
    )
