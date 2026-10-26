"""Torso and head anchors from body pose, carried beside the full box.

The full box (raised hands, outstretched arms) is for framing room and zoom;
the anchors are for pan and tilt (user design, 2026-10-25).
"""
from __future__ import annotations

from production_hub.tracking.apple_vision import body_anchors, merge_pose_envelopes
from production_hub.tracking.association import SubjectAssociator
from production_hub.tracking.frame_alignment import _moved
from production_hub.tracking.models import BodyAnchors, NormalizedRect, PersonCandidate, TrackedSubject
from testing.harness.ptz_tracking import person


def test_anchors_use_whatever_head_and_torso_joints_were_found():
    # A speaker looking sideways: no nose, one ear (live 10-25 frame 1500).
    joints = {
        "left_ear_joint": (0.339, 0.290), "neck_1_joint": (0.389, 0.383),
        "left_shoulder_1_joint": (0.344, 0.390), "right_shoulder_1_joint": (0.434, 0.375),
        "root": (0.389, 0.655),
    }
    body = body_anchors(joints)
    assert (body.head_x, body.head_y) == (0.339, 0.290)
    assert abs(body.head_top - (0.290 - 0.75 * (0.383 - 0.290))) < 1e-9
    assert abs(body.shoulder_x - 0.389) < 1e-9 and body.hip_x == 0.389  # root stands in for hips
    assert abs(body.torso_x - 0.389) < 1e-9


def test_merged_box_keeps_the_pose_anchors():
    body = BodyAnchors(head_x=.5, head_y=.2, head_top=.15, shoulder_x=.5, shoulder_y=.3)
    rectangle = PersonCandidate(NormalizedRect(.42, .15, .16, .5), .9)
    # The pose envelope reaches a raised hand above the rectangle.
    merged = merge_pose_envelopes([rectangle], [(NormalizedRect(.40, .05, .24, .6), body)])
    assert merged[0].bounds.y == .05 and merged[0].body == body


def test_hidden_hips_are_estimated_so_the_torso_centre_does_not_jump():
    associator = SubjectAssociator()
    box = NormalizedRect(.40, .10, .20, .80)
    full = BodyAnchors(head_x=.50, head_y=.15, head_top=.10, shoulder_x=.52, shoulder_y=.25,
                       hip_x=.46, hip_y=.55)
    for i in range(3):
        associator.update([PersonCandidate(box, .9, full)], observed_monotonic=10 + i * .1)
    before = associator.visible_subjects()[0].body.torso_x
    # A lectern hides the hips: only head and shoulders are reported.
    hidden = BodyAnchors(head_x=.50, head_y=.15, head_top=.10, shoulder_x=.52, shoulder_y=.25)
    subject = associator.update([PersonCandidate(box, .9, hidden)], observed_monotonic=10.3)[0]
    assert "hip_x" in subject.body.estimated
    assert abs(subject.body.torso_x - before) < .005


def test_anchors_follow_the_box_briefly_when_pose_drops_out():
    associator = SubjectAssociator()
    body = BodyAnchors(head_x=.5, head_y=.2, head_top=.15, shoulder_x=.5, shoulder_y=.3)
    associator.update([PersonCandidate(NormalizedRect(.4, .1, .2, .8), .9, body)], observed_monotonic=10)
    moved = associator.update([PersonCandidate(NormalizedRect(.5, .1, .2, .8), .9)], observed_monotonic=10.1)[0]
    assert moved.body is not None and moved.body.head_x > .5
    assert moved.body.estimated
    gone = associator.update([PersonCandidate(NormalizedRect(.5, .1, .2, .8), .9)], observed_monotonic=11.5)[0]
    assert gone.body is None


def test_reprojection_moves_the_anchors_with_the_box():
    subject = TrackedSubject(1, NormalizedRect(.4, .2, .2, .6), .9, False, 5, 0.0,
                             BodyAnchors(head_x=.5, head_top=.2, shoulder_x=.5))
    moved = _moved(subject, NormalizedRect(.3, .1, .4, 1.2))
    assert abs(moved.body.head_x - .5) < 1e-9 and abs(moved.body.head_top - .1) < 1e-9


def test_simulated_reach_grows_the_box_but_not_the_torso():
    still = person("p", x=.5)
    reaching = still.moved(reach=(0.0, .05, .02))
    assert reaching.rect.width > still.rect.width and reaching.rect.y < still.rect.y
    assert reaching.body == still.body
    assert reaching.rect.center[0] != still.body.torso_x
