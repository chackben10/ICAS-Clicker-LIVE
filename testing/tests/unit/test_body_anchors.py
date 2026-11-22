"""Torso and head anchors from body pose, carried beside the full box.

The full box (raised hands, outstretched arms) is for framing room and zoom;
the anchors are for pan and tilt (user design, 2026-10-25).
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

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


def _framing_run(frames, **kwargs):
    from testing.harness.ptz_tracking import pose_framing, run_scenario, scenario
    return run_scenario(
        scenario('torso-framing', frames, initial_pose=pose_framing(frames[0], occupancy=kwargs.pop('occupancy', .70)),
                 motion_easing_enabled=True, tracking_refinements_enabled=True),
        decision_interval=1 / 12,
    )


def test_an_arm_thrown_out_does_not_pan_the_camera():
    # User design 2026-10-25: limbs are for room and zoom, not pan. A still
    # speaker gesturing to one side used to drag the box centre and the camera.
    speaker = person('speaker', x=.50)
    frames = [[speaker]] * 30
    frames += [[speaker.moved(reach=(0.0, .03 * min(1.0, j / 4), 0.0))] for j in range(40)]
    frames += [[speaker]] * 30
    recording = _framing_run(frames)
    pans = [step.pan for step in recording.steps]
    assert max(pans) - min(pans) <= 20


def test_head_sits_on_the_headroom_line():
    from production_hub.tracking.velocity_controller import _HEADROOM
    from testing.harness.ptz_tracking import build_geometry, ptz_view_box, reference_rect_to_ptz_image
    from production_hub.tracking.ptz_geometry import PtzMotorPose
    speaker = person('speaker', x=.50)
    recording = _framing_run([[speaker]] * 120)
    final = recording.final
    view = ptz_view_box(build_geometry(), PtzMotorPose(final.pan, final.tilt, final.zoom))
    box = reference_rect_to_ptz_image(speaker.rect, view)
    head_top = speaker.body.between(speaker.rect, box).head_top
    assert abs(head_top - _HEADROOM) <= 0.05


def test_raised_hands_near_the_top_widen_the_shot_instead_of_cutting_them():
    from testing.harness.ptz_tracking import build_geometry, ptz_view_box, reference_rect_to_ptz_image
    from production_hub.tracking.ptz_geometry import PtzMotorPose
    speaker = person('speaker', x=.50)
    raised = speaker.moved(reach=(0.0, 0.0, .03))
    recording = _framing_run([[speaker]] * 40 + [[raised]] * 80)
    final = recording.final
    view = ptz_view_box(build_geometry(), PtzMotorPose(final.pan, final.tilt, final.zoom))
    assert reference_rect_to_ptz_image(raised.rect, view).y >= 0.0
    assert final.zoom < recording.steps[39].zoom


def test_body_box_spans_head_to_feet_and_the_full_width_unless_narrow():
    from production_hub.tracking.models import body_box
    box = NormalizedRect(.30, .20, .40, .40)  # an upper-body box, arms out
    body = BodyAnchors(head_x=.5, head_y=.24, head_top=.20, shoulder_x=.5, shoulder_y=.30,
                       hip_x=.5, hip_y=.50)
    wide = body_box(box, body)
    assert abs(wide.x - .30) < 1e-9 and abs(wide.width - .40) < 1e-9
    assert abs(wide.y + wide.height - (.20 + 1.95 * .30)) < 1e-9  # feet from the pose
    at_podium = body_box(box, body, podium=True)
    assert abs(at_podium.y + at_podium.height - .60) < 1e-9   # the lectern's edge
    narrow = body_box(box, body, full_width=False)
    assert narrow.width < wide.width and abs(narrow.x + narrow.width / 2 - .5) < 1e-9


def test_seen_ankles_place_the_feet_instead_of_the_hip_estimate():
    # Hips x 1.95 is an average; one person's hip joint sat low enough to
    # frame their feet 0.1 of the frame short. Vision's foot joints are
    # the ankles, and the sole is a little below them.
    from production_hub.tracking.models import body_box
    joints = {"head_joint": (.5, .24), "neck_1_joint": (.5, .28),
              "left_shoulder_1_joint": (.46, .30), "right_shoulder_1_joint": (.54, .30),
              "left_upLeg_joint": (.47, .60), "right_upLeg_joint": (.53, .60),
              "left_foot_joint": (.46, .88), "right_foot_joint": (.54, .90)}
    body = body_anchors(joints)
    assert abs(body.ankle_x - .50) < 1e-9 and abs(body.ankle_y - .89) < 1e-9
    box = body_box(NormalizedRect(.40, .20, .20, .75), body)
    feet = box.y + box.height
    assert abs(feet - (.89 + .06 * (.89 - body.head_top))) < 1e-9
    assert feet < body.head_top + 1.95 * (.60 - body.head_top)
    # An ankle carried over from earlier frames is not a seen ankle, and
    # the lectern view still stops at the lectern.
    remembered = replace(body, estimated=frozenset({"ankle_x", "ankle_y"}))
    estimate = body_box(NormalizedRect(.40, .20, .20, .75), remembered)
    assert abs(estimate.y + estimate.height - (body.head_top + 1.95 * (.60 - body.head_top))) < 1e-9
    lectern = body_box(NormalizedRect(.40, .20, .20, .40), body, podium=True)
    assert abs(lectern.y + lectern.height - .60) < 1e-9


def test_ankles_follow_the_box_and_the_api_reports_them():
    moved = BodyAnchors(head_top=.1, ankle_x=.5, ankle_y=.9).between(
        NormalizedRect(.4, .1, .2, .8), NormalizedRect(.5, .1, .2, .8))
    assert abs(moved.ankle_x - .6) < 1e-9 and abs(moved.ankle_y - .9) < 1e-9
    source = (Path(__file__).resolve().parents[3]
              / "Production_Hub_App/production_hub/api/routes/camera_tracking.py").read_text()
    assert '"ankleX"' in source and '"ankleY"' in source
