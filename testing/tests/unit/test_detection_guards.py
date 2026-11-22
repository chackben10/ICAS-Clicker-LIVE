"""Detection-side guards from main's 2026-09 tracking, kept under dev's tracking.

They sit in front of the tracking itself, so they survived dev's tracking
replacing main's: the conservative pose merge (the recorded drum-kit pose),
the appearance check on a lone-track handoff, the wide-camera windows fitted
to the drawn stage, and the measured AW-HE120 speed curve.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from production_hub.integrations.panasonic_awp import speed_model
from production_hub.tracking.apple_vision import merge_pose_envelopes
from production_hub.tracking.association import SubjectAssociator
from production_hub.tracking.models import BodyAnchors, NormalizedRect, PersonCandidate
from production_hub.tracking.service import _stage_detection_windows

# Torso colour signatures: 52 bins (12 hues x 4 saturations + 4 greys).
PINK_SARI = tuple([0.0] * 44 + [0.6, 0.0, 0.0, 0.0] + [0.0, 0.0, 0.1, 0.3])
PINK_SARI_TURNING = tuple([0.0] * 44 + [0.5, 0.1, 0.0, 0.0] + [0.0, 0.0, 0.15, 0.25])
BLACK_JACKET = tuple([0.0] * 48 + [0.7, 0.2, 0.0, 0.1])


def merge(rectangles, poses):
    return merge_pose_envelopes([PersonCandidate(NormalizedRect(*r), .9) for r in rectangles],
                                [NormalizedRect(*p) for p in poses], conservative=True)


def test_recorded_drum_kit_pose_cannot_pull_edge_subject_to_center():
    rectangle = (.8779,.0428,.1192,.7164)
    result = merge([rectangle], [(.4112,.0933,.5888,.744)])
    assert len(result) == 1
    assert result[0].bounds == NormalizedRect(*rectangle)


def test_recorded_outstretched_arms_remain_included_without_duplicate_person():
    result = merge([(.2833,.1923,.4326,.6345), (.3843,.195,.2307,.5844)],
                   [(.2053,.2426,.591,.6793)])
    assert len(result) == 1
    assert result[0].bounds.x == pytest.approx(.2053)
    assert result[0].bounds.width == pytest.approx(.591)


def test_distinct_people_and_standalone_pose_are_retained():
    result = merge([(.2,.2,.15,.6),(.4,.2,.15,.6)],
                   [(.19,.1,.17,.7),(.39,.1,.17,.7),(.8,.2,.1,.4)])
    assert len(result) == 3
    assert result[0].bounds.y == .1
    assert result[1].bounds.y == .1


def test_pose_enrichment_does_not_chain_across_multiple_poses():
    result = merge([(.4,.2,.15,.6)], [(.39,.15,.17,.65),(.30,.2,.3,.6)])
    assert len(result) == 1
    assert result[0].bounds.x == .39


@pytest.mark.parametrize("conservative", [False, True])
def test_both_merges_keep_the_pose_anchors_dev_framing_steers_by(conservative):
    body = BodyAnchors(head_x=.47, head_y=.12, shoulder_x=.47, shoulder_y=.22, hip_x=.47, hip_y=.45)
    pose = (NormalizedRect(.40, .05, .15, .62), body)
    [matched] = merge_pose_envelopes([PersonCandidate(NormalizedRect(.40, .08, .14, .58), .9)], [pose],
                                     conservative=conservative)
    assert matched.body == body
    [alone] = merge_pose_envelopes([], [pose], conservative=conservative)
    assert alone.body == body


@pytest.mark.parametrize("conservative", [False, True])
def test_a_pose_that_is_not_a_person_never_stands_alone(conservative):
    # The drum tower: a convincing skeleton with no rectangle and no face.
    tower = NormalizedRect(.55, .30, .06, .40)
    assert merge_pose_envelopes([], [tower], conservative=conservative, standalone=[False]) == []
    assert len(merge_pose_envelopes([], [tower], conservative=conservative, standalone=[True])) == 1


def test_association_does_not_hand_one_speakers_track_to_the_next() -> None:
    associator = SubjectAssociator()
    first = associator.update([PersonCandidate(NormalizedRect(0.05, 0.1, 0.25, 0.8), 0.6, appearance=PINK_SARI)],
                              observed_monotonic=1.0)
    second = associator.update([PersonCandidate(NormalizedRect(0.30, 0.1, 0.25, 0.8), 0.6, appearance=BLACK_JACKET)],
                               observed_monotonic=1.25)
    assert first[0].track_id not in {subject.track_id for subject in second if subject.last_seen_monotonic == 1.25}


def test_association_still_bridges_the_same_person() -> None:
    associator = SubjectAssociator()
    first = associator.update([PersonCandidate(NormalizedRect(0.05, 0.1, 0.25, 0.8), 0.6, appearance=PINK_SARI)],
                              observed_monotonic=1.0)
    second = associator.update(
        [PersonCandidate(NormalizedRect(0.30, 0.1, 0.25, 0.8), 0.6, appearance=PINK_SARI_TURNING)],
        observed_monotonic=1.25,
    )
    assert second[0].track_id == first[0].track_id


def test_wide_camera_windows_are_fitted_to_the_drawn_stage() -> None:
    point = lambda x, y: SimpleNamespace(x=x, y=y)  # noqa: E731
    stage = SimpleNamespace(enabled=True, source="audience", kind="stage",
                            points=[point(0.31, 0.02), point(0.77, 0.02), point(0.77, 0.23), point(0.31, 0.23)])
    floor = SimpleNamespace(enabled=True, source="audience", kind="front_stage",
                            points=[point(0.19, 0.19), point(0.80, 0.19), point(0.80, 0.36), point(0.19, 0.36)])
    windows = _stage_detection_windows([stage, floor])
    assert len(windows) == 4
    assert windows[0].x <= 0.14 and windows[-1].x + windows[-1].width >= 0.85
    # Tall enough for someone standing on the floor in front, not into the pews.
    assert all(0.35 <= item.height <= 0.40 for item in windows)
    assert _stage_detection_windows([]) == ()


def test_speed_with_zoom_is_modelled_from_the_measured_camera() -> None:
    assert 2700 < speed_model.rate("pan", 26, 2238) < 2900
    assert 350 < speed_model.rate("pan", 26, 3500) < 420
    # A 1 m/s walker at sermon zoom needs more than the live cap of 26.
    assert speed_model.offset_for_rate("pan", 620, 3500) > 26
    assert speed_model.offset_for_rate("pan", 10_000, 3500, maximum=44) == 44


def test_picture_speed_is_the_same_motion_at_any_zoom() -> None:
    assert speed_model.frame_units("pan", 2900) > speed_model.frame_units("pan", 3500)
    for zoom in (2400, 2900, 3500):
        offset = speed_model.offset_for_picture_speed("pan", 0.4, zoom)
        assert abs(speed_model.picture_speed("pan", offset, zoom) - 0.4) < 0.01
