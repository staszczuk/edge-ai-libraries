# SPDX-FileCopyrightText: (C) 2026 Intel Corporation
# SPDX-License-Identifier: Apache-2.0

"""
CameraPreviewManager: live preview of ONVIF network cameras.

The H.264 RTSP stream of an authorized camera profile is relayed without
transcoding to the live stream server (mediamtx), which the UI plays over
WebRTC, exactly like the live preview of running pipelines. Each camera has at
most one relay, shared by all viewers. A relay runs only while its lease is
renewed by the UI and is stopped when the lease expires or the preview is
stopped explicitly.

Camera credentials are fetched from sensor-manager when a relay starts and are
passed to ``rtspsrc`` as properties; they are never written into a pipeline
description, logged or cached here.
"""

import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Protocol

from internal_types import (
    InternalCameraPreview,
    InternalCameraProfileInfo,
    InternalNetworkCameraDetails,
)
from managers.camera_manager import CameraManager
from utils import slugify_text

logger = logging.getLogger("camera_preview_manager")

LIVE_STREAM_SERVER_HOST: str = os.environ.get("LIVE_STREAM_SERVER_HOST", "mediamtx")
LIVE_STREAM_SERVER_PORT: str = os.environ.get("LIVE_STREAM_SERVER_PORT", "8554")
RTSPSRC_DEFAULT_LATENCY_MS: int = int(
    os.environ.get("RTSPSRC_DEFAULT_LATENCY_MS", "100")
)

# A relay keeps running for this long after the last start/renew request.
PREVIEW_LEASE_S: float = 30.0
_REAPER_INTERVAL_S: float = 2.0
_RELAY_STOP_TIMEOUT_S: float = 5.0

_H264_ENCODINGS = ("H264", "H.264")


