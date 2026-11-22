from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any

from production_hub.integrations.panasonic_awp import speed_model
from production_hub.tracking.models import NormalizedRect
from production_hub.tracking.ptz_geometry import PtzMotorPose

# Responsive (Production Hub Dev) pursuit works in picture speed -- frame
# widths or heights per second -- and converts to AW speed through the
# measured AW-HE120 model. The camera already slows pan/tilt as it zooms in,
# so a fixed speed cap left it unable to keep up with a walker at sermon zoom
# (speed 26 is ~0.23 frames/s there); picture speed is the same at any zoom.
_PURSUIT_GAIN = 1.6
_PURSUIT_LOOKAHEAD = 0.30
# Seconds between sending a speed and the camera moving at it.
_COMMAND_DELAY = 0.10
# How far a correction runs on after the command that ends it: the command
# delay plus the motor easing to its new speed. A still subject's correction
# that ignored it ran a frame-age past the target and came back -- at arm
# the head went from 0.37 to -0.10 and hunted for 8 s (virtual 10-25 P).
_STILL_LEAD = 0.25
# ... of the motion the camera is really making: the commanded speed eased
# as the motor eases it. On the raw command the lead fed straight back and
# the command alternated step to step.
_LEAD_TIME_CONSTANT = 0.15
# The first tilt after arming accelerates over one analysis interval.
_FIRST_STEP = 1.0 / 12.0
# A sprint: one person turning the camera faster than anyone walks, in pan
# units/s (an angle, so the same at any zoom: in frames/s a brisk walk at
# sermon zoom read as a sprint and pumped the zoom on Sunday M). Walking
# reaches ~1,100; the preacher who ran across the front in virtual 10-25 P
# (141 s) was 3,000-4,000, the camera's own top speed, and the half second
# of video and motor delay alone put him out of the shot.
_SPRINT_PAN_RATE = 1500.0
# ... so a sprint widens at once, further and faster than an edge escape,
_SPRINT_ZOOM_UNITS = 650
_SPRINT_ZOOM_SPEED = 40
# ... and once they are calm again, the way back is closed at this speed
# while still far short (the last stretch keeps the creep). At the ordinary
# tightening speed the preacher stood centred at 0.24 of the frame for 10 s
# after his sprint (virtual 10-25 P, corrected scene, 144-155 s).
_SPRINT_RETURN_SPEED = 20
_SPRINT_RETURN_SECONDS = 20.0
# ... and is matched with the acceleration otherwise kept for braking.
_SPRINT_ACCELERATION = 6.0
# Lost while sprinting toward the edge: keep turning at their speed this
# long rather than stopping dead where they left the picture.
_COAST_SECONDS = 1.5
_COAST_FULL_SECONDS = 0.5
_COAST_EDGE = 0.30
_SPRINT_STEP_WINDOW = 0.25
_DROPOUT_KEEP_SECONDS = 0.35
_PURSUIT_MAX_PAN = 1.2
_PURSUIT_MAX_TILT = 0.8
_PURSUIT_ACCELERATION = 2.4
_PURSUIT_BRAKING = 6.0
_WALK_THRESHOLD = 0.06
_WALK_HOLD = 0.01
# Walking for the calm hold: the camera follows outright above this.
_WALKING_NOW_FACTOR = 2.5
_CENTER_TOLERANCE_X = 0.05
_RECOVERY_GAIN = 1.4
_RECOVERY_MAX_SPEED = 0.6
_VELOCITY_TIME_CONSTANT = 0.35
_SPEED_WINDOW = 0.5
_SPEED_MINIMUM_SPAN = 0.2
_IMAGE_EDGE = 0.015
_ESCAPE_ZOOM_UNITS = 320
_TIGHTEN_EDGE_MARGIN = 0.08
# A head this close to the top while tightening is the tilt trailing the
# zoom; for up to this long one person's zoom-in keeps its last target and
# a group's holds.
_HEAD_CUT_EDGE = 0.03
_HEAD_CUT_SECONDS = 2.0
# Zoom-in feed-forward to tilt measures the zoom over this window.
_ZOOM_FEED_WINDOW = 0.4
_ZOOM_FEED_SHARE = 0.5
_GROUP_ZOOM_FEED_SHARE = 1.0
_HEADROOM_TRIGGER = 0.04
_HEADROOM_TARGET = 0.07
# A head cut off at the top is taken to be this far above the frame.
_TOP_CUT_HEAD = 0.20
# Through a crossing hold the tilt keeps the speaker's own climb this long.
_HOLD_CLIMB_SECONDS = 0.6
_CALM_TIME_CONSTANT = 0.30
_CALM_START_X = 0.08
_CALM_STOP = 0.03
_CALM_LIMIT = 0.25
_ZOOM_TIME_CONSTANT = 0.8
_ZOOM_START = 110
_ZOOM_STOP = 30
# Zoom in reluctantly, out decisively, and remember (live 2026-10-25: a
# pacing preacher made the lens pump 2700 <-> 3300 every ~5 s -- tighten,
# a few steps trip the escape widening, the box reads short, tighten again
# at full restore speed). The settle after walking was 3 s; with pose body
# boxes the box no longer reads short, and a pacing preacher then stayed
# wide for most of a run (virtual 10-25 P: 267 of 866 wide frames).
# A pair still needs the long settle: one member stopping is not the
# group stopping, and at 1 s the pair left the shot twice as often
# (virtual 10-25 R).
_ZOOM_IN_SETTLE_SECONDS = 2.0
_GROUP_ZOOM_IN_SETTLE_SECONDS = 3.0
_GROUP_HEADROOM = 0.12
# A group's zoom-in ramps over the same span as its widening, down to this.
_GROUP_ZOOM_RAMP = 300.0
_GROUP_TIGHTEN_FINISH = 2.0
# Body-box framing (user design, 2026-10-25): the head top sits HEADROOM
# from the top of the frame; limbs (the full box) only claim room near an
# edge, first by recomposing up to COMPOSE_LIMIT of the frame, then by
# zooming out, and the shot stays that wide for ROOM_HOLD after.
_HEADROOM = 0.10
_ROOM_EDGE = 0.03
_COMPOSE_LIMIT = 0.06
_ROOM_HOLD_SECONDS = 4.0
_ROOM_QUANTILE = 0.8
_ZOOM_FOLLOW_SECONDS = 1.0
_ZOOM_FOLLOW_SPEED = 3.0
_HEAD_HOLD = 0.035
_CORRECTION_HOLD = 0.01
_HEAD_CALM_START = 0.04
_CLIPPED_REACH = 0.06
_MINIMUM_OFFSET = 2
_ZOOM_IN_FINISH = 25
_ZOOM_IN_RESUME = 40
# A torso this close to a side edge means the person is leaving the shot.
_TORSO_EDGE = 0.06
_ROOM_MAXIMUM_SCALE = 1.3
_LOST_WIDEN_UNITS = 900
_ABSENT_RESTLESS_SECONDS = 0.5
_LOST_ANCHOR_RELEASE = 2.0
_ZOOM_IN_WINDOW_SECONDS = 2.5
_ZOOM_IN_MAXIMUM_SPEED = 5.0
_ZOOM_IN_FAST_GAP = 300.0
_ZOOM_IN_CREEP_GAP = 250.0
# A request within rounding of the current zoom is a hold, not a size.
_HOLD_REQUEST_UNITS = 3
_ZOOM_CEILING_MARGIN = 150.0
_ZOOM_CEILING_RELAX = 8.0
_OVERFULL_HEIGHT = 0.92
_OVERFULL_CLIPPED_HEIGHT = 0.84
_OVERFULL_TIME_CONSTANT = 0.3
_EDGE_TIME_CONSTANT = 0.25
_EDGE_HORIZON = 0.30
_EDGE_OUTWARD_SPEED = 0.10
# Measured picture-speed correction. Live (2026-10-18) the tilt ran about
# twice the speed the model promised at zoom 2600-3000 -- the speed table and
# the calibrated frame size both disagree with the camera there -- so every
# correction overshot by 0.3-0.7 of the frame and the head bounced between
# the top edge and the lower third every 2-3 s. The controller compares how
# far the picture really moved with how far its own commands said it would
# and scales later commands by the ratio.
_COMPENSATE_FRAME_AGE = True
_RATE_WINDOW = 0.4
_RATE_DELAY = 0.25
_RATE_MINIMUM_TRAVEL = 0.02
_RATE_MEMORY = 0.9
_RATE_EVIDENCE = 0.02
_RATE_NEUTRAL = 0.02
# The model was measured on this camera; live it has only ever run faster.
# Believing it slower would strengthen every command -- the overshoot this
# exists to stop -- so the correction never goes below the model.
_RATE_MINIMUM = 1.0
_RATE_MAXIMUM = 4.0
_OSCILLATION_SPEED = 0.10
_MINIMUM_GAIN = 0.25
_REDETECTION_JUMP = 0.25
_MAXIMUM_SUBJECT_SPEED = 1.0


@dataclass(frozen=True, slots=True)
class PtzVelocityCommand:
    """Panasonic AWP speed values; 50 is neutral on every axis."""

    pan: int = 50
    tilt: int = 50
    zoom: int = 50

    @property
    def moving(self) -> bool:
        return (self.pan, self.tilt, self.zoom) != (50, 50, 50)


