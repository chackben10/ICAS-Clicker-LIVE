"""Dev body framing: steady stature, legs-hidden preacher view, identity boxes.

Virtual stage 2026-10-25 P, reviewed by the user 2026-10-26: "zoomed out too
far and the subject doesn't stay properly centered". These pin the pieces
that fixed the framing half of that.
"""
from __future__ import annotations

from production_hub.core.config.models import PtzAutomationConfig
from production_hub.integrations.panasonic_awp import speed_model
from production_hub.tracking.framing import FramingEngine
from production_hub.tracking.models import (
    BodyAnchors,
    NormalizedRect,
    TrackedSubject,
    TrackingSnapshot,
)
from production_hub.tracking.ptz_automation import (
    _DEV_OFF_PODIUM_HEIGHT,
    _LEGS_SWITCH_SECONDS,
    _LegsVisibility,
    _StatureMemory,
    _cut_at_lectern,
    _dev_framing,
    _widened_to_extent,
    _with_body_boxes,
)
from production_hub.video.models import VideoSourceKey

STANDING = BodyAnchors(head_x=.50, head_y=.14, head_top=.10, shoulder_x=.50, shoulder_y=.20,
                       hip_x=.50, hip_y=.45)


def _subject(body, bounds=NormalizedRect(.42, .10, .16, .70), track_id=1):
    return TrackedSubject(track_id=track_id, bounds=bounds, confidence=.9, selected=True,
                          age_frames=10, last_seen_monotonic=0.0, body=body)


def _framed(subject, *, podium=False):
    """The Dev pipeline's boxes: narrow head-to-feet before the lock, full width after."""
    snapshot = TrackingSnapshot(VideoSourceKey.PTZ, subjects=(subject,))
    return _widened_to_extent(_with_body_boxes(snapshot, podium=podium, full_width=False))


def test_the_off_podium_shot_puts_the_feet_near_the_bottom():
    # 0.76 left the feet at ~0.81 of the frame: "way too much room under
    # the feet". The body box plus padding now fills ~0.86.
    dev = _dev_framing(PtzAutomationConfig())
    assert dev.off_podium_subject_frame_height == _DEV_OFF_PODIUM_HEIGHT
    padding = dev.subject_safety_padding_y
    feet = .10 + (_DEV_OFF_PODIUM_HEIGHT - padding)
    assert .88 <= feet <= .94


def test_stature_is_the_recent_median_not_the_last_reading():
    memory = _StatureMemory()
    zoom = 3000
    heights = [.70, .70, .86, .70, .58, .70, .70]   # the hip joint wandering
    for i, height in enumerate(heights):
        snapshot = _framed(_subject(STANDING))
        subject = snapshot.subjects[0]
        bounds = subject.bounds
        snapshot = TrackingSnapshot(VideoSourceKey.PTZ, subjects=(
            TrackedSubject(1, NormalizedRect(bounds.x, bounds.y, bounds.width, height), .9, True, 10, 0.0,
                           body=subject.body, extent=subject.extent),
        ))
        steadied = memory.steady(snapshot, zoom, 10 + i / 12, podium=False)
    assert abs(steadied.subjects[0].bounds.height - .70) < 1e-6


def test_stature_is_kept_through_a_moment_without_hips_and_measured_in_angle():
    memory = _StatureMemory()
    snapshot = _framed(_subject(STANDING))
    tall = snapshot.subjects[0].bounds.height
    for i in range(6):
        memory.steady(snapshot, 3000, 10 + i / 12, podium=False)
    # Walking past a music stand: no hips, box cut at the stand.
    hidden = BodyAnchors(head_x=.50, head_y=.14, head_top=.10, shoulder_x=.50, shoulder_y=.20)
    short = _framed(_subject(hidden, NormalizedRect(.42, .10, .16, .30)))
    kept = memory.steady(short, 3000, 10.6, podium=False)
    assert abs(kept.subjects[0].bounds.height - tall) < 1e-6
    # The same angle reads larger in the picture after the lens tightens.
    tighter = memory.steady(short, 3300, 10.7, podium=False)
    expected = tall * speed_model.frame_units("tilt", 3000) / speed_model.frame_units("tilt", 3300)
    assert abs(tighter.subjects[0].bounds.height - expected) < 1e-6


