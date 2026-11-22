"""Dev on the user's notes of 2026-11-07 (virtual stage, d016cf9).

10_crowd_single: "the speaker is being cutoff" (118.6 s). The speaker went
up the stage steps while an usher passed in front; the crossing hold stopped
the tilt on two analyses in three, and a head cut off at the top read as a
head at the edge.
"""
from __future__ import annotations

from production_hub.core.config.models import PtzAutomationConfig
from production_hub.tracking.models import NormalizedRect
from production_hub.tracking.ptz_geometry import PtzMotorPose
from production_hub.tracking.velocity_controller import SmoothPtzVelocityController


def test_a_head_cut_off_at_the_top_tilts_up_hard():
    # Read as at the edge, the push back was a third of the climb it chased.
    controller, config, commands = SmoothPtzVelocityController(), PtzAutomationConfig(), []
    box = NormalizedRect(.44, 0.0, .12, .55)
    for k in range(12):
        now = 10.0 + k / 12
        commands.append(controller.update(
            actual=PtzMotorPose(43600, 33400, 2400), desired=PtzMotorPose(43600, 33400, 2400), config=config,
            now=now, live_bounds=box, responsive_tracking=True, observed_at=now - .25,
            live_extent=box, live_torso=(.5, .5),
        ))
    assert all(command.tilt >= 70 for command in commands[2:])


def _climb_through_a_crossing(held_from, frames):
    # Climbing (the head 0.1 frames/s up the picture) and drifting right;
    # from `held_from` an usher passes and two analyses in three are held.
    controller, config, commands = SmoothPtzVelocityController(), PtzAutomationConfig(), []
    for k in range(frames):
        now = 10.0 + k / 12
        hold = k >= held_from and (k % 3 != 0 or k >= held_from + 6)
        box = NormalizedRect(.40 + .004 * k, .20 - .008 * k, .12, .60)
        command = controller.update(
            actual=PtzMotorPose(43600, 33400, 2400), desired=PtzMotorPose(43600, 33400, 2400), config=config,
            now=now, live_bounds=None if hold else box, responsive_tracking=True, observed_at=now - .25,
            live_extent=None if hold else box, live_torso=None if hold else (box.center[0], box.center[0]),
            hold_still=hold,
        )
        commands.append((hold, command))
    return commands


def test_a_climb_keeps_tilting_through_a_crossing_hold():
    commands = _climb_through_a_crossing(28, 34)
    held = [command for hold, command in commands if hold]
    assert held and all(command.tilt > 55 for command in held)
    # The pan holds: a crosser's sideways motion is not the speaker's.
    assert all(command.pan == 50 and command.zoom == 50 for command in held)


def test_a_long_hold_still_stops_the_tilt():
    # Unseen for longer, there is no telling the climb went on.
    commands = _climb_through_a_crossing(28, 48)
    assert commands[-1][0] and commands[-1][1].tilt == 50
