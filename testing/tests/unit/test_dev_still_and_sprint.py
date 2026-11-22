"""Dev: one correction for a still subject; a sprint followed, not lost.

Virtual stage 2026-10-25 P on 32556f7, reviewed by the user 2026-10-30:
"the camera has cut off the subject head" and "from 5.4 seconds till now,
the ptz camera movement shouldn't have happened" (a lurch at arm, then 8 s
of tilt hunting on a preacher standing still), and "has completely lost the
subject" (a preacher running ~10 m across the front in 3.5 s at 141 s).
"""
from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path

from production_hub.core.config.models import PtzAutomationConfig
from production_hub.integrations.panasonic_awp import speed_model
from production_hub.tracking import velocity_controller as vc
from production_hub.tracking.models import NormalizedRect
from production_hub.tracking.ptz_automation import _lock_numbers
from production_hub.tracking.ptz_geometry import PtzGeometryModel, PtzMotorPose
from production_hub.tracking.velocity_controller import SmoothPtzVelocityController
from testing.harness import ptz_tracking as harness


def _still_correction(head0: float, *, zoom: int = 3427, seconds: float = 8.0):
    """A still subject, the camera's measured delays: 0.15 s to act on a
    command, 0.12 s motor easing, frames 0.25 s old when analysed."""

    delay, response, latency = .15, .12, .25
    controller, config = SmoothPtzVelocityController(), PtzAutomationConfig()
    span = speed_model.frame_units("tilt", zoom)
    t, step, tilt0 = 0.0, 1 / 200, 33349.0
    tilt, speed, target, pending = tilt0, 0.0, 0.0, []
    history = [(0.0, tilt)]

    def tilt_at(moment):
        for when, value in reversed(history):
            if when <= moment:
                return value
        return history[0][1]

    heads, commands, next_decision = [], [], 0.0
    while t < seconds:
        if t >= next_decision:
            seen = head0 + (tilt0 - tilt_at(t - latency)) / span
            box = NormalizedRect(.44, seen, .12, .40)
            command = controller.update(
                actual=PtzMotorPose(43780, round(tilt), zoom), desired=PtzMotorPose(43780, round(tilt), zoom),
                config=config, now=t, live_bounds=box, responsive_tracking=True, observed_at=t - latency,
                live_extent=box, live_torso=(.5, .5),
            )
            offset = command.tilt - 50
            # Panasonic tilt above 50 aims up: the coordinate falls.
            rate = 0.0 if offset == 0 else -math.copysign(speed_model.rate("tilt", abs(offset), zoom), offset)
            pending.append((t + delay, rate))
            commands.append(command.tilt)
            heads.append(head0 + (tilt0 - tilt) / span)
            next_decision += 1 / 12
        while pending and pending[0][0] <= t:
            target = pending.pop(0)[1]
        speed += (target - speed) * (1 - math.exp(-step / response))
        tilt += speed * step
        t += step
        history.append((t, tilt))
    moves = [value for value in commands if value != 50]
    reversals = sum(1 for a, b in zip(moves, moves[1:]) if (a - 50) * (b - 50) < 0)
    return heads, reversals


def test_a_still_subject_gets_one_correction_without_overshoot():
    # Head at 0.37 at arm: it went to -0.10 (cut) and hunted for 8 s.
    heads, reversals = _still_correction(.37)
    assert reversals == 0
    assert min(heads) >= .08
    assert abs(heads[-1] - .10) <= .025
    # And from above the frame, the same single move down to the line.
    heads, reversals = _still_correction(-.05)
    assert reversals == 0
    assert max(heads) <= .12
    assert abs(heads[-1] - .10) <= .025


def test_the_first_command_after_arming_eases_in():
    # The first update took the quarter second since arming as its
    # acceleration step: 0.45 frames/s at once.
    controller = SmoothPtzVelocityController()
    box = NormalizedRect(.44, .37, .12, .40)
    controller.update(
        actual=PtzMotorPose(43780, 33349, 3427), desired=PtzMotorPose(43780, 33349, 3427),
        config=PtzAutomationConfig(), now=10.0, live_bounds=box, responsive_tracking=True,
        observed_at=9.75, live_extent=box, live_torso=(.5, .5),
    )
    # One acceleration step (to the camera's integer speed), not 0.45.
    assert 0.0 < controller._aim_y <= .25


