# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

import logging
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Optional, Tuple, TypeVar

from dlstreamer.onvif import PTZController, PTZVector
from onvif import ONVIFCamera
from pydantic import SecretStr
from zeep.transports import Transport

from src.core.internal_types import (
    InternalPTZLimits,
    InternalPTZRange,
    InternalPTZStatus,
    InternalPTZVector,
)
from src.core.onvif import CameraAuthError, CameraUnreachableError, classify_error

logger = logging.getLogger("ptz")

T = TypeVar("T")

# Without a timeout zeep waits forever for a camera that stops answering, which would block the
# profile lock and the request threads queued behind it.
PTZ_REQUEST_TIMEOUT_S = 10.0

GENERIC_PAN_TILT_POSITION_SPACE = (
    "http://www.onvif.org/ver10/tptz/PanTiltSpaces/PositionGenericSpace"
)
GENERIC_ZOOM_POSITION_SPACE = "http://www.onvif.org/ver10/tptz/ZoomSpaces/PositionGenericSpace"
GENERIC_LIMITS = InternalPTZLimits(
    pan=InternalPTZRange(-1.0, 1.0),
    tilt=InternalPTZRange(-1.0, 1.0),
    zoom=InternalPTZRange(0.0, 1.0),
)
# Limits reported by cameras are rounded (e.g. 0.49995); positions this close to a limit are
# moved onto it instead of being rejected.
LIMIT_TOLERANCE = 1e-3


class PTZNotSupportedError(Exception):
    """The selected ONVIF profile has no PTZ configuration."""


class PTZOperationError(RuntimeError):
    """The camera failed or rejected the PTZ request."""


class PTZOutOfRangeError(ValueError):
    """An absolute position is outside the limits of the PTZ configuration."""


@dataclass(frozen=True)
class PTZTarget:
    """ONVIF endpoint, profile and stored credentials a PTZ request is sent to."""

    camera_id: str
    hostname: str
    port: int
    profile_name: str
    profile_token: str
    ptz_configuration_token: Optional[str]
    username: str
    password: SecretStr

    @property
    def key(self) -> Tuple[str, str]:
        return self.camera_id, self.profile_token


class _TimeoutPTZController(PTZController):
    """PTZController whose ONVIF session uses a SOAP request timeout."""

    def _service(self):
        if self._ptz is None:
            self._client = ONVIFCamera(
                self.hostname,
                self.port,
                self.username,
                self.password,
                transport=Transport(
                    timeout=PTZ_REQUEST_TIMEOUT_S, operation_timeout=PTZ_REQUEST_TIMEOUT_S
                ),
            )
            self._ptz = self._client.create_ptz_service()
        return self._ptz


class _PoolEntry:
    def __init__(self, target: PTZTarget, controller: _TimeoutPTZController) -> None:
        self.target = target
        self.controller = controller
        # PTZController is not thread-safe; requests for one profile are serialized.
        self.lock = threading.Lock()
        self.limits: Optional[InternalPTZLimits] = None


def _to_ptz_vector(vector: InternalPTZVector) -> PTZVector:
    return PTZVector(pan=vector.pan, tilt=vector.tilt, zoom=vector.zoom)


def _range(space: Any, attribute: str, generic: InternalPTZRange) -> InternalPTZRange:
    """Intersect a range of a limits space with the generic range of the axis."""
    node = getattr(space, attribute, None)
    low, high = getattr(node, "Min", None), getattr(node, "Max", None)
    if low is None or high is None:
        return generic
    result = InternalPTZRange(max(float(low), generic.min), min(float(high), generic.max))
    return result if result.min <= result.max else generic


def _limits_space(limits: Any, generic_uri: str) -> Any:
    space = getattr(limits, "Range", None)
    uri = getattr(space, "URI", None)
    # Limits in other spaces (e.g. degrees) do not apply to generic positions.
    return space if uri in (None, generic_uri) else None


def limits_from_configuration(configuration: Any) -> InternalPTZLimits:
    """Read PanTiltLimits and ZoomLimits of an ONVIF PTZ configuration (generic space only)."""
    pan_tilt = _limits_space(
        getattr(configuration, "PanTiltLimits", None), GENERIC_PAN_TILT_POSITION_SPACE
    )
    zoom = _limits_space(getattr(configuration, "ZoomLimits", None), GENERIC_ZOOM_POSITION_SPACE)
    return InternalPTZLimits(
        pan=_range(pan_tilt, "XRange", GENERIC_LIMITS.pan),
        tilt=_range(pan_tilt, "YRange", GENERIC_LIMITS.tilt),
        zoom=_range(zoom, "XRange", GENERIC_LIMITS.zoom),
    )


def _fit(value: float, limits: InternalPTZRange, axis: str) -> float:
    if not limits.min - LIMIT_TOLERANCE <= value <= limits.max + LIMIT_TOLERANCE:
        raise PTZOutOfRangeError(
            f"{axis.capitalize()} must be between {round(limits.min, 3):g} and "
            f"{round(limits.max, 3):g} for this camera profile"
        )
    return min(max(value, limits.min), limits.max)


