"""Click-to-frame: one calibrated absolute PTZ move per click or dragged box.

Kept from the PTZ automation suite when subject tracking was removed
(2026-11): the click-to-frame commands and the geometry they aim with.
"""

from __future__ import annotations

import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import pytest

from production_hub.calibration.relocalization import RelocalizationSnapshot, RelocalizationState
from production_hub.core.config.models import CameraSyncConfig
from production_hub.tracking.click_to_frame import ClickToFrameService
from production_hub.tracking.models import NormalizedRect
from production_hub.tracking.ptz_geometry import CalibrationPoseAnchor, PtzGeometryModel, PtzMotorPose
from production_hub.video.models import VideoSourceKey, VideoSourceSnapshot, VideoSourceState


def _locked() -> RelocalizationSnapshot:
    return RelocalizationSnapshot(
        state=RelocalizationState.LOCKED,
        approval_status="approved",
        reference_size=(1000, 1000),
        live_size=(1000, 1000),
    )


class _Relocalization:
    def __init__(self, snapshot: RelocalizationSnapshot) -> None:
        self.value = snapshot

    def snapshot(self) -> RelocalizationSnapshot:
        return self.value.copy()


class _Video:
    def __init__(self) -> None:
        self.relocalization = _Relocalization(_locked())
        self.video_snapshot = VideoSourceSnapshot(
            VideoSourceKey.AUDIENCE,
            VideoSourceState.RUNNING,
            last_frame_monotonic=time.monotonic(),
        )

    def snapshot(self, _source: VideoSourceKey) -> VideoSourceSnapshot:
        return self.video_snapshot.copy()


class _Panasonic:
    def __init__(self) -> None:
        self.config = SimpleNamespace(enabled=True)
        self.pose = PtzMotorPose(43700, 33900, 2000)
        self.pan_tilt_commands: list[tuple[int, int]] = []
        self.zoom_commands: list[int] = []

    async def query_pan_tilt_position(self):
        return self.pose.pan, self.pose.tilt

    async def query_zoom_position(self):
        return self.pose.zoom

    async def absolute_pan_tilt(self, pan: int, tilt: int) -> bool:
        self.pan_tilt_commands.append((pan, tilt))
        self.pose = PtzMotorPose(pan, tilt, self.pose.zoom)
        return True

    async def absolute_zoom(self, zoom: int) -> bool:
        self.zoom_commands.append(zoom)
        self.pose = PtzMotorPose(self.pose.pan, self.pose.tilt, zoom)
        return True


class _Geometry:
    map_path = Path("/approved/full_sync.json")

    def __init__(self) -> None:
        self.frame_heights: list[float] = []

    def pose_for_target(self, _target, *, desired_frame_height: float, desired_frame_width=None) -> PtzMotorPose:
        self.frame_heights.append(desired_frame_height)
        return PtzMotorPose(45000, 34500, 3000)


def _service(video=None, panasonic=None, **loaders) -> ClickToFrameService:
    return ClickToFrameService(
        video or _Video(),
        panasonic or _Panasonic(),
        CameraSyncConfig(),
        Path("/tmp"),
        **loaders,
    )


def _transform_for(center_x: float, center_y: float):
    return (
        (0.5, 0.0, (center_x - 0.25) * 1000.0),
        (0.0, 0.5, (center_y - 0.25) * 500.0),
        (0.0, 0.0, 1.0),
    )


def _grid_geometry() -> tuple[PtzGeometryModel, tuple[CalibrationPoseAnchor, ...]]:
    anchors = tuple(
        CalibrationPoseAnchor(
            name=f"{x}-{y}",
            center_x=x,
            center_y=y,
            footprint_width=0.50,
            footprint_height=0.50,
            motor=PtzMotorPose(round(42000 + x * 5000), round(33000 + y * 4000), 2000),
            ptz_size=(1000, 500),
            audience_size=(1000, 500),
            ptz_to_audience=_transform_for(x, y),
        )
        for x, y in ((0.30, 0.30), (0.70, 0.30), (0.30, 0.70), (0.70, 0.70))
    )
    return PtzGeometryModel(Path("/approved/map.json"), "now", anchors), anchors