def _crossing(controller, speed, *, frames, zoom=2800, start=.5, t0=10.0):
    """A subject crossing a still camera's picture at `speed` frames/s."""

    command, config = None, PtzAutomationConfig()
    for k in range(frames):
        x = start + speed * k / 12
        box = NormalizedRect(x - .05, .10, .10, .75)
        command = controller.update(
            actual=PtzMotorPose(40500, 34300, zoom), desired=PtzMotorPose(40500, 34300, zoom),
            config=config, now=t0 + k / 12, live_bounds=box, responsive_tracking=True,
            observed_at=t0 + k / 12 - .25, live_extent=box, live_torso=(x, x),
        )
    return command


def test_a_sprint_widens_at_once_and_twice_as_far_as_an_edge_escape():
    controller = SmoothPtzVelocityController()
    command = _crossing(controller, -.8, frames=4)
    assert controller._escape_sprint_until > 10.0
    assert command.zoom <= 50 - vc._SPRINT_ZOOM_SPEED + 1
    assert controller._escape_floor == 2800 - vc._SPRINT_ZOOM_UNITS


def test_a_walk_is_not_a_sprint():
    controller = SmoothPtzVelocityController()
    _crossing(controller, -.15, frames=24)
    assert controller._escape_sprint_until < 0
    assert controller._coast_speed(12.0, 3000) is None


def test_a_sprinter_lost_at_the_edge_is_coasted_after_then_released():
    controller = SmoothPtzVelocityController()
    _crossing(controller, -.8, frames=6)          # x 0.50 -> 0.17, heading left
    lost = 10.0 + 6 / 12
    config = PtzAutomationConfig()
    pose = PtzMotorPose(40500, 34300, 2800)
    first = controller.coast(actual=pose, config=config, now=lost)
    assert first is not None and first.pan < 50   # aim left
    assert first.zoom < 50                         # and widen
    # Stopping the camera does not forget them.
    controller.halt()
    full = controller._coast_speed(lost + vc._COAST_FULL_SECONDS, 3000)
    fading = controller._coast_speed(lost + 1.0, 3000)
    assert full is not None and fading is not None and abs(fading) < abs(full)
    assert controller.coast(actual=pose, config=config, now=lost + vc._COAST_SECONDS + .1) is None


def test_a_finished_sprint_widening_stops_at_once():
    # A sprint's 2x widening eased out at the framing rate ran on for 4 s:
    # zoom 3600 to 1800. (An ordinary escape keeps its ease-out.)
    controller = SmoothPtzVelocityController()
    _crossing(controller, 0.0, frames=12)
    controller._zoom_delta = -40.0
    command = _crossing(controller, 0.0, frames=1, t0=11.0)
    assert command.zoom == 50


class _IdentityGeometry:
    def ptz_rect_to_reference(self, bounds, _pose):
        return bounds


def _lock_after_handover(other: NormalizedRect):
    """Lock a standing speaker, then the PTZ tracker misses them for one
    analysis and hands their ID 1 to `other`; they return as ID 2."""

    from production_hub.calibration.relocalization import RelocalizationSnapshot, RelocalizationState
    from production_hub.tracking.models import TrackedSubject, TrackingSnapshot, TrackingState
    from production_hub.tracking.target_lock import SubjectTargetLock
    from production_hub.video.models import VideoSourceKey

    lock = SubjectTargetLock(maximum_match_distance=0.30)
    lock.strict_identity = True
    relocalization = RelocalizationSnapshot(
        state=RelocalizationState.LOCKED, approval_status="approved",
        live_size=(1000, 1000), reference_size=(1000, 1000),
    )
    speaker = NormalizedRect(.45, .10, .10, .60)

    def update(now, *people):
        ptz = TrackingSnapshot(
            source=VideoSourceKey.PTZ, state=TrackingState.RUNNING, last_analysis_monotonic=now,
            subjects=tuple(TrackedSubject(track, box, .92, False, 8, now) for track, box in people),
        )
        audience = TrackingSnapshot(source=VideoSourceKey.AUDIENCE, state=TrackingState.RUNNING)
        return lock.update(ptz, audience, relocalization, _IdentityGeometry(), PtzMotorPose(43000, 34000, 2800),
                           minimum_age_frames=2, now=now)

    now = 10.0
    for _ in range(16):
        update(now, (1, speaker))
        now += 1 / 12
    # The speaker's own lock is the first; anyone else may join as a group.
    speakers_id = []
    update(now, (1, other))
    speakers_id.append(lock._locks[0].ptz_track_id)
    for _ in range(12):
        now += 1 / 12
        update(now, (1, other), (2, speaker))
        speakers_id.append(lock._locks[0].ptz_track_id)
    return speakers_id


