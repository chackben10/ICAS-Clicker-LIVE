"""Real motion: 28 s of Sunday run A (2026-10-11), a speaker in a packed group.

Replayed closed loop through the tracking (sunday_closed_loop.py). With
torso framing the shot is tight, the neighbours overlap the speaker for many
seconds, and the lock used to treat that as a crossing the whole time,
fall back on height alone, and hand itself to a seated bystander.
"""
from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "testing" / "tools" / "ptz_debug"))

import sunday_closed_loop as replay  # noqa: E402
import testing.harness.stage_simulation as sim  # noqa: E402
from testing.harness.ptz_tracking import run_scenario  # noqa: E402

FIXTURE = ROOT / "testing" / "fixtures" / "tracking" / "sunday_A_packed_group.json"


def _run(seed):
    frames = [(item[0], {int(k): tuple(v) for k, v in item[1].items()}, item[2], *item[3:])
              for item in json.load(open(FIXTURE))]
    # Armed tight on the speaker alone, as live (the excerpt starts in the
    # group; arming there would lock the whole group instead).
    start = frames[0][0]
    frames = [
        (t, {k: v for k, v in people.items() if k == speaker} if t < start + 1.0 and speaker is not None
         else people, speaker, *rest)
        for t, people, speaker, *rest in frames
    ]
    case, _ = replay.build_case(frames, "A")
    case = replace(case, motion_easing_enabled=True, tracking_refinements_enabled=True)

    def camera(pose):
        panasonic = sim.DelayedPanasonic(pose, delay=.15, response=.12)
        panasonic.rate_error = (1.5, 2.5)
        return panasonic

    effects = replay.Noisy(sim.ObservationEffects(latency=.25), sum(map(ord, "A")) + 1000 * seed)
    recording = run_scenario(case, decision_interval=replay.DT, camera_factory=camera,
                             observation_transform=effects)
    return replay.evaluate(recording, case)


def test_speaker_in_a_packed_group_keeps_the_lock():
    for seed in (0, 1, 2):
        result = _run(seed)
        assert result["speaker_in_shot"] >= 0.9, (seed, result["speaker_in_shot"])
        assert result["framing_someone_else_s"] <= 1.0, (seed, result["framing_someone_else_s"])
