# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

from dataclasses import dataclass, field
from enum import Enum
from typing import List, Optional, Union


class InternalCameraType(str, Enum):
    USB = "USB"
    NETWORK = "NETWORK"
    GIGE = "GIGE"


@dataclass
class InternalV4L2FormatSize:
    width: int
    height: int
    fps_list: List[float]


@dataclass
class InternalV4L2Format:
    fourcc: str
    sizes: List[InternalV4L2FormatSize]


@dataclass
class InternalV4L2BestCapture:
    fourcc: str
    width: int
    height: int
    fps: float


@dataclass
class InternalUSBCameraDetails:
    device_path: str
    best_capture: Optional[InternalV4L2BestCapture] = None


@dataclass
class InternalCameraProfileInfo:
    name: str
    rtsp_url: Optional[str] = None
    resolution: Optional[str] = None
    encoding: Optional[str] = None
    framerate: Optional[int] = None
    bitrate: Optional[int] = None
    # ONVIF profile and PTZ configuration tokens used by PTZ operations; not exposed by the API.
    token: Optional[str] = None
    ptz_configuration_token: Optional[str] = None
    ptz_supported: bool = False


@dataclass
class InternalNetworkCameraDetails:
    ip: str
    port: int
    profiles: List[InternalCameraProfileInfo] = field(default_factory=list)
    best_profile: Optional[InternalCameraProfileInfo] = None


@dataclass
class InternalGigECapture:
    pixel_format: Optional[str] = None
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None


@dataclass
class InternalGigECameraDetails:
    ip: str
    vendor: Optional[str] = None
    model: Optional[str] = None
    serial: Optional[str] = None
    current_capture: Optional[InternalGigECapture] = None


@dataclass
class InternalPTZVector:
    pan: float = 0.0
    tilt: float = 0.0
    zoom: float = 0.0


@dataclass
class InternalPTZRange:
    min: float
    max: float


@dataclass
class InternalPTZLimits:
    """Absolute position range of each axis allowed by the PTZ configuration."""

    pan: InternalPTZRange
    tilt: InternalPTZRange
    zoom: InternalPTZRange


@dataclass
class InternalPTZStatus:
    position: InternalPTZVector
    limits: InternalPTZLimits
    pan_tilt_move_status: Optional[str] = None
    zoom_move_status: Optional[str] = None
    error: Optional[str] = None
    utc_time: Optional[str] = None


@dataclass
class InternalCamera:
    device_id: str
    device_name: str
    device_type: InternalCameraType
    details: Union[
        InternalUSBCameraDetails, InternalNetworkCameraDetails, InternalGigECameraDetails
    ]