def _panorama_geometry() -> PtzGeometryModel:
    def transform_for(center_x: float, center_y: float, footprint: float):
        return (
            (footprint, 0.0, (center_x - footprint / 2.0) * 1600.0),
            (0.0, footprint, (center_y - footprint / 2.0) * 900.0),
            (0.0, 0.0, 1.0),
        )

    anchors = tuple(
        CalibrationPoseAnchor(
            name=f"{x}-{y}@{zoom}",
            center_x=x,
            center_y=y,
            footprint_width=footprint,
            footprint_height=footprint,
            motor=PtzMotorPose(round(46000 - x * 9000), round(32000 + y * 5200), zoom),
            ptz_size=(1600, 900),
            audience_size=(1600, 900),
            ptz_to_audience=transform_for(x, y, footprint),
        )
        for zoom, footprint in ((1500, 0.62), (3500, 0.11))
        for x, y in ((0.30, 0.35), (0.70, 0.35), (0.30, 0.65), (0.70, 0.65))
    )
    return PtzGeometryModel(Path("/approved/panorama.json"), "now", anchors)


class ClickToFrameTests(unittest.TestCase):
    def test_click_to_frame_point_preserves_zoom_and_box_changes_zoom(self) -> None:
        panasonic = _Panasonic()
        geometry = _Geometry()
        service = _service(panasonic=panasonic, geometry_loader=lambda _root: geometry)

        point_pose = service.frame_live_target(0.45, 0.25)
        self.assertEqual(2000, point_pose.zoom)
        self.assertEqual([], panasonic.zoom_commands)

        box_pose = service.frame_live_target(0.30, 0.10, 0.25, 0.35)
        self.assertEqual(3000, box_pose.zoom)
        self.assertEqual([3000], panasonic.zoom_commands)
        self.assertEqual([0.70, 0.88], geometry.frame_heights)
        self.assertEqual(2, service.commands_sent)
        self.assertEqual(box_pose, service.last_pose)

    def test_click_to_frame_reference_does_not_require_live_audience_lock(self) -> None:
        video = _Video()
        video.relocalization.value.state = RelocalizationState.LOCKING
        panasonic = _Panasonic()
        service = _service(video, panasonic, geometry_loader=lambda _root: _Geometry())

        pose = service.frame_reference_target(-0.05, 0.30)

        self.assertEqual((pose.pan, pose.tilt), panasonic.pan_tilt_commands[-1])

    def test_click_to_frame_panorama_uses_ptz_native_geometry(self) -> None:
        panasonic = _Panasonic()
        panorama_geometry = _Geometry()
        service = _service(
            panasonic=panasonic,
            geometry_loader=lambda _root: self.fail("Audience geometry must not serve a panorama click"),
            panorama_geometry_loader=lambda _root: panorama_geometry,
        )

        pose = service.frame_panorama_target(-0.20, 0.35)

        self.assertEqual((pose.pan, pose.tilt), panasonic.pan_tilt_commands[-1])
        self.assertEqual([0.70], panorama_geometry.frame_heights)

    def test_live_click_needs_a_locked_calibration_and_a_fresh_frame(self) -> None:
        video = _Video()
        video.relocalization.value.state = RelocalizationState.LOCKING
        panasonic = _Panasonic()
        with self.assertRaisesRegex(ValueError, "calibration must be locked"):
            _service(video, panasonic, geometry_loader=lambda _root: _Geometry()).frame_live_target(0.5, 0.5)
        video = _Video()
        video.video_snapshot = VideoSourceSnapshot(VideoSourceKey.AUDIENCE, VideoSourceState.RUNNING)
        with self.assertRaisesRegex(ValueError, "fresh frame"):
            _service(video, panasonic, geometry_loader=lambda _root: _Geometry()).frame_live_target(0.5, 0.5)
        self.assertEqual([], panasonic.pan_tilt_commands)

    def test_a_disabled_panasonic_is_never_commanded(self) -> None:
        panasonic = _Panasonic()
        panasonic.config.enabled = False
        with self.assertRaisesRegex(ValueError, "disabled"):
            _service(panasonic=panasonic, geometry_loader=lambda _root: _Geometry()).frame_reference_target(0.5, 0.5)
        self.assertEqual([], panasonic.pan_tilt_commands)

    def test_geometry_extrapolates_within_calibrated_image_footprints(self) -> None:
        geometry, anchors = _grid_geometry()

        pose = geometry.pose_for_target(NormalizedRect(0.88, 0.40, 0.04, 0.08), desired_frame_height=0.70)

        self.assertTrue(geometry.contains_reference_point(0.90, 0.44))
        self.assertGreater(pose.pan, max(item.motor.pan for item in anchors))
        current_view = geometry.reference_polygon_for_pose(anchors[-1].motor)
        self.assertEqual(4, len(current_view))
        self.assertAlmostEqual(0.45, min(x for x, _y in current_view), places=5)
        self.assertAlmostEqual(0.95, max(x for x, _y in current_view), places=5)
        projected = geometry.ptz_rect_to_reference(
            NormalizedRect(0.45, 0.45, 0.10, 0.10),
            PtzMotorPose(44500, 35000, 2000),
        )
        self.assertAlmostEqual(0.50, projected.center[0], places=4)
        self.assertAlmostEqual(0.50, projected.center[1], places=4)

    def test_reference_rect_to_ptz_image_inverts_the_forward_projection(self) -> None:
        geometry, _anchors = _grid_geometry()
        pose = PtzMotorPose(44500, 35000, 2000)
        image = NormalizedRect(0.30, 0.25, 0.20, 0.40)
        recovered = geometry.reference_rect_to_ptz_image(geometry.ptz_rect_to_reference(image, pose), pose)
        for expected, actual in (
            (image.x, recovered.x),
            (image.y, recovered.y),
            (image.width, recovered.width),
            (image.height, recovered.height),
        ):
            self.assertAlmostEqual(expected, actual, places=9)

    def test_reference_rect_to_ptz_image_keeps_off_frame_targets_off_frame(self) -> None:
        geometry = _panorama_geometry()
        pose = PtzMotorPose(44500, 35000, 2400)
        right_edge = max(x for x, _y in geometry.reference_polygon_for_pose(pose))

        projected = geometry.reference_rect_to_ptz_image(NormalizedRect(right_edge + 0.05, 0.40, 0.03, 0.10), pose)

        self.assertGreater(projected.x, 1.0)
        self.assertGreater(projected.width, 0.0)


