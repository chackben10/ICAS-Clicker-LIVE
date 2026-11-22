"""Dev on the second live run of the merged tracking (2026-11-22).

"It oscillates way too much. it is too jerky." A speaker stood at the lectern
at zoom 3692; the camera swung her from 0.38 to 0.81 to 0.21 of the frame and
back, each swing larger. A still speaker's place in the picture matched the
camera's reported pan only with every PTZ frame taken as ~0.25 s older than
its arrival (0.14-0.39 s over eight windows of both runs). Stamped at
arrival, the tracking credited the camera's own motion to the speaker and
chased it.
"""
from __future__ import annotations

import math
from dataclasses import replace

import pytest

from production_hub.integrations.panasonic_awp import speed_model
from production_hub.tracking.ptz_geometry import PtzMotorPose
from testing.harness.ptz_tracking import build_geometry, ptz_view_box, run_scenario, scenario
from testing.harness.stage_simulation import DT, DelayedPanasonic, ObservationEffects, StagePerson


class _ArrivalStamped(ObservationEffects):
    """Frames delivered late and stamped when they arrive, as live."""

    def __call__(self, video, now, index):
        super().__call__(video, now, index)
        for key, value in video.tracking.values.items():
            video.tracking.values[key] = replace(value, frame_captured_monotonic=now)


def _swaying_speaker(effects) -> float:
    # A speaker leaning a little either way at the lectern (0.15 of a tight
    # frame), the frames 0.4 s late and the camera answering in 0.2 s.
    zoom = 3692
    initial = PtzMotorPose(round(46000 - .40 * 9000), round(32000 + .57 * 5200), zoom)
    width = ptz_view_box(build_geometry(), initial).width
    speaker = StagePerson("speaker", x=.40)
    frames = [
        (replace(speaker, x=speaker.x + (.075 * width * math.sin(2 * math.pi * k * DT / 2.5) if k * DT > 3 else 0)),)
        for k in range(round(20 / DT))
    ]
    case = replace(scenario("lectern-sway", frames, initial_pose=initial, warmup_steps=8),
                   motion_easing_enabled=True, tracking_refinements_enabled=True)
    recording = run_scenario(case, decision_interval=DT, observation_transform=effects,
                             camera_factory=lambda pose: DelayedPanasonic(pose, delay=.2, response=.12))
    pans = [step.pan for step in recording.steps[round(5 / DT):]]
    return (max(pans) - min(pans)) / speed_model.frame_units("pan", zoom)


def test_frames_stamped_when_the_camera_saw_them_hold_a_swaying_speaker():
    assert _swaying_speaker(ObservationEffects(latency=.4)) < .06


def test_frames_stamped_on_arrival_swing_the_camera():
    # Why the capture stamp matters: the live failure, reproduced.
    assert _swaying_speaker(_ArrivalStamped(latency=.4)) > .15


def test_ptz_frames_are_stamped_when_the_camera_saw_them(monkeypatch):
    from types import SimpleNamespace

    from PySide6.QtGui import QImage

    from production_hub.core.config.models import CameraTrackingConfig
    from production_hub.tracking.models import NormalizedRect, PersonCandidate
    from production_hub.tracking.service import PTZ_FRAME_LATENCY, PersonTrackingService
    from production_hub.video.models import VideoSourceKey

    assert PTZ_FRAME_LATENCY == pytest.approx(.25)
    tracking = PersonTrackingService(None, CameraTrackingConfig())
    detector = SimpleNamespace(backend_name="test", detect=lambda image: [
        PersonCandidate(NormalizedRect(.4, .2, .2, .5), .9)])
    times = iter([100.0, 100.1, 200.0, 200.1])
    monkeypatch.setattr("production_hub.tracking.service.time.monotonic", lambda: next(times))
    image = QImage(10, 10, QImage.Format.Format_RGB32)
    tracking._analyze(VideoSourceKey.PTZ, 1, image, detector, captured_monotonic=99.9)
    tracking._analyze(VideoSourceKey.AUDIENCE, 1, image, detector, captured_monotonic=199.9)
    assert tracking.snapshot(VideoSourceKey.PTZ).frame_captured_monotonic == pytest.approx(99.65)
    # The Audience camera's frames feed no motion estimate; left as they are.
    assert tracking.snapshot(VideoSourceKey.AUDIENCE).frame_captured_monotonic == pytest.approx(199.9)
