"""Dev on the corrected virtual scenes (the PTZ's own detections placing the
speaker, 2026-10-31): a head kept where it is, no lurch at arm, an ID kept.

The user's notes on 0c3b7d9: Q's full-body shot cut the head with 16-20%
empty floor under the soles; P at 5.5 s, "why did this fast motion start";
R seed 0 held a pair wide for three minutes.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from production_hub.tracking.frame_alignment import PtzFrameAlignment
from production_hub.tracking.models import BodyAnchors, NormalizedRect, TrackedSubject, TrackingSnapshot
from production_hub.tracking.ptz_automation import _LegsVisibility, _widened_to_extent, _with_body_boxes
from production_hub.tracking.ptz_geometry import PtzGeometryModel, PtzMotorPose
from production_hub.tracking.target_lock import _id_still_this_person
from production_hub.video.models import VideoSourceKey
from testing.harness.ptz_tracking import _detector_snapshot, build_geometry


def _sheared_geometry():
    """The PTZ's verticals slant in the reference, as the real calibration's do."""

    base = build_geometry()
    anchors = []
    for anchor in base.anchors:
        row0, row1, row2 = anchor.ptz_to_audience
        anchors.append(replace(anchor, ptz_to_audience=((row0[0], row0[1] + .25 * row1[1], row0[2]), row1, row2)))
    return PtzGeometryModel(Path("/approved/test.json"), "test", anchors)


def _aligned(geometry, pose, bounds):
    aligner = PtzFrameAlignment()
    first = _detector_snapshot(VideoSourceKey.PTZ, [(1, bounds, .9, 4)], 10.0)
    aligner.align(replace(first, frame_captured_monotonic=10.0), geometry, pose, 10.0)
    later = _detector_snapshot(VideoSourceKey.PTZ, [(1, bounds, .9, 4)], 10.25)
    box = aligner.align(replace(later, frame_captured_monotonic=10.0), geometry, pose, 10.25).subjects[0].bounds
    return box.x, box.y, box.width, box.height


def test_a_still_camera_gets_its_boxes_back_unchanged():
    tall = NormalizedRect(.40, .02, .20, .90)
    expected = pytest.approx((.40, .02, .20, .90))
    # Corners through a sheared calibration and back: 0.20 wide came back 0.45.
    assert _aligned(_sheared_geometry(), PtzMotorPose(42400, 34964, 3450), tall) == expected
    # Above the Audience camera's picture (the back of the platform): the
    # head was clamped down to its edge and framed on the headroom line.
    high = PtzMotorPose(42400, 31000, 3450)
    assert build_geometry().ptz_point_to_reference(.5, 0.0, high)[1] < 0.0
    assert _aligned(build_geometry(), high, tall) == expected


def _legs(hip_y, *, ankle_y=None, bottom=.63):
    body = BodyAnchors(head_x=.50, head_y=.19, head_top=.15, shoulder_x=.50, shoulder_y=.26,
                       hip_x=.50, hip_y=hip_y, ankle_x=None if ankle_y is None else .50, ankle_y=ankle_y)
    subject = TrackedSubject(1, NormalizedRect(.40, .15, .20, bottom - .15), .9, True, 10, 0.0, body=body)
    snapshot = TrackingSnapshot(VideoSourceKey.PTZ, subjects=(subject,))
    return _widened_to_extent(_with_body_boxes(snapshot, podium=False, full_width=False))


def test_hips_with_the_feet_below_the_frame_say_nothing_about_the_legs():
    # A preacher on the pulpit's step: hips just clear it, the feet they put
    # at 1.08 are behind it. Read as legs seen, the podium shot zoomed out
    # to fit them (3427 -> 2935) and back in when the hips dropped.
    assert _LegsVisibility().update(_legs(.63), 10.0) is None
    # Hips that put the feet in the picture with the box reaching them, or
    # feet seen, still say visible.
    assert _LegsVisibility().update(_legs(.45, bottom=.73), 10.0) is False
    assert _LegsVisibility().update(_legs(.63, ankle_y=.92), 10.0) is False
    # The same hips with the box ending well short of those feet: something
    # hides the legs (2026-11-02, the lectern in virtual P), once it holds.
    legs = _LegsVisibility()
    assert [legs.update(_legs(.45), 10.0 + k / 12) for k in range(36)][-1] is True


def test_a_person_revealed_under_the_same_head_keeps_their_id():
    def candidate(top, height):
        box = NormalizedRect(.48, top, .04, height)
        return SimpleNamespace(subject=SimpleNamespace(bounds=box), angular_height=height * 5000.0,
                               reference_bounds=box)

    predicted = NormalizedRect(.48, .30, .04, .08)
    locked = SimpleNamespace(ptz_height_samples=10, ptz_reference_height=.08 * 5000.0,
                             ptz_seen_monotonic=10.0, velocity_x=0.0)
    # Stepping out from behind the front row: 2.6x taller, the same head.
    assert _id_still_this_person(locked, candidate(.30, .21), predicted, 10.083)
    # Someone else's head, even at their height, is not them.
    assert not _id_still_this_person(locked, candidate(.40, .08), predicted, 10.083)
    # Much shorter is still someone else (the seated bystander).
    assert not _id_still_this_person(locked, candidate(.30, .03), predicted, 10.083)


def test_the_way_back_from_a_sprints_widening_is_not_a_creep():
    # After the sprint he stood centred at 0.24 of the frame for 10 s: the
    # lens tightened at the ordinary top speed, 8 (virtual 10-25 P, 144 s).
    from production_hub.core.config.models import PtzAutomationConfig
    from production_hub.tracking import velocity_controller as vc
    from production_hub.tracking.velocity_controller import SmoothPtzVelocityController
    from testing.tests.unit.test_dev_still_and_sprint import _crossing

    config = PtzAutomationConfig()
    ordinary = float(config.continuous_zoom_max_speed)
    sprinter = SmoothPtzVelocityController()
    _crossing(sprinter, -.8, frames=4)
    sprinter.halt()  # lost and found again: still the same sprint
    assert sprinter._tighten_speed(config, 12.0) == vc._SPRINT_RETURN_SPEED > ordinary
    assert sprinter._tighten_speed(config, 10.0 + vc._SPRINT_RETURN_SECONDS + 1.0) == ordinary
    walker = SmoothPtzVelocityController()
    _crossing(walker, -.15, frames=24)
    assert walker._tighten_speed(config, 12.0) == ordinary
