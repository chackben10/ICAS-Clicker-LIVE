"""Click-to-frame: aim the PTZ at a point or box chosen on the Audience view.

One absolute pan/tilt (and, for a dragged box, zoom) command per click,
computed from the active Camera Sync calibration. There is no continuous
tracking; the camera moves only when the operator clicks.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any

from production_hub.core.config.models import CameraSyncConfig
from production_hub.tracking.models import NormalizedRect
from production_hub.tracking.ptz_geometry import (
    PtzGeometryModel,
    PtzMotorPose,
    transform_live_rect_to_reference,
)
from production_hub.video.models import VideoSourceKey

# A box at least this large (in each dimension) sets the zoom; smaller is a click.
_DRAG_MINIMUM = 0.015


class ClickToFrameService:
    """Calibrated absolute framing commands for the click-to-frame view."""

    def __init__(
        self,
        video: Any,
        panasonic: Any,
        config: CameraSyncConfig,
        data_root: Path,
        logger: Any | None = None,
        *,
        geometry_loader: Any = PtzGeometryModel.load_active,
        panorama_geometry_loader: Any = PtzGeometryModel.load_active_panorama,
    ) -> None:
        self.video = video
        self.panasonic = panasonic
        self.config = config
        self.data_root = Path(data_root)
        self.logger = logger
        self.geometry_loader = geometry_loader
        self.panorama_geometry_loader = panorama_geometry_loader
        self._lock = threading.RLock()
        self.last_pose: PtzMotorPose | None = None
        self.commands_sent = 0

    def reconfigure(self, config: CameraSyncConfig) -> None:
        with self._lock:
            self.config = config

    def query_current_pose(self) -> PtzMotorPose:
        """Read the camera pose without moving it."""

        async def read() -> PtzMotorPose:
            pan, tilt = await self.panasonic.query_pan_tilt_position()
            zoom = await self.panasonic.query_zoom_position()
            return PtzMotorPose(int(pan), int(tilt), int(zoom))

        return asyncio.run(read())

    def frame_live_target(
        self,
        x: float,
        y: float,
        width: float = 0.0,
        height: float = 0.0,
    ) -> PtzMotorPose:
        """Frame a point or dragged box on the live Audience image.

        A point keeps the current optical zoom; a dragged box sets it.
        """

        lock = self.video.relocalization.snapshot()
        if not lock.motion_safe:
            raise ValueError("Live Audience calibration must be locked before click-to-frame.")
        audience = self.video.snapshot(VideoSourceKey.AUDIENCE)
        if audience.frame_age_seconds is None or audience.frame_age_seconds > 1.5:
            raise ValueError("The Audience camera does not have a fresh frame.")
        dragged = _dragged(width, height)
        live_target = (
            NormalizedRect(x, y, width, height) if dragged else self._click_box(x, y)
        ).clamped()
        reference_target = transform_live_rect_to_reference(
            live_target,
            lock.live_to_reference,
            lock.live_size,
            lock.reference_size,
        )
        return self._frame_reference_bounds(reference_target, dragged=dragged)

    def frame_reference_target(
        self,
        x: float,
        y: float,
        width: float = 0.0,
        height: float = 0.0,
    ) -> PtzMotorPose:
        """Frame a point or box on the extended calibration-reference canvas."""

        dragged = _dragged(width, height)
        target = NormalizedRect(float(x), float(y), float(width), float(height)) if dragged else self._click_box(x, y)
        return self._frame_reference_bounds(target, dragged=dragged)

    def frame_panorama_target(
        self,
        x: float,
        y: float,
        width: float = 0.0,
        height: float = 0.0,
    ) -> PtzMotorPose:
        """Frame a point or box in the canonical PTZ-panorama coordinates."""

        dragged = _dragged(width, height)
        target = NormalizedRect(float(x), float(y), float(width), float(height)) if dragged else self._click_box(x, y)
        return self._frame_reference_bounds(
            target,
            dragged=dragged,
            geometry_loader=self.panorama_geometry_loader,
        )

    def _click_box(self, x: float, y: float) -> NormalizedRect:
        automation = self.config.automation
        width = max(0.01, automation.click_target_width)
        height = max(0.01, automation.click_target_height)
        return NormalizedRect(float(x) - width / 2.0, float(y) - height / 2.0, width, height)

    def _frame_reference_bounds(
        self,
        reference_target: NormalizedRect,
        *,
        dragged: bool,
        geometry_loader: Any | None = None,
    ) -> PtzMotorPose:
        if not getattr(self.panasonic.config, "enabled", False):
            raise ValueError("The Panasonic AWP integration is disabled.")
        automation = self.config.automation
        geometry = (geometry_loader or self.geometry_loader)(self.data_root)
        actual = self.query_current_pose()
        desired = geometry.pose_for_target(
            reference_target,
            desired_frame_height=0.88 if dragged else 0.70,
        )
        if not dragged:
            desired = PtzMotorPose(desired.pan, desired.tilt, actual.zoom)

        async def send() -> PtzMotorPose:
            if not await self.panasonic.absolute_pan_tilt(desired.pan, desired.tilt):
                raise RuntimeError("Panasonic rejected the click-to-frame pan/tilt command.")
            if dragged and not await self.panasonic.absolute_zoom(desired.zoom):
                raise RuntimeError("Panasonic rejected the click-to-frame zoom command.")
            movement = max(
                abs(desired.pan - actual.pan) / 420.0,
                abs(desired.tilt - actual.tilt) / 280.0,
                abs(desired.zoom - actual.zoom) / 180.0 if dragged else 0.0,
            )
            deadline = time.monotonic() + max(8.0, min(20.0, 5.0 + movement))
            reached = actual
            while time.monotonic() < deadline:
                pan, tilt = await self.panasonic.query_pan_tilt_position()
                zoom = await self.panasonic.query_zoom_position()
                reached = PtzMotorPose(pan, tilt, zoom)
                if (
                    abs(pan - desired.pan) <= automation.pan_deadband_units
                    and abs(tilt - desired.tilt) <= automation.tilt_deadband_units
                    and (not dragged or abs(zoom - desired.zoom) <= automation.zoom_deadband_units)
                ):
                    return reached
                await asyncio.sleep(0.2)
            raise RuntimeError(
                "The PTZ accepted the framing command but stopped at "
                f"{reached.pan:04X}/{reached.tilt:04X}/{reached.zoom:03X}, "
                f"short of {desired.pan:04X}/{desired.tilt:04X}/{desired.zoom:03X}."
            )

        reached = asyncio.run(send())
        with self._lock:
            self.last_pose = reached
            self.commands_sent += 1
        self._log(
            "info",
            "ptz_click_to_frame_command",
            "Calibrated click-to-frame command sent",
            pan=desired.pan,
            tilt=desired.tilt,
            zoom=desired.zoom,
            dragged=dragged,
        )
        return reached

    def _log(self, level: str, event: str, message: str, **metadata: object) -> None:
        if self.logger is None:
            return
        getattr(self.logger, level)(event, message, **metadata)


def _dragged(width: float, height: float) -> bool:
    return float(width) >= _DRAG_MINIMUM and float(height) >= _DRAG_MINIMUM
