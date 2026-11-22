"""Dev in a crowd, at the lectern, and zooming in under a head.

The user's notes on 99b6cb4 (virtual stage, 2026-11-02): in the crowd
scenes "lost the correct subject", "wrong subject", "why is this too
zoomed out", "not following actual speaker"; on P "it is still really
zoomed out here", "moving back for no reason", "doesnt zoom into podium
mode"; on R "why did it stop zooming in just because it needed to pan up?".
"""
from __future__ import annotations

from production_hub.calibration.relocalization import RelocalizationSnapshot, RelocalizationState
from production_hub.core.config.models import PtzAutomationConfig
from production_hub.tracking.models import (
    BodyAnchors,
    NormalizedRect,
    TrackedSubject,
    TrackingSnapshot,
    TrackingState,
)
from production_hub.tracking.ptz_automation import _LegsVisibility
from production_hub.tracking.ptz_geometry import PtzMotorPose
from production_hub.tracking.target_lock import SubjectTargetLock
from production_hub.tracking.velocity_controller import SmoothPtzVelocityController
from production_hub.video.models import VideoSourceKey
from testing.tests.unit.test_dev_still_and_sprint import _IdentityGeometry


def _crowd_lock():
    lock = SubjectTargetLock(maximum_match_distance=0.30)
    lock.strict_identity = True
    relocalization = RelocalizationSnapshot(
        state=RelocalizationState.LOCKED, approval_status="approved",
        live_size=(1000, 1000), reference_size=(1000, 1000),
    )

    def update(now, *people):
        ptz = TrackingSnapshot(
            source=VideoSourceKey.PTZ, state=TrackingState.RUNNING, last_analysis_monotonic=now,
            subjects=tuple(TrackedSubject(track, box, .92, False, 20, now) for track, box in people),
        )
        audience = TrackingSnapshot(source=VideoSourceKey.AUDIENCE, state=TrackingState.RUNNING)
        return lock.update(ptz, audience, relocalization, _IdentityGeometry(), PtzMotorPose(43900, 33650, 3150),
                           minimum_age_frames=2, now=now)

    return lock, update


def test_arming_does_not_lock_the_front_row():
    # The duo standing on stage, a listener seated in the front row at the
    # foot of the shot: locked at arm, their lock later went to a crosser
    # and the shot followed them into the pews (virtual 11_crowd_duo).
    a, b = NormalizedRect(.44, .32, .12, .41), NormalizedRect(.67, .25, .12, .48)
    front_row = NormalizedRect(.85, .84, .10, .16)
    lock, update = _crowd_lock()
    update(10.0, (1, a), (2, b), (3, front_row))
    assert [item.ptz_track_id for item in lock._locks] == [1, 2]
    # Someone seated on the stage beside them, head at their chest, is in.
    seated = NormalizedRect(.20, .45, .14, .30)
    lock, update = _crowd_lock()
    update(10.0, (1, a), (2, b), (3, seated))
    assert sorted(item.ptz_track_id for item in lock._locks) == [1, 2, 3]


def test_a_neighbour_already_in_shot_is_not_the_speaker_renewed():
    # The speaker's box blinked for one analysis as he set off; the musician
    # standing 0.04 away under her own ID read as his ID renewed and took
    # the lock for 26 s (virtual 10_crowd_single, seed 2, 38.5 s).
    speaker, musician = NormalizedRect(.555, .02, .04, .17), NormalizedRect(.59, .03, .035, .15)
    lock, update = _crowd_lock()
    now = 10.0
    # Armed on the speaker; the musician came on after and stood beside him.
    for k in range(48):
        update(now, (1, speaker), *([(4, musician)] if k >= 24 else []))
        now += 1 / 12
    assert len(lock._locks) == 1
    update(now, (4, musician))
    assert lock._locks[0].ptz_track_id != 4
    for _ in range(3):
        now += 1 / 12
        update(now, (1, speaker), (4, musician))
    assert lock._locks[0].ptz_track_id == 1


def test_after_a_crossing_the_lock_keeps_the_taller_person_walking_away():
    # The speaker set off left past the musician standing behind him; while
    # they overlapped the detector swapped their IDs, and the lock stayed on
    # the spot with the shorter musician under the speaker's old ID
    # (virtual 10_crowd_single, 77 s, reference-frame boxes).
    def speaker_at(x):
        return NormalizedRect(x - .02, .027, .04, .17)

    musician = NormalizedRect(.5525, .03, .035, .137)
    lock, update = _crowd_lock()
    now, x = 10.0, .611
    # Armed on the speaker; the musician walked on later and stood behind.
    for k in range(48):
        update(now, (8, speaker_at(x)), *([(14, musician)] if k >= 24 else []))
        now += 1 / 12
    assert len(lock._locks) == 1
    swapped = False
    for _ in range(36):
        x -= .08 / 12
        if abs(x - musician.center[0]) < .012:
            update(now, (8, speaker_at(x)))  # one box: the speaker in front
            swapped = True
        elif swapped:
            update(now, (14, speaker_at(x)), (8, musician))
        else:
            update(now, (8, speaker_at(x)), (14, musician))
        now += 1 / 12
    assert swapped
    assert lock._locks[0].ptz_track_id == 14
    assert abs(lock._locks[0].reference_bounds.center[0] - x) < .03