def test_stature_leaves_the_preacher_view_alone():
    memory = _StatureMemory()
    snapshot = _framed(_subject(STANDING))
    assert memory.steady(snapshot, 3000, 10.0, podium=True) is snapshot


def test_hidden_legs_switch_to_the_preacher_view_only_when_they_stay_hidden():
    legs = _LegsVisibility()
    seen = _framed(_subject(STANDING))
    # Hips the tracker estimated (a lectern hides them) are not hips seen.
    behind = BodyAnchors(head_x=.50, head_y=.14, head_top=.10, shoulder_x=.50, shoulder_y=.20,
                         hip_x=.50, hip_y=.45, estimated=frozenset({"hip_x", "hip_y"}))
    hidden = _framed(_subject(behind, NormalizedRect(.42, .10, .16, .30)))
    assert legs.update(seen, 10.0) is False
    # Walking past a stand: a moment hidden changes nothing.
    assert legs.update(hidden, 10.1) is False
    assert legs.update(seen, 10.3) is False
    # Standing at the lectern: hidden for the switch time.
    for step in range(12):
        state = legs.update(hidden, 11.0 + step / 12)
    assert step / 12 >= _LEGS_SWITCH_SECONDS and state is True
    # Hips below the frame (a tight shot) say nothing either way.
    low = BodyAnchors(head_x=.50, head_y=.30, head_top=.20, shoulder_x=.50, shoulder_y=.45,
                      hip_x=.50, hip_y=1.10, estimated=frozenset({"hip_x", "hip_y"}))
    for step in range(12):
        state = legs.update(_framed(_subject(low, NormalizedRect(.40, .20, .20, .80))), 13.0 + step / 12)
    assert state is True


def test_hidden_legs_get_the_preacher_view_beside_the_drawn_region():
    # The calibrated podium region said "not podium" for 8 s of a preacher
    # standing at it (virtual 10-25 P, 58-66 s). "If a stand is in the way,
    # be more zoomed in, a preacher view" -- and the region keeps the
    # podium framing as it was ("should look similar to what it looks like
    # now", music stand included).
    from testing.harness.ptz_tracking import person, run_scenario, scenario

    def podium_framing(subject, refined):
        recording = run_scenario(scenario(
            "legs", [[subject]] * 30,
            motion_easing_enabled=refined, tracking_refinements_enabled=refined,
        ))
        return recording.steps[-1].podium_framing

    in_region_legs_seen = person("speaker", x=.50)
    stand_hides_legs = person("speaker", pose="upper_body", x=.30)
    # Release: the drawn region only.
    assert podium_framing(in_region_legs_seen, False) is True
    assert podium_framing(stand_hides_legs, False) is False
    # Dev: the region, or legs a stand hides.
    assert podium_framing(in_region_legs_seen, True) is True
    assert podium_framing(stand_hides_legs, True) is True
    assert podium_framing(person("speaker", x=.30), True) is False


def test_identity_boxes_are_head_to_feet_at_the_lectern_and_off_it():
    # The lock learned a preacher's height from boxes cut at the lectern and
    # rejected them, twice as tall, back on the floor: 24 s holding still
    # with them in view (virtual 10-25 P, seed 0).
    behind = BodyAnchors(head_x=.50, head_y=.14, head_top=.10, shoulder_x=.50, shoulder_y=.20,
                         hip_x=.50, hip_y=.45, estimated=frozenset({"hip_x", "hip_y"}))
    at_lectern = _with_body_boxes(
        TrackingSnapshot(VideoSourceKey.PTZ, subjects=(_subject(behind, NormalizedRect(.42, .10, .16, .30)),)),
        podium=False, full_width=False,
    )
    on_floor = _with_body_boxes(
        TrackingSnapshot(VideoSourceKey.PTZ, subjects=(_subject(STANDING),)),
        podium=False, full_width=False,
    )
    assert abs(at_lectern.subjects[0].bounds.height - on_floor.subjects[0].bounds.height) < 1e-6
    # Only the framing stops at the lectern.
    cut = _cut_at_lectern(_widened_to_extent(at_lectern))
    assert abs(cut.subjects[0].bounds.y + cut.subjects[0].bounds.height - .40) < 1e-6
    assert cut.subjects[0].bounds.height < at_lectern.subjects[0].bounds.height / 1.5
