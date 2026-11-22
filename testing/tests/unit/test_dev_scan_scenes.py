"""Dev on the scanned virtual stage (the room measured by LiDAR, 2026-11-01).

The user's notes on fce652e: R "should be zoomed in by now" at 142, 155,
164 and 198 s, the shot holding a pair -- and a third, stale group member
-- wide.
"""
from __future__ import annotations

from production_hub.calibration.relocalization import RelocalizationSnapshot, RelocalizationState
from production_hub.tracking.models import NormalizedRect, TrackedSubject, TrackingSnapshot, TrackingState
from production_hub.tracking.ptz_geometry import PtzMotorPose
from production_hub.tracking.target_lock import SubjectTargetLock
from production_hub.video.models import VideoSourceKey
from testing.tests.unit.test_dev_still_and_sprint import _IdentityGeometry


def test_a_pair_member_stepping_out_keeps_their_own_box():
    # The gray jacket a fifth of a frame from the shawl, stepping out from
    # behind the front row at arm: his own box 1.65x taller under the same
    # head (virtual 11-01 R, seed 2, 4.6 s, reference-frame boxes).
    lock = SubjectTargetLock(maximum_match_distance=0.30)
    lock.strict_identity = True
    relocalization = RelocalizationSnapshot(
        state=RelocalizationState.LOCKED, approval_status="approved",
        live_size=(1000, 1000), reference_size=(1000, 1000),
    )
    gray, revealed = NormalizedRect(.476, .027, .039, .084), NormalizedRect(.475, .029, .033, .139)
    shawl = NormalizedRect(.535, .055, .037, .148)

    def update(now, *people):
        ptz = TrackingSnapshot(
            source=VideoSourceKey.PTZ, state=TrackingState.RUNNING, last_analysis_monotonic=now,
            subjects=tuple(TrackedSubject(track, box, .92, False, 20, now) for track, box in people),
        )
        audience = TrackingSnapshot(source=VideoSourceKey.AUDIENCE, state=TrackingState.RUNNING)
        lock.update(ptz, audience, relocalization, _IdentityGeometry(), PtzMotorPose(43600, 33350, 3360),
                    minimum_age_frames=2, now=now)

    now = 10.0
    for _ in range(16):
        update(now, (1, gray), (2, shawl))
        now += 1 / 12
    for _ in range(2):
        update(now, (1, revealed), (2, shawl))
        now += 1 / 12
    # The shawl's detection blinks: her lock took his box, and her own
    # became a third lock that held the pair's shot wide.
    update(now, (1, revealed))
    for _ in range(6):
        now += 1 / 12
        update(now, (1, revealed), (2, shawl))
    assert [(item.lock_id, item.ptz_track_id) for item in lock._locks] == [(1, 1), (2, 2)]


def test_a_blinking_pair_member_does_not_restart_the_group_zoom_wait():
    from pathlib import Path

    from production_hub.core.config.models import CameraTrackingConfig
    from production_hub.tracking.ptz_automation import PtzAutomationService
    from testing.tests.unit.test_ptz_automation_phase45 import _Panasonic, _snapshot, _Video

    service = PtzAutomationService(
        _Video(_snapshot(VideoSourceKey.AUDIENCE), _snapshot(VideoSourceKey.PTZ)),
        _Panasonic(), CameraTrackingConfig(), Path("/tmp"),
    )
    actual, tight = PtzMotorPose(43400, 34400, 1400), PtzMotorPose(43400, 34400, 3000)
    now = 10.0
    while now < 12.5:
        # Every 1.5 s one member's box drops for an analysis: a hold.
        blink = round((now - 10.0) * 12) % 18 == 17
        zoom = service._guard_group_zoom_in(actual, actual if blink else tight, now).zoom
        now += 1 / 12
    assert zoom == 3000
    # A request to widen still restarts it.
    service._guard_group_zoom_in(actual, PtzMotorPose(43400, 34400, 1200), now)
    assert service._guard_group_zoom_in(actual, tight, now + 1 / 12).zoom == 1400