class SmoothPtzVelocityController:
    """Closed-loop, acceleration-limited tracking motion.

    Absolute position steps make a camera move, settle, and move again. This
    controller instead keeps a low continuous speed while error exists and
    ramps that speed up/down as the subject crosses a soft image dead zone.
    """

    def __init__(self) -> None:
        self._last_update: float | None = None
        self._pan_delta = 0.0
        self._tilt_delta = 0.0
        self._zoom_delta = 0.0
        self._filtered_x_error = 0.0
        self._filtered_y_error = 0.0
        self._last_live_center: tuple[float, float] | None = None
        self._subject_velocity_x = 0.0
        self._subject_velocity_y = 0.0
        self._zoom_direction = 0
        self._zoom_direction_since = 0.0
        # Responsive pursuit: commanded aim speed in picture units (+x right,
        # +y down), the subject's own motion as a still camera would see it,
        # and recent aim speeds to line up with late-arriving detections.
        self._aim_x = 0.0
        self._aim_y = 0.0
        self._world_vx = 0.0
        self._world_vy = 0.0
        self._aim_history: list[tuple[float, float, float]] = []
        self._escape_until = 0.0
        self._escape_floor: float | None = None
        self._escaped_at = -1e9
        # The subject's pan speed (motor units/s) while last seen sprinting
        # toward an edge, and when; and its last few step speeds, which the
        # half-second fit trails while a sprint is still speeding up.
        self._coast_pan = 0.0
        self._coast_seen_at = -1e9
        self._recent_steps: list[tuple[float, float]] = []
        self._escape_start_zoom = 0.0
        self._escape_sprint_until = -1e9
        self._sprint_widened_at = -1e9
        self._last_live_edges: tuple[float, float] | None = None
        self._last_observed_at: float | None = None
        # Whether the last update saw anything worth fast analysis.
        self.motion_active = False
        # Per-axis loop gain, cut when commands flip back and forth: the
        # speed model can be off by a large factor (calibration footprints
        # disagree 1.6x at telephoto), and over-correction must die out.
        self._gain_x = 1.0
        self._gain_y = 1.0
        self._last_target_x = 0.0
        self._last_target_y = 0.0
        self._pose_history: list[tuple[float, float, float]] = []
        self._zoom_history: list[tuple[float, float]] = []
        # Real picture speed / modelled picture speed per axis, learned from
        # the camera's reported position. Kept across re-arms: it belongs to
        # the camera, not the subject.
        self._rate_gain = [1.0, 1.0]
        self._rate_fit = [[0.0, 0.0], [0.0, 0.0]]
        self._rate_checked_at = -1e9
        self._zoom_request: float | None = None
        # The last request to tighten, and when: what a zoom-in was heading for.
        self._tight_request: float | None = None
        self._tight_request_at = 0.0
        self._world_track: list[tuple[float, float, float]] = []
        self._zooming = False
        self._overfull_height: float | None = None
        # Recent zoom requests (time, zoom), when the subject last walked or
        # escaped, and the highest zoom allowed after an escape.
        self._zoom_requests: list[tuple[float, int]] = []
        self._restless_at = -1e9
        self._present_at = -1e9
        self._lost_anchor: int | None = None
        self._missing_at = -1e9
        self._zoom_ceiling: float | None = None
        self._room_ceiling: float | None = None
        self._room_until = -1e9
        self._reach_history: list[tuple[float, tuple[float, float, float]]] = []
        self._zoomed_at = -1e9
        self._zoom_in_resting = False
        self._edge_speed = (0.0, 0.0)
        self._edges_on_torsos = False
        # Consecutive same-direction motion readings per axis.
        self._streak_x = 0
        self._streak_y = 0
        # Calm hold: smoothed centring error and whether each axis is settled.
        self._calm_x = 0.0
        self._calm_y = 0.0
        self._calm_reference: tuple[float, float] | None = None
        self._lead_aim_x = 0.0
        self._lead_aim_y = 0.0
        self._first_step = True
        self._eased_start = True
        self._settled_x = True
        self._settled_y = True

    def restart_zoom_window(self) -> None:
        """The framing changed kind (full body <-> preacher view): earlier
        requests describe a different shot and must not hold this one back."""

        self._zoom_requests = []
        self._zoom_request = None

    def reset(self) -> None:
        self._last_update = None
        self._pan_delta = 0.0
        self._tilt_delta = 0.0
        self._zoom_delta = 0.0
        self._filtered_x_error = 0.0
        self._filtered_y_error = 0.0
        self._last_live_center = None
        self._subject_velocity_x = 0.0
        self._subject_velocity_y = 0.0
        self._zoom_direction = 0
        self._zoom_direction_since = 0.0
        self._aim_x = 0.0
        self._aim_y = 0.0
        self._world_vx = 0.0
        self._world_vy = 0.0
        self._aim_history = []
        self._escape_until = 0.0
        self._escape_floor = None
        self._escaped_at = -1e9
        self._coast_pan = 0.0
        self._coast_seen_at = -1e9
        self._recent_steps = []
        self._escape_start_zoom = 0.0
        self._escape_sprint_until = -1e9
        self._sprint_widened_at = -1e9
        self._last_live_edges = None
        self._last_observed_at = None
        self._gain_x = 1.0
        self._gain_y = 1.0
        self._last_target_x = 0.0
        self._last_target_y = 0.0
        self._pose_history = []
        self._zoom_history = []
        self._zoom_request = None
        self._tight_request = None
        self._zooming = False
        self._overfull_height = None
        self._zoom_requests = []
        self._restless_at = -1e9
        self._present_at = -1e9
        self._lost_anchor = None
        self._missing_at = -1e9
        self._zoom_ceiling = None
        self._room_ceiling = None
        self._room_until = -1e9
        self._reach_history = []
        self._zoomed_at = -1e9
        self._zoom_in_resting = False
        self._streak_x = 0
        self._streak_y = 0
        self._calm_x = 0.0
        self._calm_y = 0.0
        self._calm_reference = None
        self._lead_aim_x = 0.0
        self._lead_aim_y = 0.0
        self._eased_start = True
        self._settled_x = True
        self._settled_y = True

    def halt(self) -> PtzVelocityCommand:
        # Stopping the camera does not stop the person: a sprinter just lost
        # is still worth coasting after once the automation moves again.
        coast = (self._coast_pan, self._coast_seen_at, self._sprint_widened_at)
        self.reset()
        self._coast_pan, self._coast_seen_at, self._sprint_widened_at = coast
        # Resuming after a loss is not arming: the person is off centre and
        # the first command may be a full one (eased, every reacquisition in
        # a scene of frequent losses started slow; Sunday Q in shot 64->29%).
        self._eased_start = False
        return PtzVelocityCommand()

    def update(
        self,
        *,
        actual: PtzMotorPose,
        desired: PtzMotorPose,
        config: Any,
        now: float,
        live_bounds: NormalizedRect | None,
        group_tracking: bool = False,
        ease_motion: bool = False,
        responsive_tracking: bool = False,
        image_motion_scale: tuple[float, float] | None = None,
        frame_spans: tuple[float, float] | None = None,
        observed_at: float | None = None,
        live_extent: NormalizedRect | None = None,
        hold_still: bool = False,
        live_torso: tuple[float, float] | None = None,
    ) -> PtzVelocityCommand:
        self._first_step = self._last_update is None and self._eased_start
        elapsed = (
            1.0 / max(1.0, float(config.decision_fps))
            if self._last_update is None
            else max(0.04, min(0.50, now - self._last_update))
        )
        self._last_update = now
        if responsive_tracking and hold_still and live_bounds is None:
            # Someone is crossing the speaker and identity is withheld until
            # they separate: hold the shot. Widening and re-aiming on the
            # wide camera there swung the picture away and back.
            # The pan holds; a climb does not. Stopped on every withheld
            # analysis (two in three while an usher passed), the tilt never
            # caught a speaker going up the stage steps and the head left
            # the top (the user on virtual 10_crowd_single, 118 s: "the
            # speaker is being cutoff"). People crossing in front move
            # sideways, so the vertical speed is the speaker's own; carrying
            # the pan on too handed the shot to a crosser (78 s).
            self._pan_delta = self._zoom_delta = 0.0
            self._aim_x = 0.0
            self._aim_y = (
                _ramp(self._aim_y, self._trusted_vy(), elapsed)
                if now - self._present_at <= _HOLD_CLIMB_SECONDS else 0.0
            )
            gain_tilt = self._rate_gain[1]
            self._tilt_delta = speed_model.offset_for_picture_speed("tilt", -self._aim_y / gain_tilt, actual.zoom)
            self.motion_active = True
            return PtzVelocityCommand(tilt=_aw_speed(self._tilt_delta))
        if responsive_tracking:
            return self._pursue(
                actual=actual,
                desired=desired,
                config=config,
                now=now,
                elapsed=elapsed,
                live_bounds=live_bounds,
                group_tracking=group_tracking,
                frame_spans=frame_spans,
                observed_at=observed_at,
                live_extent=live_extent,
                live_torso=live_torso,
            )
        easing = ease_motion and not group_tracking and live_bounds is not None

        if live_bounds is not None:
            center_x, center_y = live_bounds.center
            x_error = center_x - 0.50
            y_error = center_y - 0.48
            smoothing = float(config.continuous_error_smoothing)
            self._filtered_x_error += (x_error - self._filtered_x_error) * smoothing
            self._filtered_y_error += (y_error - self._filtered_y_error) * smoothing
            if self._last_live_center is not None:
                measured_x = max(
                    -0.65,
                    min(0.65, (center_x - self._last_live_center[0]) / elapsed),
                )
                measured_y = max(
                    -0.65,
                    min(0.65, (center_y - self._last_live_center[1]) / elapsed),
                )
                velocity_smoothing = float(config.continuous_velocity_smoothing)
                self._subject_velocity_x += (
                    measured_x - self._subject_velocity_x
                ) * velocity_smoothing
                self._subject_velocity_y += (
                    measured_y - self._subject_velocity_y
                ) * velocity_smoothing
            self._last_live_center = (center_x, center_y)
            prediction = float(config.continuous_prediction_seconds)
            # A one-step correction should not get the same velocity lead as
            # a person walking toward the edge of the shot.
            pan_prediction = prediction * (_smoothstep(abs(x_error) / 0.25) if easing else 1.0)
            tilt_prediction = prediction * (_smoothstep(abs(y_error) / 0.25) if easing else 1.0)
            predicted_x_error = _predicted_error(
                self._filtered_x_error,
                self._subject_velocity_x,
                pan_prediction,
            )
            predicted_y_error = _predicted_error(
                self._filtered_y_error,
                self._subject_velocity_y,
                tilt_prediction * 0.55,
            )
            image_target = _eased_image_axis_target if easing else _image_axis_target
            target_pan = image_target(
                predicted_x_error,
                float(config.subject_center_deadband_x),
                float(config.continuous_pan_max_speed),
            )
            # Panasonic tilt speed is above 50 for up and below 50 for down.
            target_tilt = -image_target(
                predicted_y_error,
                float(config.subject_center_deadband_y),
                float(config.continuous_tilt_max_speed),
            )
            pan_urgency = _catch_up_urgency(predicted_x_error)
            tilt_urgency = _catch_up_urgency(predicted_y_error)
        else:
            # Audience-camera reacquisition has no PTZ image-space rectangle.
            # Use the calibrated absolute target only as an error measurement;
            # the camera is still driven by a continuous bounded speed.
            # Panasonic's continuous pan command and absolute pan-position
            # coordinate have opposite signs: values below 50 increase the
            # reported motor position, while values above 50 decrease it.
            # PTZ-image tracking does not expose that distinction because it
            # works directly in screen space; calibrated Audience recovery
            # must invert the absolute motor error here.
            target_pan = -_motor_axis_target(
                desired.pan - actual.pan,
                max(10, round(config.pan_deadband_units * image_motion_scale[0])) if image_motion_scale else int(config.pan_deadband_units),
                1400.0,
                float(config.continuous_pan_max_speed),
            )
            target_tilt = -_motor_axis_target(
                desired.tilt - actual.tilt,
                max(10, round(config.tilt_deadband_units * image_motion_scale[1])) if image_motion_scale else int(config.tilt_deadband_units),
                900.0,
                float(config.continuous_tilt_max_speed),
            )
            pan_urgency = _catch_up_urgency((desired.pan - actual.pan) / 1400.0 * .32)
            tilt_urgency = _catch_up_urgency((desired.tilt - actual.tilt) / 900.0 * .32)
            self._filtered_x_error = 0.0
            self._filtered_y_error = 0.0
            self._last_live_center = None
            self._subject_velocity_x = 0.0
            self._subject_velocity_y = 0.0

        urgent_widen = group_tracking and desired.zoom < actual.zoom
        target_zoom = self._zoom_target(
            actual, desired, config, now, urgent_widen=urgent_widen,
        )
        if live_bounds is None and target_zoom > 0:
            # Keep the field of view open during wide-camera reacquisition.
            # Zooming in before the locked person is visible in the PTZ image
            # makes reacquisition harder and can immediately lose them again.
            target_zoom = 0.0
        maximum_change = float(config.continuous_speed_slew_per_second) * elapsed
        pan_change = tilt_change = maximum_change
        if responsive_tracking:
            # The live camera overshot repeatedly at zoom 3452-3663 with the
            # new wide-shot boost. Taper that extra gain out before telephoto;
            # retain the established motion envelope for tight podium shots.
            # Apply the same weight to acceleration and speed, including
            # Audience recovery, so losing a detection cannot restore the boost.
            boost_weight = 1.0 - _smoothstep((actual.zoom - 2900.0) / 300.0)
            # A tight shot still needs escape authority at the frame edge.
            # Keep the telephoto suppression for ordinary framing corrections.
            pan_edge = _smoothstep((abs(x_error) - .38) / .10) if live_bounds is not None and x_error * self._subject_velocity_x > .02 else 0.0
            tilt_edge = _smoothstep((abs(y_error) - .38) / .10) if live_bounds is not None and y_error * self._subject_velocity_y > .02 else 0.0
            pan_urgency *= max(boost_weight, pan_edge)
            tilt_urgency *= max(boost_weight, tilt_edge)
            # Keep the existing gentle gain near centre; reserve additional
            # speed and acceleration for pursuit near an edge or reacquisition.
            target_pan = _catch_up_target(target_pan, pan_urgency, config.continuous_pan_max_speed, 44)
            target_tilt = _catch_up_target(target_tilt, tilt_urgency, config.continuous_tilt_max_speed, 32)
            extra_slew = max(0.0, 60.0 - float(config.continuous_speed_slew_per_second)) * elapsed
            pan_change += extra_slew * max(boost_weight, pan_edge) * max(pan_urgency, _catch_up_urgency(self._pan_delta / 44.0 * .32))
            tilt_change += extra_slew * max(boost_weight, tilt_edge) * max(tilt_urgency, _catch_up_urgency(self._tilt_delta / 32.0 * .32))
        if image_motion_scale is not None and live_bounds is not None:
            # Keep fine corrections gentle, but restore pursuit authority as
            # a subject approaches the frame edge. A fixed telephoto cap could
            # otherwise make a fast-moving pair impossible to catch.
            pan_scale = image_motion_scale[0]
            tilt_scale = image_motion_scale[1]
            pan_scale += (1-pan_scale)*_smoothstep((abs(x_error)-.20)/.30)
            tilt_scale += (1-tilt_scale)*_smoothstep((abs(y_error)-.20)/.30)
            target_pan *= pan_scale
            target_tilt *= tilt_scale
        if ease_motion:
            # Every routine pan/tilt slowdown gets the same taper, including
            # group tracking and calibrated recovery. Only single-person
            # small corrections also soften acceleration near the centre.
            target_pan = _ease_axis(
                self._pan_delta, target_pan, elapsed,
                small_correction_error=x_error if easing else None,
            )
            target_tilt = _ease_axis(
                self._tilt_delta, target_tilt, elapsed,
                small_correction_error=y_error if easing else None,
            )
        self._pan_delta = _slew(self._pan_delta, target_pan, pan_change)
        self._tilt_delta = _slew(self._tilt_delta, target_tilt, tilt_change)
        group_widening = group_tracking and (target_zoom < 0 or self._zoom_delta < 0)
        if group_widening and target_zoom == 0:
            # Stop promptly at the requested width rather than coasting wider
            # at the faster group speed.
            self._zoom_delta = 0.0
        else:
            self._zoom_delta = _slew(
                self._zoom_delta,
                target_zoom,
                max(1.0, maximum_change * (1.5 if group_widening else 0.55)),
            )

        return PtzVelocityCommand(
            pan=_aw_speed(self._pan_delta),
            tilt=_aw_speed(self._tilt_delta),
            zoom=_aw_speed(self._zoom_delta),
        )

    def _pursue(
        self,
        *,
        actual: PtzMotorPose,
        desired: PtzMotorPose,
        config: Any,
        now: float,
        elapsed: float,
        live_bounds: NormalizedRect | None,
        group_tracking: bool,
        frame_spans: tuple[float, float] | None,
        observed_at: float | None = None,
        live_extent: NormalizedRect | None = None,
        live_torso: tuple[float, float] | None = None,
    ) -> PtzVelocityCommand:
        """Follow in picture speed: match the subject's motion, then centre it.

        Detections are ~0.3 s old, so the camera aim that produced them is
        looked up from that long ago; adding it back to the image velocity
        gives the subject's own motion, which the camera matches outright
        instead of discovering it as a growing error. A still subject inside
        the centre band holds the camera completely still.
        """

        zoom = actual.zoom
        escaping = False
        sprinting = False
        walk_confirmed = False
        room_scale = 1.0
        creep_x = creep_y = False
        self._aim_history.append((now, self._aim_x, self._aim_y))
        self._aim_history = [item for item in self._aim_history if item[0] >= now - 2.0]
        self._pose_history.append((now, float(actual.pan), float(actual.tilt)))
        self._zoom_history.append((now, float(actual.zoom)))
        self._zoom_history = [item for item in self._zoom_history if item[0] >= now - 2.0]
        self._pose_history = [item for item in self._pose_history if item[0] >= now - 2.0]
        pan_span, tilt_span = frame_spans or (
            speed_model.frame_units("pan", zoom),
            speed_model.frame_units("tilt", zoom),
        )
        self._calibrate_rates(now, pan_span, tilt_span)
        # When the analysed frame was captured; older pipelines without a
        # stamp fall back to the typical live delay.
        observed = (
            observed_at
            if observed_at is not None and 0.0 <= now - observed_at < 2.0
            else now - _PURSUIT_LOOKAHEAD
        )
        lookahead = max(0.0, now - observed) + _COMMAND_DELAY
        if live_bounds is not None:
            center_x, center_y = live_bounds.center
            if live_torso is not None:
                # Pan follows the torsos (midway between the outermost), not
                # the box, which grows with every gesture.
                center_x = (live_torso[0] + live_torso[1]) / 2.0
            if live_extent is not None:
                # Body-box framing: the torso centred, the head top at the
                # headroom line, recomposed a little for limbs near an edge.
                # The room is held at the largest reach of the last few
                # seconds: following each gesture up and down moved the
                # camera as much as the gestures it was meant to ignore.
                # Stored relative to the body's height: in image units the
                # reach shrinks as the lens widens, and an old, larger value
                # held at a tighter zoom ran the lens out to its widest.
                size = max(0.02, live_bounds.height)
                # A body box cut by the frame misplaces the head and the
                # reach; one such frame held for seconds zoomed out 2x.
                if _IMAGE_EDGE < live_bounds.y and live_bounds.y + live_bounds.height < 1.0 - _IMAGE_EDGE:
                    reach = tuple(value / size for value in _reach(center_x, live_bounds, live_extent))
                    self._reach_history.append((now, reach))
                self._reach_history = [
                    item for item in self._reach_history if item[0] >= now - _ROOM_HOLD_SECONDS
                ]
                if self._reach_history:
                    held = tuple(
                        size * _quantile([item[1][k] for item in self._reach_history], _ROOM_QUANTILE)
                        for k in range(3)
                    )
                else:
                    held = (0.0, 0.0, 0.0)
                x_target, head_line, room_scale = _limb_room(held)
                room_scale = min(room_scale, _ROOM_MAXIMUM_SCALE)
                # The bodies themselves must fit under the head line: a group
                # framed on width alone ran its feet far off the bottom.
                fit = live_bounds.height / max(0.2, 1.0 - head_line - _ROOM_EDGE)
                room_scale = max(room_scale, fit)
                y_target = head_line + live_bounds.height / 2.0
            else:
                # No pose: the box itself. A group is placed by its highest
                # head, not centred: a pair zoomed out with their box centred
                # left a band of empty stage above them (live 2026-10-25).
                x_target, room_scale = 0.50, 1.0
                y_target = (
                    min(0.48, _GROUP_HEADROOM + live_bounds.height / 2.0)
                    if group_tracking else 0.48
                )
            x_error = center_x - x_target
            y_error = center_y - y_target
            # The box is from a frame ~0.3 s old; the camera has moved since.
            # Where a still subject sits in the picture *now* (+x right,
            # +y down). The urgent rules below act on this, not on the old
            # frame: live, a head seen at the top edge kept forcing the tilt
            # after the camera had already passed it, and the overshoot then
            # tripped the step-down rule the other way.
            pan_then, tilt_then = self._pose_at(observed, actual)
            moved_x = (actual.pan - pan_then) / max(1.0, pan_span)
            moved_y = (tilt_then - actual.tilt) / max(1.0, tilt_span)
            compensated_y = _COMPENSATE_FRAME_AGE and abs(self._streak_y) < 4
            if compensated_y:
                # Tilt on where the head is now, not where the ~0.3 s old
                # frame shows it: add the camera's measured tilt since that
                # frame, and its zoom (about the frame centre). Without this
                # every tilt correction ran a frame's age past the target --
                # at the camera's real, faster-than-modelled tilt a 0.3-0.7
                # frame overshoot (live, 10-18). Done before the urgent rules
                # below, which used to take the stale error and overshoot the
                # biggest moves most (virtual 10-25 Q: head 0.62 at arm,
                # tilted to -0.33). Vertically a person is near enough still
                # for this to be the whole story; horizontally a slow walk
                # is not, and the pursuit's look-ahead already handles pan.
                reference_y = live_bounds.y if live_extent is not None else center_y
                grow = self._magnification(observed, now, actual)
                y_error += moved_y + (reference_y + moved_y - 0.5) * (grow - 1.0)
            # A box cut off by the frame edge is incomplete: its centre sits
            # inside the frame while the person is further out than it shows.
            # A group wider than the frame touches both edges; its centre is
            # the honest measurement, so only a one-sided clip is pushed out.
            clipped_left = live_bounds.x <= _IMAGE_EDGE
            clipped_right = live_bounds.x + live_bounds.width >= 1.0 - _IMAGE_EDGE
            if live_torso is not None:
                # An arm past the edge is a framing matter (room, zoom); only
                # a torso at the edge means the person is leaving.
                clipped_left = live_torso[0] <= _TORSO_EDGE
                clipped_right = live_torso[1] >= 1.0 - _TORSO_EDGE
            # For a group, a clipped member means the shot is too tight, not
            # that the group moved: forcing a hard pan toward whichever side
            # clipped just clips the other side next -- a smaller whip pan.
            # Groups rely on escape widening instead. Ground the camera has
            # already covered toward them since the frame counts against it.
            if not group_tracking:
                if clipped_left and not clipped_right and x_error < 0:
                    x_error = min(x_error, -0.45 + max(0.0, moved_x))
                if clipped_right and not clipped_left and x_error > 0:
                    x_error = max(x_error, 0.45 - max(0.0, -moved_x))
            if (
                live_bounds.y + moved_y > 0.45
                and live_bounds.y + live_bounds.height >= 1.0 - _IMAGE_EDGE
            ):
                # Head in the lower half and body off the bottom: the person
                # stepped down or crouched, so tilt must go with them. (The
                # error is already where the head is now; the camera's
                # progress must not be counted twice.)
                y_error = max(y_error, 0.40)
            previous_at = self._last_observed_at
            if self._last_live_center is None or previous_at is None:
                self._last_live_center = (center_x, center_y)
                self._last_observed_at = observed
                self._world_track = [(observed, 0.0, 0.0)]
                coast_x = self._coast_speed(now, pan_span)
                if coast_x is not None:
                    # Found again mid-sprint: still running at that speed,
                    # not standing still until two readings agree.
                    self._world_vx = coast_x
                    self._streak_x = 2 if coast_x > 0 else -2
            elif (
                abs(center_x - self._last_live_center[0]) > _REDETECTION_JUMP
                or abs(center_y - self._last_live_center[1]) > _REDETECTION_JUMP
            ):
                # A box that teleports a quarter frame between two analyses
                # is a re-detection or identity glitch, not a walk; using it
                # as speed would fling the camera. Re-baseline instead.
                self._last_live_center = (center_x, center_y)
                self._last_observed_at = observed
                self._world_vx *= 0.5
                self._world_vy *= 0.5
                self._world_track = [(observed, 0.0, 0.0)]
            elif observed - previous_at > 0.02:
                # Velocity between two real detections, with the camera's own
                # motion over that same window added back: the subject's
                # motion as a still camera would have seen it.
                span = observed - previous_at
                # The lens zooms about the frame centre: a point off centre
                # moves outward as it tightens. That is not the person
                # moving; with the head placed near the top it read as a
                # vertical walk and made the tilt fight every zoom.
                grow = self._magnification(previous_at, observed, actual)
                image_vx = (center_x - (0.5 + (self._last_live_center[0] - 0.5) * grow)) / span
                image_vy = (center_y - (0.5 + (self._last_live_center[1] - 0.5) * grow)) / span
                # How far the camera really moved between the two frames,
                # from its reported position -- not from the speed model,
                # whose error would otherwise be mistaken for the subject
                # moving and fed straight back as a limit cycle.
                camera_x, camera_y = self._camera_motion(
                    previous_at, observed, pan_span, tilt_span,
                )
                world_vx = max(-_MAXIMUM_SUBJECT_SPEED, min(_MAXIMUM_SUBJECT_SPEED, image_vx + camera_x))
                world_vy = max(-_MAXIMUM_SUBJECT_SPEED, min(_MAXIMUM_SUBJECT_SPEED, image_vy + camera_y))
                # Speed from where the person has been over the last
                # SPEED_WINDOW, not from the last step: at 12 analyses a
                # second a torso's ~0.006 jitter is +/-0.1 frame/s between
                # two readings -- as much as a walk -- so the streak kept
                # resetting and the camera stopped mid-walk, trailing a
                # walker by 0.12-0.15 of the frame (virtual 10-25 P).
                self._recent_steps = [
                    item for item in self._recent_steps if item[0] >= observed - _SPRINT_STEP_WINDOW
                ] + [(observed, world_vx)]
                _, last_x, last_y = self._world_track[-1] if self._world_track else (0.0, 0.0, 0.0)
                self._world_track.append((observed, last_x + world_vx * span, last_y + world_vy * span))
                self._world_track = [
                    item for item in self._world_track if item[0] >= observed - _SPEED_WINDOW
                ]
                # Horizontal only: vertically a person mostly stands still,
                # and a steadier speed there let box jitter through as
                # tilt moves (tilt reversals 8 -> 14 a minute).
                fitted = _track_slope(self._world_track)
                blend = 1.0 - math.exp(-span / _VELOCITY_TIME_CONSTANT)
                if fitted is not None:
                    world_vx = fitted[0]
                    self._world_vx = world_vx
                else:
                    self._world_vx += (world_vx - self._world_vx) * blend
                self._world_vy += (world_vy - self._world_vy) * blend
                self._streak_x = _motion_streak(self._streak_x, world_vx)
                self._streak_y = _motion_streak(self._streak_y, world_vy)
                self._last_live_center = (center_x, center_y)
                self._last_observed_at = observed
            # Widen rather than lose someone: a person still heading out past
            # the comfortable band is moving faster than a tight shot can
            # follow, so open the frame until they are safely inside it.
            # Only motion the camera is not already matching moves them in
            # the picture.
            drift_x = self._world_vx - self._aim_x
            ahead_x = x_error + drift_x * lookahead
            # Edges, not just the centre: a pair splitting symmetrically keeps
            # a still centre while both sides race for the frame edges.
            # Edges are smoothed (box jitter alone used to fire escapes on
            # still groups, pumping the zoom every few seconds) and must keep
            # moving outward, not merely twitch, to count.
            raw_left, raw_right = live_bounds.x, live_bounds.x + live_bounds.width
            if live_torso is not None:
                # Escape widening is for a person heading out, not an arm.
                raw_left, raw_right = live_torso[0] - _TORSO_EDGE, live_torso[1] + _TORSO_EDGE
            edge_blend = 1.0 - math.exp(-elapsed / _EDGE_TIME_CONSTANT)
            edge_escape = False
            # Torso edges and box edges are different lines; a switch between
            # them is not motion. One analysis without pose put a gesturing
            # arm's box edge 0.08 outside the torso edge, read as someone
            # heading out, and widened a still pair 3430 -> 2990 (the user on
            # virtual 11-01 R, 303 s: "why does it zoom out here").
            on_torsos = live_torso is not None
            if on_torsos != self._edges_on_torsos:
                self._last_live_edges = None
            self._edges_on_torsos = on_torsos
            if self._last_live_edges is None:
                self._last_live_edges = (raw_left, raw_right)
                self._edge_speed = (0.0, 0.0)
            else:
                previous_left, previous_right = self._last_live_edges
                left = previous_left + (raw_left - previous_left) * edge_blend
                right = previous_right + (raw_right - previous_right) * edge_blend
                speed_left = self._edge_speed[0] + ((left - previous_left) / elapsed - self._edge_speed[0]) * edge_blend
                speed_right = self._edge_speed[1] + ((right - previous_right) / elapsed - self._edge_speed[1]) * edge_blend
                self._last_live_edges = (left, right)
                self._edge_speed = (speed_left, speed_right)
                horizon = lookahead + _EDGE_HORIZON
                # Zooming in also pushes edges outward; that is not escape.
                edge_escape = self._zoom_delta <= 0 and (
                    (left + speed_left * horizon < 0.04 and speed_left < -_EDGE_OUTWARD_SPEED)
                    or (right + speed_right * horizon > 0.96 and speed_right > _EDGE_OUTWARD_SPEED)
                )
            escaping = edge_escape or (
                abs(ahead_x) > 0.30 and x_error * drift_x > 0.0
            ) or abs(x_error) >= 0.45 or y_error >= 0.40 or (
                group_tracking and live_bounds.width > 0.92
            )
            # One reading cannot tell a re-frame from the start of a walk;
            # match the subject's speed once two agree.
            trusted_vx = self._world_vx * min(1.0, abs(self._streak_x) / 2.0)
            trusted_vy = self._trusted_vy()
            # A sprint is an escape however central they still are: there is
            # no time to wait for the edge.
            sprinting = not group_tracking and abs(trusted_vx) * pan_span > _SPRINT_PAN_RATE
            escaping = escaping or sprinting
            leaving = center_x < _COAST_EDGE if trusted_vx < 0 else center_x > 1.0 - _COAST_EDGE
            measured = len(self._world_track) >= 3
            episode = now - self._coast_seen_at <= _COAST_SECONDS
            if sprinting and leaving:
                steps = sorted(speed for _, speed in self._recent_steps)
                latest = steps[len(steps) // 2] if steps else 0.0
                speed = trusted_vx if latest * trusted_vx <= 0 else math.copysign(
                    max(abs(trusted_vx), abs(latest)), trusted_vx,
                )
                # Aim right lowers Panasonic pan. Within one sprint keep the
                # fastest reading: a box cut by the edge reads slow.
                coast = -speed * pan_span
                if episode and coast * self._coast_pan > 0 and abs(self._coast_pan) > abs(coast):
                    coast = self._coast_pan
                self._coast_pan = coast
                self._coast_seen_at = now
            elif episode and leaving and trusted_vx * self._coast_pan < 0:
                # Still heading out at the edge, where the speed reading is
                # poorest: the sprint goes on.
                self._coast_seen_at = now
            elif measured and abs(trusted_vx) * pan_span < _SPRINT_PAN_RATE / 2.0:
                # Only a measured, clearly slower speed ends it: a moment's
                # sighting cannot say they stopped (virtual 10-25 P, seed 3:
                # re-seen for 0.3 s, then held 17 s behind them).
                self._coast_seen_at = -1e9
            # Calm hold. Live, a speaker standing near centre made the camera
            # reverse every ~2.4 s by tiny steps: gestures, a phone, a lectern
            # hiding more or less of the body all move the box centre more
            # than the centring band. Smooth the error, start correcting only
            # past a wider band, and settle again close to centre.
            calm_blend = 1.0 - math.exp(-elapsed / _CALM_TIME_CONSTANT)
            # Filter the subject, not the camera: the errors move by however
            # far the camera turned since the last reading, and a smoothed
            # error that had to catch up with that lagged a correction by the
            # filter's time constant, ran it past the target and back again.
            # Pan's error is from the analysed frame, tilt's (compensated)
            # from now.
            # (Only for a subject standing still on that axis: one moving
            # with the camera is not left behind by it.)
            reference = (pan_then, float(actual.tilt) if compensated_y else tilt_then)
            if self._calm_reference is None:
                # Start from the first reading, not from zero: the ramp up
                # from zero, then shifted by the correction's own motion,
                # read as an overshoot.
                self._calm_x, self._calm_y = x_error, y_error
            else:
                if abs(self._world_vx) < _WALK_THRESHOLD:
                    self._calm_x += (reference[0] - self._calm_reference[0]) / max(1.0, pan_span)
                if abs(self._world_vy) < _WALK_THRESHOLD:
                    self._calm_y += (self._calm_reference[1] - reference[1]) / max(1.0, tilt_span)
            self._calm_reference = reference
            self._calm_x += (x_error - self._calm_x) * calm_blend
            self._calm_y += (y_error - self._calm_y) * calm_blend
            # The smoothed subject speed builds up on a real walk while
            # gesture jitter averages out, so it releases the hold promptly.
            walking_now = max(
                abs(trusted_vx), abs(trusted_vy), abs(self._world_vx),
            ) > _WALKING_NOW_FACTOR * _WALK_THRESHOLD
            # A confirmed walk (consistent readings), for the zoom: raw speed
            # alone trips on box jitter and would keep the shot wide forever.
            walk_confirmed = max(abs(trusted_vx), abs(trusted_vy)) > 2.5 * _WALK_THRESHOLD
            self._settled_x = _calm_state(self._settled_x, self._calm_x, walking_now, _CALM_START_X, _CALM_STOP)
            # A head-top line from pose is steadier than a box centre, so a
            # head-placed shot settles closer to its headroom.
            self._settled_y = _calm_state(
                self._settled_y, self._calm_y, walking_now,
                _HEAD_CALM_START if live_extent is not None
                else max(_CALM_START_X, float(config.subject_center_deadband_y)),
                _CALM_STOP,
            )
            # Only small offsets are calmed; a subject well off centre, at an
            # edge or stepping down keeps the raw, urgent error.
            if not walking_now and abs(x_error) < _CALM_LIMIT:
                x_error = 0.0 if self._settled_x else self._calm_x
            # A group placed by its heads drifts up the frame while the lens
            # tightens on it; follow that continuously (smoothed) instead of
            # in calm-hold nudges.
            if abs(self._zoom_delta) >= _ZOOM_FOLLOW_SPEED:
                self._zoomed_at = now
            # ... and for a moment after, so the last of it is not left in
            # the calm band to be corrected later as a separate nudge.
            zooming_group = (
                (group_tracking or live_extent is not None)
                and now - self._zoomed_at < _ZOOM_FOLLOW_SECONDS
            )
            if zooming_group:
                y_error = self._calm_y
            elif not walking_now and abs(y_error) < _CALM_LIMIT:
                y_error = 0.0 if self._settled_y else self._calm_y
            lead_blend = 1.0 - math.exp(-elapsed / _LEAD_TIME_CONSTANT)
            self._lead_aim_x += (self._aim_x - self._lead_aim_x) * lead_blend
            self._lead_aim_y += (self._aim_y - self._lead_aim_y) * lead_blend
            target_x = _pursuit_axis(
                x_error, trusted_vx, self._aim_x,
                hold=_CENTER_TOLERANCE_X, lookahead=lookahead, lead=lookahead, in_flight=self._lead_aim_x,
            )
            # Head-placed framing holds the head near its line (a wide band
            # let it drift onto the urgent headroom rule and jump); while a
            # zoom moves it, follow outright.
            hold_y = float(config.subject_center_deadband_y)
            if live_extent is not None:
                hold_y = _HEAD_HOLD if not zooming_group else 0.005
                if not self._settled_y and not walking_now:
                    # A correction once started finishes at the line: held
                    # at the band's edge it stopped 0.035 short, and the
                    # next small drift started another.
                    hold_y = min(hold_y, _CORRECTION_HOLD)
            target_y = _pursuit_axis(
                y_error, trusted_vy, self._aim_y,
                hold=hold_y, lookahead=lookahead,
                lead=_STILL_LEAD if compensated_y else lookahead, in_flight=self._lead_aim_y,
            )
            # Near centre and nobody walking: a correction too slow to see
            # never finishes either -- it crawls at speed 1 for seconds.
            creep_x = not walking_now and abs(x_error) < 2.0 * _CENTER_TOLERANCE_X
            creep_y = not walking_now and abs(y_error) < 2.0 * hold_y
            if group_tracking or live_extent is not None:
                # A zoom-in scales the picture about its centre, so a head
                # held on its line drifts up at a rate the zoom sets. Tilt
                # with it rather than after it: correcting only once the
                # drift showed, the head sat at the top edge for 4 s of a
                # zoom-in (virtual 11-01 R, 143-148 s). Not on a zoom-out:
                # that moves the head toward the centre, which never cuts
                # it, and tilting for it in a packed group put the camera
                # on a neighbour (Sunday A, seed 5).
                # One person gets half of it: the whole drift tilted a
                # speaker in a packed group onto a neighbour in 5 of 10
                # Sunday A excerpts (2 of 10 before, and at half). A group
                # gets all of it: at half the tallest head still sat at the
                # top edge through a zoom-in (the user on virtual 11-01 R,
                # 146 s: "make sure during zoom, more accurate pan and tilt
                # is used").
                grow = self._magnification(now - _ZOOM_FEED_WINDOW, now, actual)
                rate = max(0.0, math.log(max(1e-6, grow)) / _ZOOM_FEED_WINDOW)
                share = _GROUP_ZOOM_FEED_SHARE if group_tracking else _ZOOM_FEED_SHARE
                target_y += min(0.0, live_bounds.y + moved_y - 0.5) * rate * share
            # Headroom is not a centring preference: a head at the top edge
            # (someone standing back up, a tall subject) is cut off however
            # small the centre error, so it bypasses the band -- and acts on
            # where a rising head will be by the time the camera responds.
            head_top = live_bounds.y + moved_y + min(0.0, self._world_vy - self._aim_y) * _COMMAND_DELAY
            if abs(live_bounds.y) <= _IMAGE_EDGE and live_bounds.y + live_bounds.height < 1.0 - _IMAGE_EDGE:
                # Cut off at the top, the head is above the frame by an
                # unknown amount, not at its edge: read as at the edge, the
                # push back was a third of the climb it chased (the user on
                # virtual 10_crowd_single, 118 s: "the speaker is being
                # cutoff"). As with a torso at a side edge, take it as well
                # out, less the ground the camera has covered since.
                head_top = min(head_top, -_TOP_CUT_HEAD + max(0.0, moved_y))
            if head_top < _HEADROOM_TRIGGER:
                target_y = min(
                    target_y,
                    min(0.0, self._world_vy) - _PURSUIT_GAIN * (_HEADROOM_TARGET - head_top),
                )
        else:
            # Recovery from the wide camera has only a motor-space target.
            # Panasonic pan rises when the aim moves left and tilt rises when
            # it moves down, so convert the motor error into picture terms.
            if now - self._present_at > _DROPOUT_KEEP_SECONDS:
                self._last_live_center = None
                self._last_live_edges = None
                self._last_observed_at = None
                self._calm_reference = None
                self._world_vx = 0.0
                self._world_vy = 0.0
            # else: a missed analysis or two is not a new person. Forgetting
            # their speed at every dropout, a sprinter detected every other
            # frame at the edge never read as moving (virtual 10-25 P,
            # seed 9).
            pan_error = desired.pan - actual.pan
            tilt_error = desired.tilt - actual.tilt
            target_x = (
                0.0 if abs(pan_error) <= int(config.pan_deadband_units)
                else -_RECOVERY_GAIN * pan_error / max(1.0, pan_span)
            )
            target_y = (
                0.0 if abs(tilt_error) <= int(config.tilt_deadband_units)
                else _RECOVERY_GAIN * tilt_error / max(1.0, tilt_span)
            )
            coast_x = self._coast_speed(now, pan_span)
            if coast_x is not None:
                # Just lost a sprinter: their own speed, unless the wide
                # camera already sees them further on.
                sprinting = True
                if target_x * coast_x <= 0.0 or abs(target_x) < abs(coast_x):
                    target_x = coast_x
            else:
                # The wide camera's estimate is coarse; full speed on it is
                # what whipped the live camera past people at telephoto.
                target_x = max(-_RECOVERY_MAX_SPEED, min(_RECOVERY_MAX_SPEED, target_x))
            target_y = max(-_RECOVERY_MAX_SPEED, min(_RECOVERY_MAX_SPEED, target_y))
        self._gain_x, self._last_target_x = _adapt_gain(self._gain_x, self._last_target_x, target_x, elapsed)
        self._gain_y, self._last_target_y = _adapt_gain(self._gain_y, self._last_target_y, target_y, elapsed)
        target_x *= self._gain_x
        target_y *= self._gain_y
        target_x = max(-_PURSUIT_MAX_PAN, min(_PURSUIT_MAX_PAN, target_x))
        target_y = max(-_PURSUIT_MAX_TILT, min(_PURSUIT_MAX_TILT, target_y))
        self._aim_x = _ramp(
            self._aim_x, target_x, elapsed, _SPRINT_ACCELERATION if sprinting else _PURSUIT_ACCELERATION,
        )
        if self._coast_seen_at == now and self._aim_x * self._coast_pan < 0:
            # Leaving the picture with the camera turning after them as fast
            # as this: they are at least that fast. The fitted speed trails a
            # sprint; coasting at it lost a preacher running at twice it
            # (virtual 10-25 P, seeds 13 and 15).
            self._coast_pan = math.copysign(max(abs(self._coast_pan), abs(self._aim_x) * pan_span), self._coast_pan)
        # The first tilt after arming eases in like any other; it used to
        # take the whole quarter second since arming as its acceleration
        # step, a lurch to 0.45 frames/s (virtual 10-25 P at arm).
        self._aim_y = _ramp(self._aim_y, target_y, min(elapsed, _FIRST_STEP) if self._first_step else elapsed)
        # Aim right is a positive AW pan offset; aim down is a negative tilt
        # one. Divide by the measured correction so the picture really moves
        # at the aim speed.
        gain_pan, gain_tilt = self._rate_gain
        self._pan_delta = speed_model.offset_for_picture_speed("pan", self._aim_x / gain_pan, zoom)
        self._tilt_delta = speed_model.offset_for_picture_speed("tilt", -self._aim_y / gain_tilt, zoom)
        if creep_x and abs(round(self._pan_delta)) < _MINIMUM_OFFSET:
            self._pan_delta = 0.0
        if creep_y and abs(round(self._tilt_delta)) < _MINIMUM_OFFSET:
            self._tilt_delta = 0.0
        # Report what the camera will actually do after integer rounding, so
        # the next lookup of the aim matches the picture that results.
        self._aim_x = gain_pan * speed_model.picture_speed("pan", round(self._pan_delta), zoom)
        self._aim_y = -gain_tilt * speed_model.picture_speed("tilt", round(self._tilt_delta), zoom)

        # A head at the top edge while the lens tightens is the tilt trailing
        # the zoom, not a person grown too tall: the edge-touching box asked
        # for a wider shot, the tightest-request window kept that for 2.5 s,
        # and the zoom-in stopped for 5 s (the user on virtual 11-01 R,
        # 147 s: "why did it stop zooming in just because it needed to pan
        # up?"). Keep going where it was going while the tilt catches up.
        # A group's top edge is its tallest member: pushing on through it
        # cost the Sunday group replays framing, so a group holds instead --
        # a hold is not remembered as a request, and the zoom-in resumes on
        # the tighter requests as soon as the heads are back down.
        if (
            live_bounds is not None
            and self._zoom_delta > 0
            and desired.zoom < actual.zoom
            and (live_extent or live_bounds).y <= _HEAD_CUT_EDGE
            and not walk_confirmed
            and not escaping
            and self._tight_request is not None
            and now - self._tight_request_at <= _HEAD_CUT_SECONDS
        ):
            desired = replace(
                desired, zoom=actual.zoom if group_tracking else round(self._tight_request),
            )
        elif live_bounds is not None and desired.zoom - actual.zoom > _HOLD_REQUEST_UNITS:
            self._tight_request, self._tight_request_at = float(desired.zoom), now
        # Calm zoom: the requested zoom follows box heights, which wobble;
        # live the lens was moving 64% of the time. Smooth the request, start
        # only when clearly off, and finish the move once started.
        blend = 1.0 - math.exp(-elapsed / _ZOOM_TIME_CONSTANT)
        if self._zoom_request is None:
            self._zoom_request = float(desired.zoom)
        # A request equal to the current zoom is a hold decision (a guard
        # waiting, a partial group), not a new target; averaging it in made
        # the target wander between two modes and the lens chase it.
        # Without a box the request is the wide camera's recovery estimate,
        # not a framing wish; it must not leak into the calm request.
        if abs(desired.zoom - actual.zoom) > _HOLD_REQUEST_UNITS and live_bounds is not None:
            self._zoom_request += (desired.zoom - self._zoom_request) * blend
        zoom_gap = self._zoom_request - actual.zoom
        # A lost person widens at once; a group only when the smoothed
        # request is clearly wider (a noisy box below the current zoom used
        # to trigger the fast group widening over and over).
        # Too tight is not a wobble: a box that fills the frame top to bottom
        # cannot show how much taller the person really is (Sunday 10-18,
        # run N: the calm path sat at full zoom for 12 s on someone 1.3
        # frames tall). Widen at once.
        # Smoothed, so one jittery box is not a reason to zoom. A box cut by
        # the frame under-reads how tall the person is; a waist-up shot runs
        # off the bottom too, so the clipped trigger sits above the framing
        # band (0.60-0.74), not at it.
        if live_bounds is None:
            self._overfull_height = None
        else:
            height_blend = 1.0 - math.exp(-elapsed / _OVERFULL_TIME_CONSTANT)
            previous_height = self._overfull_height
            self._overfull_height = (
                live_bounds.height if previous_height is None
                else previous_height + (live_bounds.height - previous_height) * height_blend
            )
        overfull = (
            live_bounds is not None
            and not group_tracking
            and desired.zoom < actual.zoom
            and (
                self._overfull_height >= _OVERFULL_HEIGHT
                or (
                    self._overfull_height >= _OVERFULL_CLIPPED_HEIGHT
                    and (
                        live_bounds.y <= _IMAGE_EDGE
                        or live_bounds.y + live_bounds.height >= 1.0 - _IMAGE_EDGE
                    )
                )
            )
        )
        if overfull:
            self._zoom_request = float(min(desired.zoom, self._zoom_request))
        # A lost person widens at once -- that is how the lock finds them
        # again -- but only so far: the recovery request can be the widest
        # setting, and a lock declining a crossing every other decision ran
        # the lens all the way out in the Sunday replays.
        # The bound is anchored where the dropout episode began; a lock
        # that claims the person one decision in three must not walk it.
        if live_bounds is None:
            if self._lost_anchor is None:
                self._lost_anchor = actual.zoom
            self._missing_at = now
        elif self._lost_anchor is not None and now - self._missing_at >= _LOST_ANCHOR_RELEASE:
            self._lost_anchor = None
        lost = live_bounds is None and actual.zoom > self._lost_anchor - _LOST_WIDEN_UNITS
        urgent_widen = (
            (lost and desired.zoom < actual.zoom)
            or (group_tracking and zoom_gap < -_ZOOM_START)
            or overfull
        )
        if self._zooming:
            self._zooming = abs(zoom_gap) > _ZOOM_STOP
        else:
            self._zooming = abs(zoom_gap) > _ZOOM_START
        calm_desired = replace(
            desired,
            zoom=round(self._zoom_request) if self._zooming else actual.zoom,
        )
        target_zoom = self._zoom_target(
            actual,
            desired if (lost and urgent_widen) or overfull else calm_desired,
            config, now, urgent_widen=urgent_widen,
        )
        if live_bounds is None and (target_zoom > 0 or not lost):
            # No box: never tighten, and past the lost-person bound hold.
            target_zoom = 0.0
        # Limbs near an edge: widen just enough to give them room, and stay
        # at most that tight while they are out and ROOM_HOLD after.
        if room_scale > 1.02:
            room_zoom = _zoom_for_scale(actual.zoom, room_scale)
            if self._room_ceiling is None or now >= self._room_until:
                self._room_ceiling = room_zoom
            else:
                self._room_ceiling = min(self._room_ceiling, room_zoom)
            self._room_until = now + _ROOM_HOLD_SECONDS
            gap = actual.zoom - room_zoom
            if gap > int(config.zoom_deadband_units):
                ramp = min(1.0, gap / 300.0)
                target_zoom = min(
                    target_zoom,
                    -(2.0 + ramp * (float(config.continuous_zoom_max_speed) - 2.0)),
                )
        elif now >= self._room_until:
            self._room_ceiling = None
        if escaping:
            if self._escape_floor is None or now - self._escaped_at > 3.0:
                # Bound an escape episode to about 1.5x the field of view it
                # started from, however many times it re-triggers.
                self._escape_floor = actual.zoom - _ESCAPE_ZOOM_UNITS
                self._escape_start_zoom = actual.zoom
                # That zoom was too tight for how this person moves: do not
                # tighten back to it until they have been calm a while. A
                # group that split and regrouped is a different story; it
                # returns to its tight two-shot.
                if not group_tracking:
                    ceiling = actual.zoom - _ZOOM_CEILING_MARGIN
                    self._zoom_ceiling = (
                        ceiling if self._zoom_ceiling is None else min(self._zoom_ceiling, ceiling)
                    )
            if sprinting:
                # About 2x the field of view: the half second the camera
                # trails a sprinter by is most of a tight frame.
                self._escape_floor = min(self._escape_floor, self._escape_start_zoom - _SPRINT_ZOOM_UNITS)
                self._escape_sprint_until = now + 0.4
                self._sprint_widened_at = now
            self._escape_until = now + 0.4
            self._escaped_at = now
        if group_tracking:
            self._zoom_ceiling = None
        walking = max(abs(self._world_vx), abs(self._world_vy)) > 2.5 * _WALK_THRESHOLD
        # Restless: walking, escaping, or gone for more than a moment. A box
        # missing every few decisions (a small, wide-shot person) is not;
        # counting it kept the lens at its widest for nearly a minute.
        if live_bounds is not None:
            self._present_at = now
        if walk_confirmed or escaping or now - self._present_at > _ABSENT_RESTLESS_SECONDS:
            self._restless_at = now
        settle = _GROUP_ZOOM_IN_SETTLE_SECONDS if group_tracking else _ZOOM_IN_SETTLE_SECONDS
        if self._zoom_ceiling is not None and now - self._restless_at >= settle:
            self._zoom_ceiling += _ZOOM_CEILING_RELAX * elapsed
        # Vision's box flips between a tall and a short reading of the same
        # person; tighten only as far as the tallest recent box allows (the
        # lowest recent request), never on the average.
        # Without a box the request is the recovery estimate, not a framing
        # wish (one such request held a podium shot wide for 2.5 s); nor is
        # a hold.
        if abs(desired.zoom - actual.zoom) > _HOLD_REQUEST_UNITS and live_bounds is not None:
            self._zoom_requests.append((now, desired.zoom))
        self._zoom_requests = [
            item for item in self._zoom_requests if item[0] >= now - _ZOOM_IN_WINDOW_SECONDS
        ]
        # ... and stop a little short: the last few dozen units at minimum
        # speed are not visible as framing, only as a lens that never stops.
        tighten_limit = min(
            [zoom for _, zoom in self._zoom_requests] or [desired.zoom]
        ) - int(config.zoom_deadband_units) - _ZOOM_IN_FINISH
        if self._zoom_ceiling is not None:
            tighten_limit = min(tighten_limit, self._zoom_ceiling)
        if self._room_ceiling is not None:
            tighten_limit = min(tighten_limit, self._room_ceiling)
        if now < self._escape_until and (
            self._escape_floor is None or actual.zoom > self._escape_floor
        ):
            urgent_widen = True
            target_zoom = -float(
                max(config.group_zoom_out_max_speed, _SPRINT_ZOOM_SPEED)
                if now < self._escape_sprint_until
                else config.group_zoom_out_max_speed
            )
            # Someone is about to leave the shot: start widening at once.
            self._zoom_delta = min(self._zoom_delta, target_zoom)
        elif target_zoom > 0 and live_bounds is not None and (
            (live_extent or live_bounds).x < _TIGHTEN_EDGE_MARGIN
            or (live_extent or live_bounds).x + (live_extent or live_bounds).width
            > 1.0 - _TIGHTEN_EDGE_MARGIN
        ):
            # Tightening into the side edges is the zoom hunt seen live with a
            # pair: fill to the edge, touch it, widen, tighten again.
            target_zoom = 0.0
        elif target_zoom > 0 and (
            now - self._restless_at < settle
            or actual.zoom >= tighten_limit - (_ZOOM_IN_RESUME if self._zoom_in_resting else 0.0)
        ):
            # Tightening on someone mid-stride (or just after) is what walks
            # them out of shot; past the post-escape ceiling, or past what
            # even the tallest recent box allows, do not tighten at all. Once
            # a zoom-in has come to rest, only a clearly tighter target
            # restarts it, not a few units that read as a separate nudge.
            target_zoom = 0.0
            self._zoom_in_resting = True
        elif target_zoom > 0:
            # Tighten slowly near the end: a creeping finish reads as
            # deliberate, a quick one at telephoto as the lens breathing.
            # A long way short (a preacher arriving at the lectern in a
            # walking shot) closes at full speed first: at the creep the
            # podium shot took ~15 s to arrive (virtual 10-25 P, 58-73 s).
            # The last stretch keeps the creep: arriving fast overshot and
            # pumped back out (Sunday L).
            if group_tracking:
                # A group tightens the way it widens (the user, 2026-11-01:
                # "similar logic for the zoom out and zoom in"): the same
                # ramp to the same top speed, easing to the slowest speed at
                # the end, since overshooting in crops someone. At the creep
                # a regathered pair took 25 s to reach a two-shot (virtual
                # 11-01 R, 141-166 s).
                ratio = min(1.0, max(0.0, (tighten_limit - actual.zoom) / _GROUP_ZOOM_RAMP))
                top = float(config.group_zoom_out_max_speed)
                target_zoom = _GROUP_TIGHTEN_FINISH + ratio * (top - _GROUP_TIGHTEN_FINISH)
            else:
                far = min(
                    1.0, max(0.0, (tighten_limit - actual.zoom - _ZOOM_IN_CREEP_GAP) / _ZOOM_IN_FAST_GAP),
                )
                target_zoom = min(
                    target_zoom,
                    _ZOOM_IN_MAXIMUM_SPEED
                    + far * max(0.0, self._tighten_speed(config, now) - _ZOOM_IN_MAXIMUM_SPEED),
                )
            self._zoom_in_resting = False
        maximum_change = float(config.continuous_speed_slew_per_second) * elapsed
        widening = urgent_widen and (target_zoom < 0 or self._zoom_delta < 0)
        if widening and target_zoom == 0:
            self._zoom_delta = 0.0
        elif self._zoom_delta < -float(config.group_zoom_out_max_speed) and target_zoom >= 0:
            # A sprint's widening, faster than any escape, stops as soon as
            # nothing asks for it: eased out at the framing rate it ran on
            # for seconds, taking its 2x widening from zoom 3600 to 1800
            # (virtual 10-25 P, seed 2, 76 s). An ordinary escape keeps its
            # ease-out, which is what finds people again (Sunday Q).
            self._zoom_delta = 0.0
        else:
            group_tightening = group_tracking and target_zoom > 0
            self._zoom_delta = _slew(
                self._zoom_delta,
                target_zoom,
                max(1.0, maximum_change * (1.5 if widening or group_tightening else 0.55)),
            )
        if live_bounds is None and not lost and self._zoom_delta < 0:
            # Reached the lost-person bound: stop there.
            self._zoom_delta = 0.0
        self.motion_active = bool(
            live_bounds is None
            or escaping
            or now < self._escape_until
            or max(abs(self._aim_x), abs(self._aim_y)) > 0.02
            or abs(self._zoom_delta) >= 1.0
            or max(abs(self._world_vx), abs(self._world_vy)) > _WALK_THRESHOLD
            or abs(live_bounds.center[0] - 0.5) > 0.25
        )
        return PtzVelocityCommand(
            pan=_aw_speed(self._pan_delta),
            tilt=_aw_speed(self._tilt_delta),
            zoom=_aw_speed(self._zoom_delta),
        )

    def _trusted_vy(self) -> float:
        # Vertically, people stand, sit, or step down (its own rule in
        # `_pursue`); box jitter is what moves the most. A vertical move
        # counts only after four consistent readings.
        return self._world_vy * min(1.0, max(0.0, abs(self._streak_y) - 2.0) / 2.0)

    def _coast_speed(self, now: float, pan_span: float) -> float | None:
        """Picture speed (+x right) to keep after a sprinter just lost."""

        unseen = now - self._coast_seen_at
        if unseen > _COAST_SECONDS or not self._coast_pan:
            return None
        # A sprint ends, and unseen there is no telling when: at full speed
        # throughout, the camera ran 2,700 units past a preacher who had
        # stopped while the lock was still confirming him (virtual 10-25 P,
        # seed 0, 143 s).
        fade = 1.0 - max(0.0, unseen - _COAST_FULL_SECONDS) / (_COAST_SECONDS - _COAST_FULL_SECONDS)
        return -self._coast_pan * fade / max(1.0, pan_span)

    def coast(
        self, *, actual: PtzMotorPose, config: Any, now: float,
        frame_spans: tuple[float, float] | None = None,
    ) -> PtzVelocityCommand | None:
        """Keep turning after a sprinter who just left the picture, widening.

        None once there is nothing to coast on; the caller then holds.
        Stopping where they left was a stop a frame-width behind them, with
        the wide camera's identity the only way back (virtual 10-25 P: lost
        for 3-20 s at 141 s; the operator's camera kept them in shot).
        """

        zoom = actual.zoom
        pan_span = frame_spans[0] if frame_spans else speed_model.frame_units("pan", zoom)
        target_x = self._coast_speed(now, pan_span)
        if target_x is None:
            return None
        elapsed = (
            _FIRST_STEP if self._last_update is None
            else max(0.04, min(0.50, now - self._last_update))
        )
        self._last_update = now
        self._aim_x = _ramp(self._aim_x, target_x, elapsed, _SPRINT_ACCELERATION)
        self._aim_y = _ramp(self._aim_y, 0.0, elapsed)
        gain_pan, gain_tilt = self._rate_gain
        self._pan_delta = speed_model.offset_for_picture_speed("pan", self._aim_x / gain_pan, zoom)
        self._tilt_delta = speed_model.offset_for_picture_speed("tilt", -self._aim_y / gain_tilt, zoom)
        floor = self._escape_floor if self._escape_floor is not None else zoom - _SPRINT_ZOOM_UNITS
        target_zoom = -float(_SPRINT_ZOOM_SPEED) if zoom > floor else 0.0
        self._zoom_delta = _slew(
            self._zoom_delta, target_zoom,
            max(1.0, float(config.continuous_speed_slew_per_second) * elapsed * 1.5),
        )
        self.motion_active = True
        return PtzVelocityCommand(
            pan=_aw_speed(self._pan_delta),
            tilt=_aw_speed(self._tilt_delta),
            zoom=_aw_speed(self._zoom_delta),
        )

    def _magnification(self, start: float, end: float, actual: PtzMotorPose) -> float:
        """How much the picture grew between two moments (zoom only)."""

        def zoom_at(moment: float) -> float:
            history = self._zoom_history
            if not history or moment >= history[-1][0]:
                return float(actual.zoom)
            if moment <= history[0][0]:
                return history[0][1]
            for (t0, z0), (t1, z1) in zip(history, history[1:]):
                if t0 <= moment <= t1:
                    return z0 + (z1 - z0) * (moment - t0) / max(1e-6, t1 - t0)
            return float(actual.zoom)

        before = speed_model.frame_units("tilt", zoom_at(start))
        after = speed_model.frame_units("tilt", zoom_at(end))
        return before / max(1e-6, after)

    def _pose_at(self, moment: float, actual: PtzMotorPose) -> tuple[float, float]:
        history = self._pose_history
        if not history or moment >= history[-1][0]:
            return float(actual.pan), float(actual.tilt)
        if moment <= history[0][0]:
            return history[0][1], history[0][2]
        for (t0, p0, q0), (t1, p1, q1) in zip(history, history[1:]):
            if t0 <= moment <= t1:
                fraction = (moment - t0) / max(1e-6, t1 - t0)
                return p0 + (p1 - p0) * fraction, q0 + (q1 - q0) * fraction
        return float(actual.pan), float(actual.tilt)

    def _camera_motion(
        self, start: float, end: float, pan_span: float, tilt_span: float,
    ) -> tuple[float, float]:
        """Measured aim speed (picture units/s, +x right, +y down) over a window."""

        def pose_at(moment: float) -> tuple[float, float]:
            history = self._pose_history
            if moment <= history[0][0]:
                return history[0][1], history[0][2]
            for (t0, p0, q0), (t1, p1, q1) in zip(history, history[1:]):
                if t0 <= moment <= t1:
                    fraction = (moment - t0) / max(1e-6, t1 - t0)
                    return p0 + (p1 - p0) * fraction, q0 + (q1 - q0) * fraction
            return history[-1][1], history[-1][2]

        span = max(1e-3, end - start)
        pan0, tilt0 = pose_at(start)
        pan1, tilt1 = pose_at(end)
        # Aiming right lowers Panasonic pan; aiming down raises tilt.
        return (
            -(pan1 - pan0) / span / max(1.0, pan_span),
            (tilt1 - tilt0) / span / max(1.0, tilt_span),
        )

    def _calibrate_rates(self, now: float, pan_span: float, tilt_span: float) -> None:
        """Learn real / commanded picture speed from the reported position.

        Every ~0.2 s, the distance the picture really moved over the last
        0.4 s is paired with the distance the commands (shifted by the motor
        and position-report delay) said it would move, and the ratio is a
        running least-squares fit through the origin. Short windows count
        every correction, including the quick back-and-forth of a limit
        cycle -- exactly when the error matters -- and the fit averages out
        the camera reporting its position only a few times a second.
        """

        if now - self._rate_checked_at < _RATE_WINDOW / 2.0:
            return
        history = self._pose_history
        start = now - _RATE_WINDOW
        if not history or history[0][0] > start or not self._aim_history:
            return
        if self._aim_history[0][0] > start - _RATE_DELAY:
            return
        self._rate_checked_at = now
        measured = self._camera_motion(start, now, pan_span, tilt_span)
        steps = 8
        aims = [
            self._aim_at(start - _RATE_DELAY + _RATE_WINDOW * (k + 0.5) / steps)
            for k in range(steps)
        ]
        for axis in (0, 1):
            values = [aim[axis] for aim in aims]
            commanded = sum(values) * _RATE_WINDOW / steps
            # Only a one-way command says anything about the rate; a window
            # that reversed mixes two motions the motor delay smears
            # together. (Commands that are still ramping read slightly slow,
            # which errs on the safe side.)
            if abs(commanded) < _RATE_MINIMUM_TRAVEL or any(
                value * commanded < 0.0 and abs(value) > _RATE_NEUTRAL for value in values
            ):
                continue
            moved = measured[axis] * _RATE_WINDOW
            fit = self._rate_fit[axis]
            fit[0] = fit[0] * _RATE_MEMORY + moved * commanded
            fit[1] = fit[1] * _RATE_MEMORY + commanded * commanded
            ratio = fit[0] / max(1e-9, fit[1])
            # The fit is relative to commands already divided by the gain.
            if fit[1] >= _RATE_EVIDENCE:
                gain = self._rate_gain[axis] * ratio
                self._rate_gain[axis] = max(_RATE_MINIMUM, min(_RATE_MAXIMUM, gain))
                fit[0] = fit[1] = 0.0

    def _mean_aim(self, start: float, end: float) -> tuple[float, float]:
        samples = [self._aim_at(start + (end - start) * k / 4.0) for k in range(5)]
        return (
            sum(item[0] for item in samples) / len(samples),
            sum(item[1] for item in samples) / len(samples),
        )

    def _aim_at(self, moment: float) -> tuple[float, float]:
        for stamp, aim_x, aim_y in reversed(self._aim_history):
            if stamp <= moment:
                return aim_x, aim_y
        if self._aim_history:
            return self._aim_history[0][1], self._aim_history[0][2]
        return 0.0, 0.0

    def _zoom_target(
        self,
        actual: PtzMotorPose,
        desired: PtzMotorPose,
        config: Any,
        now: float,
        *,
        urgent_widen: bool = False,
    ) -> float:
        error = desired.zoom - actual.zoom
        deadband = int(config.zoom_deadband_units)
        direction = 0 if abs(error) <= deadband else (1 if error > 0 else -1)
        if direction != self._zoom_direction:
            self._zoom_direction = direction
            self._zoom_direction_since = now
            if not (urgent_widen and direction < 0):
                return 0.0
        if direction == 0:
            return 0.0
        if (
            not urgent_widen
            and now - self._zoom_direction_since < float(config.continuous_zoom_dwell_seconds)
        ):
            return 0.0
        if urgent_widen:
            ratio = min(1.0, max(0.0, (abs(error) - deadband) / 300.0))
            maximum = float(config.group_zoom_out_max_speed)
            minimum = min(6.0, maximum)
            return -(minimum + ratio * (maximum - minimum))
        ratio = min(1.0, max(0.0, (abs(error) - deadband) / 500.0))
        fastest = self._tighten_speed(config, now) if direction > 0 else float(config.continuous_zoom_max_speed)
        magnitude = 2.0 + ratio * (fastest - 2.0)
        return math.copysign(magnitude, direction)

    def _tighten_speed(self, config: Any, now: float) -> float:
        """Top zoom-in speed: faster on the way back from a sprint's widening."""

        fastest = float(config.continuous_zoom_max_speed)
        if now - self._sprint_widened_at < _SPRINT_RETURN_SECONDS:
            fastest = max(fastest, float(_SPRINT_RETURN_SPEED))
        return fastest


def _pursuit_axis(
    error: float, world_speed: float, aim: float, *, hold: float, lookahead: float,
    lead: float | None = None, in_flight: float | None = None,
) -> float:
    """Aim speed for one axis: the subject's own speed plus a centring term.

    ``lead`` is how far the camera's present motion still carries the
    picture before this command takes over: the frame's age plus the command
    delay for an error read from the frame, less for one already moved to
    the present.
    """

    walking = _smoothstep((abs(world_speed) - _WALK_THRESHOLD) / _WALK_THRESHOLD)
    lead = lookahead if lead is None else lead
    in_flight = aim if in_flight is None else in_flight
    # Where the subject will be once this command takes effect: a walker's
    # own motion, and for anyone the camera's own (a still subject's
    # correction otherwise overshot by the distance still in flight).
    still = error - in_flight * lead
    if still * error < 0.0:
        # Enough already in flight: stop, do not reverse against it.
        still = 0.0
    predicted = (error + (world_speed - aim) * lookahead) * walking + still * (1.0 - walking)
    # The band is for a subject standing still; a walker held at its edge
    # trailed 0.12-0.15 of the frame behind centre (virtual 10-25 P), and
    # while the camera is already moving a correction is not seen as one.
    hold = hold + (_WALK_HOLD - hold) * walking if hold > _WALK_HOLD else hold
    # Nothing inside the hold band (a still, centred subject never creeps);
    # full authority by twice the band.
    centring = _PURSUIT_GAIN * predicted * _smoothstep((abs(predicted) - hold) / hold)
    return world_speed * walking + centring


def _calm_state(settled: bool, error: float, walking: bool, start: float, stop: float) -> bool:
    if walking:
        return False
    if settled:
        return abs(error) < start
    return abs(error) < stop


def _track_slope(track: list[tuple[float, float, float]]) -> tuple[float, float] | None:
    """Least-squares speed (x, y) of a (time, x, y) track, once it is long enough."""

    if len(track) < 3 or track[-1][0] - track[0][0] < _SPEED_MINIMUM_SPAN:
        return None
    count = len(track)
    mean_t = sum(item[0] for item in track) / count
    spread = sum((item[0] - mean_t) ** 2 for item in track)
    if spread <= 1e-9:
        return None
    mean_x = sum(item[1] for item in track) / count
    mean_y = sum(item[2] for item in track) / count
    slope_x = sum((item[0] - mean_t) * (item[1] - mean_x) for item in track) / spread
    slope_y = sum((item[0] - mean_t) * (item[2] - mean_y) for item in track) / spread
    return (
        max(-_MAXIMUM_SUBJECT_SPEED, min(_MAXIMUM_SUBJECT_SPEED, slope_x)),
        max(-_MAXIMUM_SUBJECT_SPEED, min(_MAXIMUM_SUBJECT_SPEED, slope_y)),
    )


def _motion_streak(streak: int, speed: float) -> int:
    """Signed count of consecutive readings moving the same way."""

    if abs(speed) <= _WALK_THRESHOLD:
        return 0
    direction = 1 if speed > 0 else -1
    if streak * direction > 0:
        return streak + direction
    return direction


def _adapt_gain(gain: float, previous: float, target: float, elapsed: float) -> tuple[float, float]:
    """Halve-ish the gain on a meaningful command reversal; recover over ~6 s."""

    if previous * target < 0.0 and min(abs(previous), abs(target)) > _OSCILLATION_SPEED:
        gain = max(_MINIMUM_GAIN, gain * 0.6)
    else:
        gain = min(1.0, gain + elapsed / 6.0)
    return gain, target


def _ramp(current: float, target: float, elapsed: float, acceleration: float = _PURSUIT_ACCELERATION) -> float:
    """Accelerate gently, but brake and reverse promptly."""

    slowing = current * target < 0 or abs(target) < abs(current)
    step = (_PURSUIT_BRAKING if slowing else acceleration) * elapsed
    if abs(target - current) <= step:
        return target
    return current + math.copysign(step, target - current)


def _smoothstep(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3.0 - 2.0 * value)


def _catch_up_urgency(error: float) -> float:
    return _smoothstep((abs(error) - .16) / .16)


def _catch_up_target(target: float, urgency: float, configured: float, ceiling: float) -> float:
    if target == 0:
        return 0.0
    return math.copysign(min(49.0, abs(target) + urgency * max(0.0, ceiling - configured)), target)


def _ease_axis(
    current: float, target: float, elapsed: float,
    *, small_correction_error: float | None,
) -> float:
    blend = 1.0 - math.exp(-elapsed / 0.4)
    if current * target >= 0.0 and abs(target) < abs(current):
        return current + (target - current) * blend
    # A reversal must brake promptly instead of prolonging motion away from
    # the subject. Emergency/manual stops use halt(), bypassing easing entirely.
    if current * target < 0.0 or small_correction_error is None:
        return target
    blend += (1.0 - blend) * _smoothstep((abs(small_correction_error) - 0.14) / 0.12)
    return current + (target - current) * blend


def _eased_image_axis_target(error: float, deadband: float, maximum: float) -> float:
    # Remove the old jump from stopped to speed 2 at the deadband boundary.
    return _image_axis_target(error, deadband, maximum) * _smoothstep(
        (abs(error) - deadband) / 0.08
    )


def _image_axis_target(error: float, deadband: float, maximum: float) -> float:
    magnitude = abs(error)
    if magnitude <= deadband:
        return 0.0
    normalized = min(1.0, (magnitude - deadband) / max(0.05, 0.32 - deadband))
    speed = 2.0 + normalized * max(0.0, maximum - 2.0)
    return math.copysign(speed, error)


def _predicted_error(error: float, velocity: float, lookahead: float) -> float:
    predicted = error + velocity * lookahead
    # Prediction should accelerate pursuit, not reverse the motor while the
    # subject remains on the same side of center. A genuine direction change
    # is acted on as soon as the observed/filtered error crosses center.
    if abs(error) > 1e-6 and predicted * error < 0:
        return 0.0
    return max(-0.50, min(0.50, predicted))


def _motor_axis_target(
    error: int,
    deadband: int,
    full_speed_error: float,
    maximum: float,
) -> float:
    magnitude = abs(int(error))
    if magnitude <= deadband:
        return 0.0
    normalized = min(1.0, (magnitude - deadband) / max(1.0, full_speed_error))
    speed = 2.0 + normalized * max(0.0, maximum - 2.0)
    return math.copysign(speed, error)


def _slew(current: float, target: float, maximum_change: float) -> float:
    if target > current:
        return min(target, current + maximum_change)
    return max(target, current - maximum_change)


def _aw_speed(delta: float) -> int:
    selected = int(round(delta))
    if selected == 0:
        return 50
    return max(1, min(99, 50 + selected))


def _reach(center: float, body: NormalizedRect, extent: NormalizedRect) -> tuple[float, float, float]:
    """How far the limbs reach above the head and beyond the torso centre."""
    # A full box touching the frame edge is cut there: the hand reaches
    # further than it shows, so claim a margin more until it is back inside.
    return (
        max(0.0, body.y - extent.y) + (_CLIPPED_REACH if extent.y <= _IMAGE_EDGE else 0.0),
        max(0.0, center - extent.x) + (_CLIPPED_REACH if extent.x <= _IMAGE_EDGE else 0.0),
        max(0.0, extent.x + extent.width - center)
        + (_CLIPPED_REACH if extent.x + extent.width >= 1.0 - _IMAGE_EDGE else 0.0),
    )


def _limb_room(reach: tuple[float, float, float]) -> tuple[float, float, float]:
    """(x target, head line, zoom-out factor) leaving the limbs room.

    Worked in body terms -- how far the hands reach beyond the body box --
    so the recomposition does not fade as the camera moves (which would
    oscillate). Up to COMPOSE_LIMIT of the frame comes from pan or tilt;
    the rest is a zoom-out factor (>= 1) that shrinks the reach to fit.
    """

    reach_up, reach_left, reach_right = reach
    # Vertical: the hand must stay ROOM_EDGE below the top.
    head_line = min(_HEADROOM + _COMPOSE_LIMIT, max(_HEADROOM, _ROOM_EDGE + reach_up))
    factors = [1.0]
    if reach_up > head_line - _ROOM_EDGE:
        factors.append(reach_up / max(1e-3, head_line - _ROOM_EDGE))
    # Horizontal: shift away from the reaching side, at most COMPOSE_LIMIT.
    low = _ROOM_EDGE + reach_left
    high = 1.0 - _ROOM_EDGE - reach_right
    target = 0.50 if low <= 0.50 <= high else (low if 0.50 < low else high)
    if low <= high:
        target = min(high, max(low, target))
    target = min(0.50 + _COMPOSE_LIMIT, max(0.50 - _COMPOSE_LIMIT, target))
    if reach_left > target - _ROOM_EDGE:
        factors.append(reach_left / max(1e-3, target - _ROOM_EDGE))
    if reach_right > 1.0 - _ROOM_EDGE - target:
        factors.append(reach_right / max(1e-3, 1.0 - _ROOM_EDGE - target))
    return target, head_line, max(factors)


def _zoom_for_scale(zoom: int, scale: float) -> float:
    """The zoom whose field of view is ``scale`` times wider than ``zoom``'s."""

    wanted = speed_model.frame_units("tilt", zoom) * scale
    candidate = float(zoom)
    while candidate > _WIDEST_ZOOM and speed_model.frame_units("tilt", candidate) < wanted:
        candidate -= 5.0
    return max(float(_WIDEST_ZOOM), candidate)


_WIDEST_ZOOM = 1365


def _quantile(values: list[float], q: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]