def test_profiles_saved_with_subject_tracking_still_load() -> None:
    from production_hub.core.config.models import AppConfig

    saved = AppConfig().to_dict()
    saved["integrations"]["camera_tracking"].update(
        enabled=True, analysis_fps=8.0, scene_regions=[{"id": "stage"}], relocalization_fps=1.5,
    )
    saved["integrations"]["camera_tracking"]["automation"].update(
        mode="subject", improved_tracking_enabled=True, click_target_width=0.2,
    )
    saved["integrations"]["visca"]["autofocus_toggles_subject_tracking"] = True

    config = AppConfig.from_dict(saved)

    sync = config.integrations.camera_tracking
    assert sync.relocalization_fps == pytest.approx(1.5)
    assert sync.automation.click_target_width == pytest.approx(0.2)
    assert "scene_regions" not in sync.to_dict()
    assert "autofocus_toggles_subject_tracking" not in config.integrations.visca.to_dict()


def test_a_saved_ptz_auto_track_key_loads_as_a_blank_key() -> None:
    from production_hub.integrations.stream_deck import COMMANDS, StreamDeckConfig, default_slots

    slots = default_slots()
    slots[21] = {"command": "tracking", "label": "PTZ Auto-Track", "color": "#245446", "icon": "tracking", "inputs": {}}
    slots[22] = {**slots[22], "icon": "tracking"}

    deck = StreamDeckConfig(slots=slots)

    assert "tracking" not in COMMANDS
    assert deck.slots[21]["command"] == "blank"
    assert deck.slots[22]["icon"] == "cue"
    assert all(slot["command"] != "tracking" for slot in default_slots())