class PTZControllerPool:
    """Reuses one dlstreamer ``PTZController`` (and its ONVIF session) per camera profile."""

    def __init__(self) -> None:
        self._entries: Dict[Tuple[str, str], _PoolEntry] = {}
        self._lock = threading.Lock()

    def _get_entry(self, target: PTZTarget) -> _PoolEntry:
        stale = None
        with self._lock:
            entry = self._entries.get(target.key)
            # A session opened for other credentials or another endpoint is replaced, even if a
            # concurrent request recreated it after invalidate().
            if entry is not None and entry.target != target:
                stale, entry = entry, None
            if entry is None:
                entry = _PoolEntry(
                    target,
                    _TimeoutPTZController(
                        target.hostname,
                        target.port,
                        target.profile_token,
                        target.username,
                        target.password.get_secret_value(),
                    ),
                )
                self._entries[target.key] = entry
        if stale is not None:
            stale.controller.close()
        return entry

    def _drop(self, key: Tuple[str, str], entry: _PoolEntry) -> None:
        with self._lock:
            if self._entries.get(key) is entry:
                del self._entries[key]
        entry.controller.close()

    def invalidate(self, camera_id: str) -> None:
        """Drop the sessions of a camera, e.g. after its credentials changed."""
        self._retain(lambda cid: cid != camera_id)

    def retain_cameras(self, camera_ids: Iterable[str]) -> None:
        """Drop the sessions of cameras that are no longer discovered."""
        present = set(camera_ids)
        self._retain(lambda cid: cid in present)

    def _retain(self, keep: Callable[[str], bool]) -> None:
        with self._lock:
            dropped = [entry for key, entry in self._entries.items() if not keep(key[0])]
            self._entries = {key: e for key, e in self._entries.items() if keep(key[0])}
        for entry in dropped:
            entry.controller.close()

    def _run(self, target: PTZTarget, operation: Callable[[_PoolEntry], T]) -> T:
        """Run ``operation`` on the cached session; the session is dropped on any ONVIF failure.

        Raises:
            CameraAuthError: the camera rejected the stored credentials.
            CameraUnreachableError: the camera did not respond.
            PTZOutOfRangeError: an absolute position is outside the PTZ limits.
            PTZOperationError: any other ONVIF failure (e.g. a SOAP fault).
        """
        entry = self._get_entry(target)
        with entry.lock:
            try:
                return operation(entry)
            except PTZOutOfRangeError:
                raise
            except Exception as e:
                self._drop(target.key, entry)
                error = classify_error(f"{type(e).__name__}: {e}")
                logger.warning(
                    f"PTZ request to {target.hostname}:{target.port} "
                    f"(profile '{target.profile_name}') failed: {error}"
                )
                if isinstance(error, (CameraAuthError, CameraUnreachableError)):
                    raise error from None
                raise PTZOperationError("Camera rejected the PTZ request") from None

    @staticmethod
    def _get_limits(entry: _PoolEntry) -> InternalPTZLimits:
        """Return the limits of the profile's PTZ configuration, read once per session.

        The generic ranges are used (and not cached) if the configuration cannot be read.
        """
        if entry.limits is not None:
            return entry.limits
        try:
            configurations = list(entry.controller.get_configurations())
        except Exception as e:
            error = classify_error(f"{type(e).__name__}: {e}")
            if isinstance(error, (CameraAuthError, CameraUnreachableError)):
                raise
            logger.warning(f"Failed to read PTZ configurations, using generic limits: {error}")
            return GENERIC_LIMITS
        token = entry.target.ptz_configuration_token
        configuration = next(
            (c for c in configurations if getattr(c, "token", None) == token),
            configurations[0] if len(configurations) == 1 else None,
        )
        entry.limits = limits_from_configuration(configuration) if configuration else GENERIC_LIMITS
        return entry.limits

    def get_status(self, target: PTZTarget) -> InternalPTZStatus:
        status, limits = self._run(
            target, lambda e: (e.controller.get_status(), self._get_limits(e))
        )
        return InternalPTZStatus(
            position=InternalPTZVector(
                pan=status.position.pan, tilt=status.position.tilt, zoom=status.position.zoom
            ),
            limits=limits,
            pan_tilt_move_status=status.pan_tilt_move_status,
            zoom_move_status=status.zoom_move_status,
            error=status.error,
            utc_time=status.utc_time,
        )

    def relative_move(
        self,
        target: PTZTarget,
        translation: InternalPTZVector,
        speed: Optional[InternalPTZVector] = None,
    ) -> None:
        self._run(
            target,
            lambda e: e.controller.relative_move(
                _to_ptz_vector(translation), _to_ptz_vector(speed) if speed else None
            ),
        )

    def absolute_move(
        self,
        target: PTZTarget,
        position: InternalPTZVector,
        speed: Optional[InternalPTZVector] = None,
    ) -> None:
        """Move to ``position``, which must lie within the limits of the PTZ configuration.

        Raises:
            PTZOutOfRangeError: the position is outside the limits.
            See ``_run`` for the other errors.
        """

        def move(entry: _PoolEntry) -> None:
            limits = self._get_limits(entry)
            fitted = InternalPTZVector(
                pan=_fit(position.pan, limits.pan, "pan"),
                tilt=_fit(position.tilt, limits.tilt, "tilt"),
                zoom=_fit(position.zoom, limits.zoom, "zoom"),
            )
            entry.controller.absolute_move(
                _to_ptz_vector(fitted), _to_ptz_vector(speed) if speed else None
            )

        self._run(target, move)