def _lectern_subject(box_bottom: float) -> TrackedSubject:
    # Head top 0.06, hips 0.525 seen, no ankles: the feet those hips imply
    # are at 0.97, inside the frame (virtual 10-25 P at the lectern, 33 s).
    body = BodyAnchors(head_x=.5, head_y=.10, head_top=.06, shoulder_x=.5, shoulder_y=.16,
                       hip_x=.5, hip_y=.525)
    return TrackedSubject(
        1, NormalizedRect(.39, .06, .22, .91), .9, True, 20, 0.0, body=body,
        extent=NormalizedRect(.40, .10, .20, box_bottom - .10),
    )


def _legs_hidden(box_bottom: float, seconds: float = 3.0):
    legs = _LegsVisibility()
    hidden = None
    for k in range(round(seconds * 12)):
        snapshot = TrackingSnapshot(source=VideoSourceKey.PTZ, subjects=(_lectern_subject(box_bottom),))
        hidden = legs.update(snapshot, 10.0 + k / 12)
    return hidden


def test_a_box_ending_at_the_hips_means_the_legs_are_hidden():
    # The detector's box stopped at the lectern (0.53) while the hips put
    # the feet at 0.97: the legs are hidden, so the preacher view.
    assert _legs_hidden(.53) is True
    # Only once it has held: a long skirt ends the box at the hips too
    # (live 2026-11-22), so one second of it is not a lectern.
    assert _legs_hidden(.53, seconds=1.0) is False
    # The same person with the box reaching the feet shows their legs.
    assert _legs_hidden(.95) is False


def _zoom_in(controller, frames, *, head, start_zoom, desired_zoom, t0, rate=30, top=None, until=None,
             group=False):
    config = PtzAutomationConfig()
    commands, zoom = [], start_zoom
    for k in range(frames):
        cut = top is not None and top <= k and (until is None or k < until)
        box = NormalizedRect(.44, 0.0 if cut else head, .12, .30)
        actual = PtzMotorPose(43600, 33400, zoom)
        wanted = zoom - 100 if cut else desired_zoom
        command = controller.update(
            actual=actual, desired=PtzMotorPose(43600, 33400, wanted), config=config,
            now=t0 + k / 12, live_bounds=box, group_tracking=group, responsive_tracking=True,
            observed_at=t0 + k / 12 - .25, live_extent=box, live_torso=(.5, .5),
        )
        commands.append(command)
        zoom += rate
    return commands


def test_a_head_at_the_top_during_a_zoom_in_does_not_stop_it():
    # Tightening at speed, the head reached the top edge; the edge rule asked
    # for a wider shot, the tightest-request window held it, and the zoom-in
    # stopped for 5 s at 2225 of 3100 (virtual 11-01 R, 143-148 s).
    commands = _zoom_in(SmoothPtzVelocityController(), 66, head=.10, start_zoom=1700, desired_zoom=3400,
                        t0=10.0, top=24, until=30, rate=10)
    assert commands[23].zoom > 55
    assert all(command.zoom > 55 for command in commands[24:])


def test_a_pair_holds_while_a_head_is_at_the_top_and_then_tightens_on():
    # A pair's top edge is its tallest member: the zoom-in waits while a
    # head is at the top instead of widening, and does not wait out the
    # 2.5 s of remembered requests once it is back (virtual 11-01 R, 147 s).
    commands = _zoom_in(SmoothPtzVelocityController(), 66, head=.10, start_zoom=1700, desired_zoom=3400,
                        t0=10.0, top=24, until=30, rate=10, group=True)
    assert commands[23].zoom > 55
    assert all(command.zoom > 55 for command in commands[24:])


def test_tilt_moves_with_a_zoom_in_before_the_head_drifts_off_its_line():
    # A zoom-in about the frame centre lifts a head held at its line; the
    # tilt followed only once the drift showed, so the head sat at the top
    # edge (virtual 11-01 R). With the lens moving the tilt aims up at once.
    zooming = _zoom_in(SmoothPtzVelocityController(), 10, head=.10, start_zoom=1700,
                       desired_zoom=3100, t0=10.0)
    still = _zoom_in(SmoothPtzVelocityController(), 10, head=.10, start_zoom=1700,
                     desired_zoom=3100, t0=10.0, rate=0)
    # Panasonic tilt above 50 aims up; within the first half second.
    assert all(command.tilt > 55 for command in zooming[2:6])
    assert all(command.tilt == 50 for command in still)
