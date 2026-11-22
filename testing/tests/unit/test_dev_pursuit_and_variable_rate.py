"""Dev PTZ pursuit fixes from the 2026-10-11 diagnostic recordings.

Each test names the live failure it guards. See PTZ_TRACKING_HANDOFF.md.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from production_hub.core.config.models import CameraTrackingConfig, PtzAutomationConfig
from production_hub.tracking.models import NormalizedRect, TrackedSubject, TrackingSnapshot, TrackingState
from production_hub.tracking.ptz_automation import PtzAutomationService, _centred_motor_pose
from production_hub.tracking.ptz_geometry import PtzMotorPose
from production_hub.tracking.velocity_controller import SmoothPtzVelocityController
from production_hub.video.models import VideoSourceKey
from testing.harness.ptz_tracking import (
    SimulatedPanasonic, SimulatedVideo, build_geometry, person, pose_framing, run_scenario, scenario,
)


def _service(geometry=None):
    geometry = geometry or build_geometry()
    service = PtzAutomationService(
        SimulatedVideo(), SimulatedPanasonic(PtzMotorPose(42400, 34964, 3450)),
        CameraTrackingConfig(enabled=True), Path("/tmp/production-hub-harness"),
        geometry_loader=lambda _root: geometry,
    )
    service.tracking_refinements_enabled = True
    return service


def _snapshot(bounds: NormalizedRect) -> TrackingSnapshot:
    return TrackingSnapshot(
        source=VideoSourceKey.PTZ, state=TrackingState.RUNNING,
        subjects=(TrackedSubject(track_id=1, bounds=bounds, confidence=.9, selected=False, age_frames=5, last_seen_monotonic=0.0),),
    )


def test_one_person_walking_off_never_whips_toward_the_one_who_stayed():
    # Live run E (21:10:57): with one of a pair out of shot, Dev steered on
    # whoever was visible and swung 3,000 units against its own target.
    dt = 1 / 12
    a, b = person('a', x=.38), person('b', x=.44)
    frames = [[a, b]] * 30 + [[a, b.moved(x=.44 + .005 * j)] for j in range(60)]
    frames += [frames[-1]] * 72
    recording = run_scenario(
        scenario('walk-off', frames, initial_pose=pose_framing(frames[0], occupancy=.78),
                 motion_easing_enabled=True, tracking_refinements_enabled=True),
        decision_interval=dt,
        camera_factory=lambda pose: SimulatedPanasonic(pose, measured_rates=True),
    )
    speeds = [step.pan_speed for step in recording.steps]
    # The walker heads right; the camera may follow or hold, never swing left.
    assert all(speed >= 49 for speed in speeds)
    assert speeds[-1] == 50


def test_handoff_anchor_is_the_pose_that_centres_the_subject():
    # Live run D (21:05:48): the anchor was the raw pose with the speaker at
    # the frame edge, so recovery stopped half a frame short.
    geometry = build_geometry()
    actual = PtzMotorPose(42400, 34964, 3450)
    pan_span, tilt_span = geometry.image_axis_motor_units(actual)
    centred = _centred_motor_pose(actual, _snapshot(NormalizedRect(.00, .10, .10, .76)), geometry)
    # Subject at x=0.05: aiming left raises pan by ~0.45 of a frame.
    assert centred.pan == pytest.approx(actual.pan + .45 * pan_span, abs=2)
    assert centred.tilt == pytest.approx(actual.tilt + (.48 - .48) * tilt_span, abs=2)
    assert _centred_motor_pose(actual, TrackingSnapshot(source=VideoSourceKey.PTZ), geometry) == actual


def test_fresh_audience_match_follows_a_reversal_but_a_stale_one_does_not():
    # Live run D: the speaker walked off one way and came back; the guard
    # rejected every Audience reversal and searched the wrong way.
    service = _service()
    actual = PtzMotorPose(42400, 34964, 3450)
    service._prepare_handoff_guard(actual)
    service._handoff_pan_direction = 1  # last verified motion: pan rising
    reversed_target = PtzMotorPose(41600, 34964, 3450)
    stale, _reason = service._guard_audience_handoff(reversed_target, actual=actual, now=10.0)
    assert stale is None or stale.pan >= actual.pan
    fresh, reason = service._guard_audience_handoff(
        reversed_target, actual=actual, now=10.1, audience_fresh=True,
    )
    assert fresh is not None and fresh.pan == reversed_target.pan and reason == ""
    # A fresh match also restarts the safety clock.
    later, _ = service._guard_audience_handoff(
        reversed_target, actual=actual, now=10.1 + 30, audience_fresh=True,
    )
    assert later is not None


def test_detection_jump_is_treated_as_redetection_not_speed():
    # Boxes that teleport (identity glitches) must not fling the camera.
    controller = SmoothPtzVelocityController()
    config = PtzAutomationConfig()
    command = None
    for i, x in enumerate([.5] * 6 + [.9]):
        command = controller.update(
            actual=PtzMotorPose(43000, 34000, 3450), desired=PtzMotorPose(43000, 34000, 3450),
            config=config, now=i / 12, live_bounds=NormalizedRect(x - .06, .1, .12, .7),
            responsive_tracking=True, observed_at=i / 12,
        )
    assert abs(controller._world_vx) < .05
    assert command.pan > 50  # still centres the subject, by position only


def test_rising_head_gets_headroom_even_inside_the_centring_band():
    # Stage duck/rise: the head ended at the top edge while the box centre
    # sat inside the tilt hold band.
    controller = SmoothPtzVelocityController()
    command = None
    for i in range(6):
        command = controller.update(
            actual=PtzMotorPose(43000, 34000, 3450), desired=PtzMotorPose(43000, 34000, 3450),
            config=PtzAutomationConfig(), now=i / 12,
            live_bounds=NormalizedRect(.44, .01, .12, .90), responsive_tracking=True,
            observed_at=i / 12,
        )
    assert command.tilt > 50  # Panasonic tilt above 50 aims up


def test_tracking_service_rate_override_and_recent_rate_readout():
    from production_hub.tracking.service import PersonTrackingService
    from collections import deque

    service = PersonTrackingService.__new__(PersonTrackingService)
    service.config = CameraTrackingConfig(enabled=True)
    service._rate_overrides = {VideoSourceKey.PTZ: None, VideoSourceKey.AUDIENCE: None}
    assert service.analysis_rate(VideoSourceKey.PTZ) == service.config.analysis_fps
    service.set_analysis_rate(VideoSourceKey.PTZ, 30)
    assert service.analysis_rate(VideoSourceKey.PTZ) == 12.0
    service.set_analysis_rate(VideoSourceKey.PTZ, None)
    assert service.analysis_rate(VideoSourceKey.PTZ) == service.config.analysis_fps
    # Old throttled entries no longer drag the readout down after arming.
    times = deque([0.0, 1.0] + [10 + i / 12 for i in range(36)], maxlen=60)
    assert PersonTrackingService._calculate_rate(times) == pytest.approx(12, rel=.02)


def test_variable_rate_is_fast_while_moving_and_returns_to_config_when_calm():
    service = _service()
    requested = []
    service.video.tracking.set_analysis_rate = lambda source, fps: requested.append((source, fps))
    service._armed = True
    service._update_analysis_rate(100.0, True)
    assert requested[-1] == (VideoSourceKey.PTZ, 12.0)
    service._update_analysis_rate(101.0, False)
    assert requested[-1] == (VideoSourceKey.PTZ, 12.0)  # held through brief calm
    service._update_analysis_rate(102.0, False)
    assert requested[-1] == (VideoSourceKey.PTZ, service.config.analysis_fps)
    service.disarm("test")
    assert requested[-1] == (VideoSourceKey.PTZ, None)


def test_a_loss_holds_the_fast_rate_on_the_cycles_clock():
    # Stamped with the wall clock, a simulated cycle (its clock far ahead)
    # lost the hold at once: virtual runs depended on machine load.
    service = _service()
    requested = []
    service.video.tracking.set_analysis_rate = lambda source, fps: requested.append(fps)
    service._armed = True
    service._last_target_seen = 1e12
    service._handle_target_loss(1e12 + 0.5, "test")
    service._update_analysis_rate(1e12 + 1.0, False)
    assert requested[-1] == 12.0


def test_release_path_never_requests_a_rate_change():
    service = _service()
    service.tracking_refinements_enabled = False
    requested = []
    service.video.tracking.set_analysis_rate = lambda source, fps: requested.append(fps)
    service._armed = True
    service._update_analysis_rate(100.0, True)
    assert requested == []


def _identity_run(frames):
    return run_scenario(scenario(
        'identity', frames, initial_pose=pose_framing(frames[0], occupancy=.78),
        motion_easing_enabled=True, tracking_refinements_enabled=True,
    ))


def test_hidden_speaker_is_not_replaced_by_a_child_running_through():
    # Live 2026-10-18 21:38:16: the speaker stepped behind the podium, a girl
    # ran through her spot, and the lock (PTZ gate and an Audience
    # replacement) adopted the girl. Dev must hold, then take the speaker back.
    speaker = person('speaker', x=.50)
    child = person('child', pose='crouching', x=.62)
    hidden = speaker.moved(seen_by_ptz=False, seen_by_audience=False)
    frames = [[speaker]] * 12
    frames += [[hidden, child.moved(x=.62 - .03 * j)] for j in range(8)]
    frames += [[hidden, child.moved(x=.38 - .03 * j)] for j in range(8)]
    frames += [[speaker, child.moved(x=.14)]] * 12
    recording = _identity_run(frames)
    pans = [step.pan for step in recording.steps]
    assert max(pans) - min(pans) <= 20
    assert recording.final.tracking_source == 'ptz'
    assert recording.final.target_ids == ('ptz:1',)


def test_passer_by_crossing_in_front_does_not_take_the_lock():
    # Live 21:41:37: a woman walked in front of the speaker, Vision handed
    # her the speaker's ID, and the camera followed her to the pews.
    speaker = person('speaker', x=.50)
    walker = person('walker', x=.62)
    frames = [[speaker]] * 12
    frames += [[speaker, walker.moved(x=.62 - .02 * j)] for j in range(20)]
    frames += [[speaker]] * 12
    recording = _identity_run(frames)
    pans = [step.pan for step in recording.steps]
    assert max(pans) - min(pans) <= 20
    assert recording.final.target_ids == ('ptz:1',)


def test_fast_analysis_also_raises_the_ptz_frame_pass_through():
    # Live 2026-10-18: the PTZ source gated frames to preview_fps 12; with a
    # 30 fps camera that passes every third frame (10/s) and the 12/s
    # analysis ran at ~8/s. Fast analysis must raise the pass-through.
    from types import SimpleNamespace
    from production_hub.core.config.models import VideoConfig
    from production_hub.video.service import VideoService

    video = VideoService.__new__(VideoService)
    video.config = VideoConfig()
    camera = SimpleNamespace(publish_fps=video.config.preview_fps)
    video._sources = {VideoSourceKey.PTZ: camera}
    video.set_publish_rate(VideoSourceKey.PTZ, 20.0)
    assert camera.publish_fps == 20.0
    video.set_publish_rate(VideoSourceKey.PTZ, None)
    assert camera.publish_fps == video.config.preview_fps

    service = _service()
    calls = []
    service.video.tracking.set_analysis_rate = lambda source, fps: None
    service.video.set_publish_rate = lambda source, fps: calls.append(fps)
    service._armed = True
    service._update_analysis_rate(100.0, True)
    assert calls[-1] == 20.0
    service._update_analysis_rate(102.0, False)
    assert calls[-1] is None


def test_dev_single_subject_framing_leaves_room_and_release_is_unchanged():
    # Live 2026-10-18: 84% podium occupancy pinned the zoom at telephoto,
    # cut heads at the top edge and lost the speaker on any sidestep.
    from production_hub.tracking.ptz_automation import _dev_framing

    release = PtzAutomationConfig()
    dev = _dev_framing(release)
    assert dev.podium_subject_frame_height <= .70 < release.podium_subject_frame_height
    assert dev.subject_maximum_occupancy <= .74 < release.subject_maximum_occupancy
    assert dev.group_frame_height == release.group_frame_height  # groups untouched

    speaker = [person('speaker', x=.50)]
    heights = {}
    for refined in (False, True):
        recording = run_scenario(scenario(
            'still', [speaker] * 60, initial_pose=pose_framing(speaker, occupancy=.83),
            motion_easing_enabled=refined, tracking_refinements_enabled=refined,
        ))
        heights[refined] = recording.final.ptz_detections[0][3]
    # Off the podium Dev frames head to feet with the feet near the bottom
    # (user, 2026-10-26: "way too much room under the feet"), so it is no
    # longer looser than the release there -- but never tighter.
    assert heights[True] <= heights[False]
    assert heights[True] <= .86


def _noisy_still_run(count, seed):
    """Still people with live-like Vision box jitter, on a camera that moves
    1.5x (pan) and 2.5x (tilt) faster than the speed model says -- the
    conditions that made the 2026-10-18 test painful to watch."""
    import random
    from dataclasses import replace as _replace

    rng = random.Random(seed)
    people = [person(str(i), x=.46 + i * .06) for i in range(count)]
    frames = [people] * 140

    def jitter(video, now, index):
        snapshot = video.tracking.values[VideoSourceKey.PTZ]
        clone = snapshot.copy()
        clone.subjects = tuple(
            _replace(s, bounds=NormalizedRect(
                s.bounds.x + rng.gauss(0, .012), s.bounds.y + rng.gauss(0, .02),
                s.bounds.width * (1 + rng.gauss(0, .05)), s.bounds.height * (1 + rng.gauss(0, .06)),
            ))
            for s in snapshot.subjects
        )
        video.tracking.values[VideoSourceKey.PTZ] = clone

    def camera(pose):
        simulated = SimulatedPanasonic(pose, measured_rates=True)
        simulated.rate_error = (1.5, 2.5)
        return simulated

    return run_scenario(
        scenario('noisy-still', frames, initial_pose=pose_framing(people, occupancy=.75),
                 motion_easing_enabled=True, tracking_refinements_enabled=True),
        decision_interval=1 / 12, camera_factory=camera, observation_transform=jitter,
    )


def _reversals(values):
    moves = [b - a for a, b in zip(values, values[1:]) if b != a]
    return sum(1 for a, b in zip(moves, moves[1:]) if (a > 0) != (b > 0))


@pytest.mark.parametrize('seed', [1, 2, 3])
def test_still_speaker_with_jittery_boxes_does_not_dither(seed):
    # Live 2026-10-18 (second run): ~12 pan and ~29 tilt reversals a minute
    # and the lens moving 64% of the time around a mostly standing speaker.
    recording = _noisy_still_run(1, seed)
    settled = recording.steps[36:]  # after the initial framing
    assert _reversals([s.pan for s in settled]) <= 1
    assert _reversals([s.tilt for s in settled]) <= 1
    assert len({s.zoom for s in settled}) <= 3


@pytest.mark.parametrize('seed', [1, 2])
def test_still_pair_with_jittery_boxes_does_not_pump_the_zoom(seed):
    # Group framing filled 92% of the width, right on the escape trigger:
    # box jitter fired escapes and the zoom pumped every ~6 s.
    recording = _noisy_still_run(2, seed)
    settled = recording.steps[48:]
    zooms = [s.zoom for s in settled]
    assert _reversals(zooms) <= 1
    assert sum(1 for a, b in zip(zooms, zooms[1:]) if a != b) <= len(zooms) * .15


def _tilt_loop(true_rate_ratio, seconds=4.0):
    """A subject sinking in the frame at whatever speed the camera tilts, so
    the controller keeps commanding a steady tilt; the camera really tilts
    ``true_rate_ratio`` times faster than the speed model says."""
    from production_hub.integrations.panasonic_awp import speed_model
    import production_hub.tracking.velocity_controller as velocity

    controller = SmoothPtzVelocityController()
    config = PtzAutomationConfig()
    pose = PtzMotorPose(42400, 34964, 3450)
    dt = 1 / 12
    offsets = []
    for step in range(round(seconds / dt)):
        now = 10 + step * dt
        command = controller.update(
            actual=pose, desired=pose, config=config, now=now,
            live_bounds=NormalizedRect(.35, .55, .3, .3), ease_motion=True,
            responsive_tracking=True, observed_at=now - .25,
        )
        offset = command.tilt - 50
        offsets.append(offset)
        # AW tilt above 50 lowers the tilt coordinate (see SimulatedPanasonic).
        units = speed_model.rate("tilt", abs(offset), pose.zoom) * true_rate_ratio * dt
        pose = PtzMotorPose(pose.pan, round(pose.tilt - (units if offset > 0 else -units)), pose.zoom)
    return controller._rate_gain[1], offsets, velocity


def test_tilt_learns_a_camera_faster_than_its_speed_model():
    # Live 2026-10-18: at zoom 2600-3000 the tilt ran about twice what the
    # model promised, so every correction overshot 0.3-0.7 of the frame and
    # the head bounced between the top edge and the lower third every 2-3 s.
    gain, offsets, _ = _tilt_loop(2.5)
    assert 1.8 <= gain <= 2.6
    # The same request now goes out as a gentler command.
    assert abs(offsets[-1]) < abs(offsets[10])


def test_rate_learning_never_assumes_a_slower_camera():
    # Believing the camera slower would strengthen every command: the very
    # overshoot the learning exists to stop.
    gain, _, velocity = _tilt_loop(0.5)
    assert gain == velocity._RATE_MINIMUM == 1.0


def test_tilt_correction_counts_camera_motion_since_the_frame(monkeypatch):
    # Live 10-18: a ~0.3 s old frame kept the tilt running after the camera
    # had already reached the head; the overshoot then tripped the next
    # correction the other way.
    from production_hub.integrations.panasonic_awp import speed_model
    import production_hub.tracking.velocity_controller as velocity

    def tilt_command(compensate):
        monkeypatch.setattr(velocity, "_COMPENSATE_FRAME_AGE", compensate)
        controller = SmoothPtzVelocityController()
        config = PtzAutomationConfig()
        start = PtzMotorPose(42400, 34964, 3450)
        span = speed_model.frame_units("tilt", start.zoom)
        # The frame from 10.0 s shows the head 0.3 of a frame low ...
        controller.update(actual=start, desired=start, config=config, now=10.0,
                          live_bounds=NormalizedRect(.35, .63, .3, .3), ease_motion=True,
                          responsive_tracking=True, observed_at=10.0)
        # ... and by 10.3 s the camera has tilted down that far already.
        moved = PtzMotorPose(start.pan, round(start.tilt + .3 * span), start.zoom)
        return controller.update(actual=moved, desired=moved, config=config, now=10.3,
                                 live_bounds=NormalizedRect(.35, .63, .3, .3), ease_motion=True,
                                 responsive_tracking=True, observed_at=10.0).tilt

    assert abs(tilt_command(True) - 50) <= 2
    assert abs(tilt_command(False) - 50) > 2


def test_speaker_filling_the_frame_widens_at_once_but_a_normal_shot_stays_calm():
    # Sunday 10-18 run N (closed-loop replay): the calm zoom sat at full
    # telephoto for 12 s on someone taller than the frame.
    config = PtzAutomationConfig()
    pose = PtzMotorPose(42400, 34964, 3450)
    wider = PtzMotorPose(42400, 34964, 3300)

    def zoom_commands(bounds):
        controller = SmoothPtzVelocityController()
        return [
            controller.update(actual=pose, desired=wider, config=config, now=10 + i / 12,
                              live_bounds=bounds, ease_motion=True, responsive_tracking=True).zoom
            for i in range(6)
        ]

    assert min(zoom_commands(NormalizedRect(.35, 0.0, .3, 1.0))) < 50
    assert zoom_commands(NormalizedRect(.35, .15, .3, .7)) == [50] * 6


def _zoom_run(steps, *, start=3000, group=False):
    """Feed (bounds, desired_zoom) pairs at 12/s to a controller whose camera
    obeys the zoom speed it is given; returns (zoom commands, zooms)."""
    controller = SmoothPtzVelocityController()
    config = PtzAutomationConfig()
    zoom = start
    commands, zooms = [], []
    for i, (bounds, wanted) in enumerate(steps):
        pose = PtzMotorPose(42400, 34964, zoom)
        command = controller.update(
            actual=pose, desired=PtzMotorPose(42400, 34964, wanted), config=config,
            now=10 + i / 12, live_bounds=bounds, group_tracking=group,
            ease_motion=True, responsive_tracking=True,
        )
        commands.append(command.zoom)
        zoom = max(1365, min(3664, zoom + round((command.zoom - 50) * 1.5)))
        zooms.append(zoom)
    return commands, zooms


def test_zoom_waits_for_a_walker_to_settle_and_then_tightens_slowly():
    # Live 2026-10-25: a pacing preacher pumped the lens 2700 <-> 3300 every
    # ~5 s; the zoom snapped back in at up to speed 14 between escapes.
    walk = [(NormalizedRect(.30 + .02 * i, .25, .12, .40), 3400) for i in range(18)]
    still = [(NormalizedRect(.66, .25, .12, .40), 3400)] * 84
    commands, _ = _zoom_run(walk + still)
    assert all(zoom <= 50 for zoom in commands[:len(walk) + 24])  # walking, then 2 s still
    assert any(zoom > 50 for zoom in commands)                    # it does tighten in the end
    assert max(commands) - 50 <= PtzAutomationConfig().continuous_zoom_max_speed


def test_a_long_zoom_in_closes_fast_and_creeps_only_at_the_end():
    # Virtual 10-25 P: at the creep the preacher shot took ~15 s to arrive
    # after he reached the lectern.
    still = [(NormalizedRect(.44, .25, .12, .40), 3664)] * 120
    commands, zooms = _zoom_run(still, start=2900)
    assert max(commands) > 55
    near = [command for command, zoom in zip(commands, zooms) if zoom >= 3664 - 60 - 250]
    assert near and max(near) <= 55


def test_a_pair_tightens_the_way_it_widens():
    # The user, 2026-11-01: "similar logic for the zoom out and zoom in". At
    # the creep a regathered pair took 25 s to reach a two-shot (virtual
    # 11-01 R, 141-166 s).
    still = [(NormalizedRect(.44, .25, .12, .40), 3664)] * 120
    pair, pair_zooms = _zoom_run(still, start=2900, group=True)
    single, single_zooms = _zoom_run(still, start=2900)
    widen_top = PtzAutomationConfig().group_zoom_out_max_speed
    assert max(pair) - 50 >= widen_top - 2
    # Easing to the slowest speed at the end, it stops where one person's does.
    near = [command for command, zoom in zip(pair, pair_zooms) if zoom >= 3664 - 60 - 60]
    assert near and max(near) - 50 <= widen_top / 3
    assert abs(pair_zooms[-1] - single_zooms[-1]) <= 10
    arrived = lambda zooms: next(i for i, zoom in enumerate(zooms) if zoom >= 3664 - 120)
    assert arrived(pair_zooms) * 2 <= arrived(single_zooms)


def test_a_pair_waits_longer_than_one_person_before_tightening():
    walk = [(NormalizedRect(.30 + .02 * i, .25, .12, .40), 3400) for i in range(18)]
    still = [(NormalizedRect(.66, .25, .12, .40), 3400)] * 84
    single, _ = _zoom_run(walk + still)
    pair, _ = _zoom_run(walk + still, group=True)
    first = lambda commands: next(i for i, zoom in enumerate(commands) if zoom > 50)
    assert first(pair) - first(single) >= 10   # about a second later


def test_hold_requests_do_not_hold_back_a_zoom_in():
    # A request equal to the current zoom is a hold (a guard waiting), not a
    # box size; counting it as the "tallest recent box" kept a podium shot
    # from tightening (virtual 10-25 P, 59-62 s).
    controller = SmoothPtzVelocityController()
    config = PtzAutomationConfig()
    zoom, commands = 3000, []
    box = NormalizedRect(.44, .25, .12, .40)
    for i in range(60):
        wanted = zoom + 1 if i % 6 == 5 else 3400
        command = controller.update(
            actual=PtzMotorPose(42400, 34964, zoom), desired=PtzMotorPose(42400, 34964, wanted),
            config=config, now=10 + i / 12, live_bounds=box, ease_motion=True, responsive_tracking=True,
        )
        commands.append(command.zoom)
        zoom += round((command.zoom - 50) * 1.5)
    assert any(command > 50 for command in commands)


def test_a_new_kind_of_shot_does_not_wait_out_the_old_requests():
    config = PtzAutomationConfig()
    box = NormalizedRect(.44, .25, .12, .40)

    def run(restart):
        controller = SmoothPtzVelocityController()
        zoom, commands = 3000, []
        for i in range(36):
            wanted = 2990 if i < 12 else 3600   # full body, then the preacher view
            if restart and i == 12:
                controller.restart_zoom_window()
            command = controller.update(
                actual=PtzMotorPose(42400, 34964, zoom), desired=PtzMotorPose(42400, 34964, wanted),
                config=config, now=10 + i / 12, live_bounds=box, ease_motion=True, responsive_tracking=True,
            )
            commands.append(command.zoom)
            zoom += round((command.zoom - 50) * 1.5)
        return commands[12:]

    assert any(command > 50 for command in run(True))
    assert all(command <= 50 for command in run(False))


def _walk_follow(seed, speed=.2, latency=.25):
    """A speaker standing 2 s, then walking right at ``speed`` frame widths
    a second, seen ``latency`` late with live-like torso jitter, on a camera
    that pans as the speed model says. Returns (median distance from centre
    over the last 5 s of the walk, decisions with the pan stopped)."""
    import random
    import statistics
    from production_hub.integrations.panasonic_awp import speed_model

    rng = random.Random(seed)
    controller = SmoothPtzVelocityController()
    config = PtzAutomationConfig()
    zoom = 3000
    span = speed_model.frame_units("pan", zoom)
    pan, dt, world = 42400.0, 1 / 12, .5
    history, errors, stops = [], [], 0
    for step in range(round(10 / dt)):
        now = 10 + step * dt
        if now >= 12:
            world += speed * dt
        aim = -(pan - 42400.0) / span        # AW pan above 50 lowers the pan coordinate
        history.append((now, world - aim))
        seen = min(history, key=lambda item: abs(item[0] - (now - latency)))[1] + rng.gauss(0, .006)
        pose = PtzMotorPose(round(pan), 34964, zoom)
        command = controller.update(
            actual=pose, desired=pose, config=config, now=now,
            live_bounds=NormalizedRect(seen - .08, .10, .16, .70), ease_motion=True,
            responsive_tracking=True, observed_at=now - latency, live_torso=(seen, seen),
        )
        pan -= speed_model.picture_speed("pan", command.pan - 50, zoom) * span * dt
        if now >= 15:
            errors.append(abs(world + (pan - 42400.0) / span - .5))
            stops += command.pan == 50
    return statistics.median(errors), stops


@pytest.mark.parametrize("seed", range(3))
def test_a_slow_walker_is_followed_without_stopping(seed):
    # Virtual 10-25 P: at 12 analyses a second a torso's jitter swamped a
    # walk's per-step speed; the camera stopped mid-walk and trailed the
    # preacher by 0.12-0.15 of the frame (before: median 0.04, pan stopping).
    error, stops = _walk_follow(seed)
    assert error < .025
    assert stops == 0


def test_zoom_tightens_only_as_far_as_the_tallest_recent_box_allows():
    # Vision's box for one standing person flips between ~0.35 and ~0.7 of
    # the frame; the short readings asked for a much tighter shot.
    box = NormalizedRect(.44, .25, .12, .40)
    steps = [(box, 3600 if i % 2 else 3310) for i in range(80)]
    commands, _ = _zoom_run(steps, start=3300)
    assert all(zoom <= 50 for zoom in commands)


def test_lost_person_widens_at_once_but_only_so_far():
    # Sunday replay P: a lock declining a crossing every other decision ran
    # the lens from 3014 out to the widest setting.
    seen = (NormalizedRect(.44, .25, .12, .40), 3000)
    steps = [seen] * 6 + [(None, 1365), (None, 1365), seen] * 60
    commands, zooms = _zoom_run(steps, start=3000)
    assert any(zoom < 50 for zoom in commands[6:12])   # widens at once
    assert min(zooms) >= 3000 - 900 - 60              # but stops about 900 units out (+2 steps)


def test_pair_is_placed_by_its_heads_not_centred():
    # Live 2026-10-25, duo mode: zoomed out, the centred pair left a band of
    # empty stage above their heads. A single person is unchanged.
    config = PtzAutomationConfig()
    pose = PtzMotorPose(42400, 34964, 2600)
    pair_box = NormalizedRect(.35, .33, .30, .30)

    def tilt(group):
        controller = SmoothPtzVelocityController()
        return [controller.update(actual=pose, desired=pose, config=config, now=10 + i / 12,
                                  live_bounds=pair_box, group_tracking=group, ease_motion=True,
                                  responsive_tracking=True).tilt for i in range(24)]

    # Aim down (tilt below 50) so the heads rise toward 12% headroom.
    assert min(tilt(True)) < 50
    assert all(value == 50 for value in tilt(False))


def test_step_down_rule_acts_on_where_the_head_is_now():
    # Virtual stage, 2026-10-25 run Q: armed with the head low and the body
    # cut by the bottom edge, the urgent step-down rule took the stale frame
    # (and skipped the frame-age correction), so the tilt ran past the
    # headroom line and lost the man. A stale frame plus the camera's known
    # movement must command what a fresh frame of the same moment would.
    from production_hub.integrations.panasonic_awp import speed_model

    config = PtzAutomationConfig()
    start = PtzMotorPose(42400, 34964, 3000)
    span = speed_model.frame_units("tilt", start.zoom)
    moved = PtzMotorPose(start.pan, round(start.tilt + .1 * span), start.zoom)

    first = NormalizedRect(.40, .60, .20, .40)  # head at 0.60, body off the bottom

    def tilt(box, observed):
        controller = SmoothPtzVelocityController()
        controller.update(actual=start, desired=start, config=config, now=10.0,
                          live_bounds=first, ease_motion=True, responsive_tracking=True,
                          observed_at=10.0)
        return controller.update(actual=moved, desired=moved, config=config, now=10.3,
                                 live_bounds=box, ease_motion=True, responsive_tracking=True,
                                 observed_at=observed).tilt

    # Stale: the 10.0 s frame again at 10.3 s, after the camera tilted down
    # 0.1 of a frame. Fresh: a 10.3 s frame with the head where it is now.
    stale = tilt(first, 10.0)
    fresh = tilt(NormalizedRect(.40, .50, .20, .50), 10.3)
    assert abs(stale - fresh) <= 1
