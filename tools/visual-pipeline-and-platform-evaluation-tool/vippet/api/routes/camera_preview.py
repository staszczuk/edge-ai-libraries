# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging

from fastapi import APIRouter, HTTPException, Response

import api.api_schemas as schemas
from managers.camera_manager import CameraServiceError
from managers.camera_preview_manager import CameraPreviewError, CameraPreviewManager

router = APIRouter()
logger = logging.getLogger("api.routes.camera_preview")

# Status codes of camera preview errors that are passed through to the client.
PREVIEW_PASSTHROUGH_STATUS_CODES = (400, 401, 404, 409)


@router.post(
    "/{camera_id}/preview",
    operation_id="start_camera_preview",
    response_model=schemas.CameraPreview,
    summary="Start or renew a camera live preview",
    responses={
        200: {"description": "Preview running.", "model": schemas.CameraPreview},
        400: {
            "description": "Not a network camera, or the camera has no H.264 profile.",
            "model": schemas.MessageResponse,
        },
        404: {
            "description": "Camera or profile not found.",
            "model": schemas.MessageResponse,
        },
        409: {
            "description": "Camera not authorized - load its profiles first.",
            "model": schemas.MessageResponse,
        },
        500: {
            "description": "The preview could not be started.",
            "model": schemas.MessageResponse,
        },
    },
)
def start_camera_preview(camera_id: str, request: schemas.CameraPreviewRequest):
    """
    **Start the live preview of an ONVIF network camera, or renew its lease.**

    ## Operation
    Relays the H.264 RTSP stream of an authorized camera profile, without
    transcoding, to the live stream server, which serves it over WebRTC at
    `/<stream_name>/whep`. A camera has at most one preview, shared by all
    viewers. The preview stops `lease_s` seconds after the last call unless the
    call is repeated, or when `DELETE /cameras/{camera_id}/preview` is called.

    ## Path Parameters
    - `camera_id` - Unique identifier of the camera (e.g., `"network-camera-192.168.1.100-80"`)

    ## Request Body
    **`CameraPreviewRequest`** with:
    - `profile` *(optional)* - ONVIF profile name, previewed if it is H.264;
      otherwise the best H.264 profile is used. Changing it restarts the preview.

    ## Response Codes

    | Code | Description |
    |------|-------------|
    | 200 | `CameraPreview` - Stream name, previewed profile and lease duration |
    | 400 | `MessageResponse` - Not a network camera, or no H.264 profile |
    | 401 | `MessageResponse` - Camera credentials rejected |
    | 404 | `MessageResponse` - Camera or profile not found |
    | 409 | `MessageResponse` - Camera not authorized |
    | 422 | Validation error (profile name too long) |
    | 500 | `MessageResponse` - The preview could not be started |

    ## Example Response

    ```json
    {
      "stream_name": "stream-camera-preview-network-camera-192.168.1.100-80",
      "profile": "Profile_1",
      "lease_s": 30.0
    }
    ```
    """
    try:
        preview = CameraPreviewManager().start_preview(camera_id, request.profile)
    except (CameraPreviewError, CameraServiceError) as e:
        logger.warning(
            f"Failed to start preview of camera {camera_id}: HTTP {e.status_code} {e.detail}"
        )
        status_code = (
            e.status_code if e.status_code in PREVIEW_PASSTHROUGH_STATUS_CODES else 500
        )
        raise HTTPException(status_code=status_code, detail=e.detail)
    except Exception as e:
        logger.error(
            f"Failed to start preview of camera {camera_id}: {e}", exc_info=True
        )
        raise HTTPException(
            status_code=500, detail="Unexpected error when starting the camera preview"
        )
    return schemas.CameraPreview(
        stream_name=preview.stream_name,
        profile=preview.profile,
        lease_s=preview.lease_s,
    )


@router.delete(
    "/{camera_id}/preview",
    operation_id="stop_camera_preview",
    status_code=204,
    summary="Stop a camera live preview",
    responses={204: {"description": "Preview stopped (or was not running)."}},
)
def stop_camera_preview(camera_id: str):
    """
    **Stop the live preview of a camera.**

    ## Operation
    Stops the relay started by `POST /cameras/{camera_id}/preview`. Stopping a
    preview that is not running succeeds as well.

    ## Path Parameters
    - `camera_id` - Unique identifier of the camera

    ## Response Codes

    | Code | Description |
    |------|-------------|
    | 204 | Preview stopped, or it was not running |
    """
    CameraPreviewManager().stop_preview(camera_id)
    return Response(status_code=204)
