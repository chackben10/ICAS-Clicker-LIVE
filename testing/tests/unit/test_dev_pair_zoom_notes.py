"""Dev on the user's notes of 2026-11-07 (virtual stage, 70d6a41).

R: "one of the speakers is cut off too much, I want retain the zoom but make
sure during zoom, more accurate pan and tilt is used" (146 s); "you should
start zooming in here because they are close together" (189 s); "why does
it zoom out here" (303 s). The crowd duo: "don't like this zoom out" (12,
27, 40 s).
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
from production_hub.tracking.ptz_geometry import PtzMotorPose
from production_hub.tracking.target_lock import SubjectTargetLock
from production_hub.tracking.velocity_controller import SmoothPtzVelocityController
from production_hub.video.models import VideoSourceKey
from testing.tests.unit.test_dev_crowd_and_zoom_notes import _zoom_in
from testing.tests.unit.test_dev_still_and_sprint import _IdentityGeometry


def _shawl(now: float, height: float, hips_seen: bool) -> TrackedSubject:
    body = BodyAnchors(
        head_x=.50, head_y=.18, head_top=.15, shoulder_x=.50, shoulder_y=.20,
        hip_x=.50, hip_y=.15 + height / 1.95,
        estimated=frozenset() if hips_seen else frozenset({"hip_x", "hip_y"}),
    )
    return TrackedSubject(1, NormalizedRect(.48, .15, .05, height), .92, False, 20, now, body=body)


def test_a_height_from_guessed_hips_does_not_disown_the_person():
    # Behind a lectern her hidden hips were filled in from an offset learned
    # at another zoom: the body box read twice her height. When she stepped
    # out and the hips showed, the real box looked like someone half her
    # size under her own ID; the lock dropped her (virtual 11-01 R, 186 s).
    lock = SubjectTargetLock(maximum_match_distance=0.30)
    lock.strict_identity = True
    relocalization = RelocalizationSnapshot(
        state=RelocalizationState.LOCKED, approval_status="approved",
        live_size=(1000, 1000), reference_size=(1000, 1000),
    )

    def update(now, subject):
        ptz = TrackingSnapshot(source=VideoSourceKey.PTZ, state=TrackingState.RUNNING,
                               last_analysis_monotonic=now, subjects=(subject,))
        audience = TrackingSnapshot(source=VideoSourceKey.AUDIENCE, state=TrackingState.RUNNING)
        return lock.update(ptz, audience, relocalization, _IdentityGeometry(), PtzMotorPose(43900, 33650, 1365),
                           minimum_age_frames=2, now=now)

    now = 10.0
    for height, hips_seen in ((.19, True), (.40, False)):
        for _ in range(24):
            update(now, _shawl(now, height, hips_seen))
            now += 1 / 12
    observation = update(now, _shawl(now, .19, True))
    assert observation.ptz_matches == 1


def _still_pair(controller, frames, *, t0, torso_missing_at=None):
    config = PtzAutomationConfig()
    commands, now = [], t0
    for k in range(frames):
        # A gesturing arm puts the box edge 0.08 outside the torso edge.
        box = NormalizedRect(.055, .10, .79, .58)
        torso = None if k == torso_missing_at else (.19, .71)
        # The analysis without pose came a quarter second after the last.
        now += .25 if k == torso_missing_at else 1 / 12
        commands.append(controller.update(
            actual=PtzMotorPose(43600, 33400, 3429), desired=PtzMotorPose(43600, 33400, 3429), config=config,
            now=now, live_bounds=box, group_tracking=True, responsive_tracking=True,
            observed_at=now - .25, live_extent=box, live_torso=torso,
        ))
    return commands


def test_one_analysis_without_pose_does_not_widen_a_still_pair():
    # The escape rule watches torso edges; for one analysis there was no
    # pose, the edges switched to the box (arms included), and the jump read
    # as someone heading out (virtual 11-01 R, 303 s; 11_crowd_duo 12, 27,
    # 40 s).
    commands = _still_pair(SmoothPtzVelocityController(), 48, t0=10.0, torso_missing_at=36)
    assert all(command.zoom >= 50 for command in commands[30:])


def test_a_pair_tilts_with_the_whole_zoom_in():
    # The tallest head of a pair sat at the top edge through a zoom-in with
    # the tilt matching half the drift the zoom causes (virtual 11-01 R,
    # 144-148 s). A pair's tilt takes all of it; one person's stays at half.
    group = _zoom_in(SmoothPtzVelocityController(), 10, head=.10, start_zoom=1700,
                     desired_zoom=3100, t0=10.0, group=True)
    single = _zoom_in(SmoothPtzVelocityController(), 10, head=.10, start_zoom=1700,
                      desired_zoom=3100, t0=10.0)
    assert all(g.tilt > s.tilt for g, s in zip(group[3:7], single[3:7]))