def test_an_id_handed_to_a_seated_bystander_is_not_followed():
    # Whipping after the sprinter, the PTZ tracker gave his ID to a seated
    # woman a third his height, and the lock followed the ID onto her
    # (virtual 10-25 P, 142.7 s).
    speakers_id = _lock_after_handover(NormalizedRect(.25, .45, .10, .20))
    assert 1 not in speakers_id
    assert speakers_id[-1] == 2


def test_an_id_handed_to_a_neighbour_after_one_missed_analysis_is_not_followed():
    # The same height, 0.08 of the reference frame away in one analysis
    # (virtual 10-25 P, 119 s): the lock followed the ID for 42 s.
    speakers_id = _lock_after_handover(NormalizedRect(.33, .10, .10, .60))
    assert 1 not in speakers_id
    assert speakers_id[-1] == 2


def test_a_walker_keeps_her_id_when_her_box_lands_ahead():
    # The shawl walking out of the pulpit at 0.2/s: her widened box landed
    # 0.077 ahead of the prediction and she lost her own ID (virtual 10-25
    # R, seed 1, 220 s). The same jump sideways to a standing neighbour is
    # still someone else.
    from types import SimpleNamespace
    from production_hub.tracking.target_lock import _id_still_this_person

    def candidate(x):
        box = NormalizedRect(x - .02, .30, .04, .20)
        return SimpleNamespace(subject=SimpleNamespace(bounds=box), angular_height=1000.0, reference_bounds=box)

    predicted = NormalizedRect(.48, .30, .04, .20)
    walking = SimpleNamespace(ptz_height_samples=10, ptz_reference_height=1000.0,
                              ptz_seen_monotonic=10.0, velocity_x=.2)
    standing = SimpleNamespace(**{**vars(walking), "velocity_x": 0.0})
    assert _id_still_this_person(walking, candidate(.577), predicted, 10.083)
    assert not _id_still_this_person(walking, candidate(.423), predicted, 10.083)
    assert not _id_still_this_person(standing, candidate(.577), predicted, 10.083)


def test_frame_span_is_continuous_across_calibration_anchors():
    # One image width read as 371 pan units instead of ~4,000 mid-sprint:
    # the 32-unit derivative step changed calibration anchor.
    base = harness.build_geometry()
    anchors = []
    for anchor in base.anchors:
        if anchor.center_x > .5:
            row0, row1, row2 = anchor.ptz_to_audience
            anchor = replace(anchor, ptz_to_audience=(
                (row0[0], row0[1], row0[2] + .03 * harness.REFERENCE_SIZE[0]), row1, row2,
            ))
        anchors.append(anchor)
    geometry = PtzGeometryModel(Path("/approved/test.json"), "test", anchors)
    spans = [geometry.image_axis_motor_units(PtzMotorPose(41500 + d, 34600, 3000))[0] for d in range(-200, 201, 10)]
    assert max(spans) / min(spans) < 1.01


def test_the_same_lock_found_again_is_the_same_target():
    # From the wide camera's 'locked:1' back to the PTZ's 'ptz:1': a target
    # dwell there stopped the camera mid-sprint.
    assert _lock_numbers(('locked:1',)) == _lock_numbers(('ptz:1',))
    assert _lock_numbers(('ptz:1', 'locked:2')) == _lock_numbers(('ptz:2', 'ptz:1'))
    assert _lock_numbers(('ptz:1',)) != _lock_numbers(('ptz:2',))