class CameraPreviewError(Exception):
    """Camera preview request that cannot be served (HTTP status and detail)."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class PreviewRelay(Protocol):
    """Running RTSP relay of a camera stream to the live stream server."""

    def start(self) -> None: ...

    def stop(self) -> None: ...

    def is_running(self) -> bool: ...


RelayFactory = Callable[[str, Optional[str], Optional[str], str], PreviewRelay]


class GstPreviewRelay:
    """
    In-process GStreamer relay:
    ``rtspsrc ! rtph264depay ! h264parse ! rtspclientsink``.

    Only the video stream of the camera is selected. All state changes after
    start happen in the bus watch thread, which stops the pipeline on error,
    end of stream or ``stop()``.
    """

    def __init__(
        self,
        source_url: str,
        username: Optional[str],
        password: Optional[str],
        target_url: str,
    ) -> None:
        self._source_url = source_url
        self._username = username
        self._password = password
        self._target_url = target_url
        self._pipeline: Any = None
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()

    def start(self) -> None:
        import gi  # pyright: ignore[reportMissingImports]

        gi.require_version("Gst", "1.0")
        from gi.repository import Gst  # pyright: ignore[reportMissingImports]

        if not Gst.is_initialized():
            Gst.init(None)

        pipeline = Gst.parse_launch(
            "rtspsrc name=src protocols=tcp ! rtph264depay ! "
            "h264parse config-interval=-1 ! rtspclientsink name=sink protocols=tcp"
        )
        src = pipeline.get_by_name("src")
        # Set as properties, so the URL and credentials are never parsed as pipeline syntax.
        src.set_property("location", self._source_url)
        src.set_property("latency", RTSPSRC_DEFAULT_LATENCY_MS)
        if self._username is not None:
            src.set_property("user-id", self._username)
            src.set_property("user-pw", self._password or "")
        src.connect("select-stream", self._select_video_stream)
        pipeline.get_by_name("sink").set_property("location", self._target_url)

        if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            pipeline.set_state(Gst.State.NULL)
            raise RuntimeError("Failed to start the preview pipeline")

        self._pipeline = pipeline
        self._thread = threading.Thread(
            target=self._watch_bus, args=(Gst,), name="camera-preview", daemon=True
        )
        self._thread.start()

    @staticmethod
    def _select_video_stream(_src: Any, _index: int, caps: Any) -> bool:
        structure = caps.get_structure(0)
        return structure.get_string("media") == "video"

    def _watch_bus(self, Gst: Any) -> None:
        pipeline = self._pipeline
        if pipeline is None:
            return
        bus = pipeline.get_bus()
        try:
            while not self._stop_event.is_set():
                message = bus.timed_pop_filtered(
                    200 * Gst.MSECOND, Gst.MessageType.ERROR | Gst.MessageType.EOS
                )
                if message is None:
                    continue
                if message.type == Gst.MessageType.ERROR:
                    error, debug = message.parse_error()
                    source = message.src.get_name() if message.src else "pipeline"
                    logger.warning(
                        f"Camera preview relay stopped ({source}): {error.message}"
                    )
                    logger.debug(f"Camera preview relay error details: {debug}")
                else:
                    logger.info("Camera preview relay reached end of stream")
                break
        finally:
            pipeline.set_state(Gst.State.NULL)
            self._stop_event.set()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=_RELAY_STOP_TIMEOUT_S)

    def is_running(self) -> bool:
        return self._thread is not None and not self._stop_event.is_set()


def _is_h264(profile: InternalCameraProfileInfo) -> bool:
    return (
        bool(profile.rtsp_url) and (profile.encoding or "").upper() in _H264_ENCODINGS
    )


def select_preview_profile(
    details: InternalNetworkCameraDetails, profile_name: Optional[str] = None
) -> Optional[InternalCameraProfileInfo]:
    """
    Pick the H.264 profile to preview: the requested profile if it is H.264,
    otherwise the best profile if it is H.264, otherwise the first H.264 profile.

    Raises:
        CameraPreviewError: 404 if ``profile_name`` is not a profile of the camera.
    """
    candidates = []
    if profile_name is not None:
        requested = next((p for p in details.profiles if p.name == profile_name), None)
        if requested is None:
            raise CameraPreviewError(404, f"Profile '{profile_name}' not found")
        candidates.append(requested)
    if details.best_profile is not None:
        candidates.append(details.best_profile)
    candidates.extend(details.profiles)
    return next((p for p in candidates if _is_h264(p)), None)


@dataclass
class _Preview:
    relay: PreviewRelay
    profile: str
    expires_at: float


class CameraPreviewManager:
    """Thread-safe singleton managing the live preview relays of network cameras."""

    _instance: Optional["CameraPreviewManager"] = None
    _lock = threading.Lock()

    def __new__(cls) -> "CameraPreviewManager":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        if hasattr(self, "_initialized"):
            return
        self._initialized = True

        self._previews: Dict[str, _Preview] = {}
        self._previews_lock = threading.Lock()
        # Serializes starts, so concurrent requests for a camera create a single relay.
        self._start_lock = threading.Lock()
        self._reaper: Optional[threading.Thread] = None
        self._reaper_stop = threading.Event()
        # Overridable in tests.
        self._relay_factory: RelayFactory = GstPreviewRelay
        self._clock: Callable[[], float] = time.monotonic

    @staticmethod
    def stream_name(camera_id: str) -> str:
        return slugify_text(f"stream-camera-preview-{camera_id}")

    def _get_network_details(self, camera_id: str) -> InternalNetworkCameraDetails:
        manager = CameraManager()
        camera = manager.get_camera_by_id(camera_id)
        if camera is None:
            manager.discover_all_cameras()
            camera = manager.get_camera_by_id(camera_id)
        if camera is None:
            raise CameraPreviewError(404, f"Camera with ID '{camera_id}' not found")
        if not isinstance(camera.details, InternalNetworkCameraDetails):
            raise CameraPreviewError(
                400, "Live preview is supported only for network cameras"
            )
        if not camera.details.profiles:
            raise CameraPreviewError(
                409,
                f"Camera '{camera_id}' is not authorized; "
                "authorize it again on the Cameras page",
            )
        return camera.details

    def start_preview(
        self, camera_id: str, profile_name: Optional[str] = None
    ) -> InternalCameraPreview:
        """
        Start the preview of a camera, or renew the lease of a running one.

        A running relay of another profile is replaced.

        Raises:
            CameraPreviewError: camera unknown, not a network camera, not authorized,
                without an H.264 profile, or the relay could not be started.
            CameraServiceError: sensor-manager has no credentials for the camera
                or is unreachable.
        """
        with self._start_lock:
            details = self._get_network_details(camera_id)
            profile = select_preview_profile(details, profile_name)
            if profile is None or not profile.rtsp_url:
                raise CameraPreviewError(
                    400, "Live preview requires an H.264 profile; the camera has none"
                )

            expires_at = self._clock() + PREVIEW_LEASE_S
            with self._previews_lock:
                current = self._previews.get(camera_id)
                if (
                    current is not None
                    and current.profile == profile.name
                    and current.relay.is_running()
                ):
                    current.expires_at = expires_at
                    return self._to_preview(camera_id, profile.name)
                self._previews.pop(camera_id, None)
            if current is not None:
                current.relay.stop()

            credentials = CameraManager().get_rtsp_credentials(profile.rtsp_url)
            username, password = credentials if credentials else (None, None)
            relay = self._relay_factory(
                profile.rtsp_url,
                username,
                password,
                f"rtsp://{LIVE_STREAM_SERVER_HOST}:{LIVE_STREAM_SERVER_PORT}/"
                f"{self.stream_name(camera_id)}",
            )
            try:
                relay.start()
            except Exception as e:
                logger.error(f"Failed to start preview of camera {camera_id}: {e}")
                raise CameraPreviewError(
                    500, "Failed to start the camera preview"
                ) from None

            with self._previews_lock:
                self._previews[camera_id] = _Preview(relay, profile.name, expires_at)
            self._ensure_reaper()
            logger.info(
                f"Started preview of camera {camera_id} (profile '{profile.name}')"
            )
            return self._to_preview(camera_id, profile.name)

    def _to_preview(self, camera_id: str, profile: str) -> InternalCameraPreview:
        return InternalCameraPreview(
            stream_name=self.stream_name(camera_id),
            profile=profile,
            lease_s=PREVIEW_LEASE_S,
        )

    def stop_preview(self, camera_id: str) -> None:
        """Stop the preview of a camera; does nothing if it is not running."""
        with self._previews_lock:
            preview = self._previews.pop(camera_id, None)
        if preview is not None:
            preview.relay.stop()
            logger.info(f"Stopped preview of camera {camera_id}")

    def stop_all(self) -> None:
        """Stop all previews and the lease reaper (application shutdown)."""
        self._reaper_stop.set()
        with self._previews_lock:
            previews = list(self._previews.values())
            self._previews.clear()
        for preview in previews:
            preview.relay.stop()

    def reap_expired(self) -> None:
        """Stop previews whose lease expired or whose relay stopped by itself."""
        now = self._clock()
        with self._previews_lock:
            expired = {
                camera_id: preview
                for camera_id, preview in self._previews.items()
                if preview.expires_at <= now or not preview.relay.is_running()
            }
            for camera_id in expired:
                del self._previews[camera_id]
        for camera_id, preview in expired.items():
            reason = (
                "relay stopped" if not preview.relay.is_running() else "lease expired"
            )
            preview.relay.stop()
            logger.info(f"Stopped preview of camera {camera_id} ({reason})")

    def _ensure_reaper(self) -> None:
        if self._reaper is not None and self._reaper.is_alive():
            return
        self._reaper_stop.clear()
        self._reaper = threading.Thread(
            target=self._run_reaper, name="camera-preview-reaper", daemon=True
        )
        self._reaper.start()

    def _run_reaper(self) -> None:
        while not self._reaper_stop.wait(_REAPER_INTERVAL_S):
            self.reap_expired()
