from __future__ import annotations

import math
from dataclasses import dataclass, replace
from enum import StrEnum
from time import monotonic

from production_hub.video.models import VideoSourceKey


class TrackingState(StrEnum):
    DISABLED = "disabled"
    IDLE = "idle"
    WAITING = "waiting"
    ANALYZING = "analyzing"
    RUNNING = "running"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class NormalizedRect:
    """Top-left-origin rectangle whose values are normalized to the video frame."""

    x: float
    y: float
    width: float
    height: float

    def clamped(self) -> NormalizedRect:
        left = max(0.0, min(1.0, float(self.x)))
        top = max(0.0, min(1.0, float(self.y)))
        right = max(left, min(1.0, float(self.x + self.width)))
        bottom = max(top, min(1.0, float(self.y + self.height)))
        return NormalizedRect(left, top, right - left, bottom - top)

    @property
    def area(self) -> float:
        return max(0.0, self.width) * max(0.0, self.height)

    @property
    def center(self) -> tuple[float, float]:
        return self.x + self.width / 2.0, self.y + self.height / 2.0

    def contains(self, x: float, y: float) -> bool:
        return self.x <= x <= self.x + self.width and self.y <= y <= self.y + self.height

    def intersection_over_union(self, other: NormalizedRect) -> float:
        left = max(self.x, other.x)
        top = max(self.y, other.y)
        right = min(self.x + self.width, other.x + other.width)
        bottom = min(self.y + self.height, other.y + other.height)
        intersection = max(0.0, right - left) * max(0.0, bottom - top)
        union = self.area + other.area - intersection
        return intersection / union if union > 0 else 0.0

    def center_distance(self, other: NormalizedRect) -> float:
        own_x, own_y = self.center
        other_x, other_y = other.center
        return math.hypot(own_x - other_x, own_y - other_y)


_BODY_FIELDS = (
    "head_x", "head_y", "head_top", "shoulder_x", "shoulder_y", "hip_x", "hip_y", "ankle_x", "ankle_y",
)


@dataclass(frozen=True, slots=True)
class BodyAnchors:
    """Where the person is, as opposed to where their limbs reach.

    Image-normalized, top-left origin, from body-pose joints. The full box
    (``bounds``) includes raised hands and outstretched arms and is for
    framing room and zoom; these anchors are for pan and tilt. Any field can
    be missing (a lectern hides the hips, a turned head hides the face);
    ``estimated`` names the fields filled in from the person's recent
    proportions rather than seen in this frame.
    """

    head_x: float | None = None
    head_y: float | None = None
    head_top: float | None = None
    shoulder_x: float | None = None
    shoulder_y: float | None = None
    hip_x: float | None = None
    hip_y: float | None = None
    # Vision's foot joints are the ankles.
    ankle_x: float | None = None
    ankle_y: float | None = None
    estimated: frozenset[str] = frozenset()

    @property
    def torso_x(self) -> float | None:
        """Horizontal centre of the torso: shoulders and hips, whichever exist."""

        values = [value for value in (self.shoulder_x, self.hip_x) if value is not None]
        if values:
            return sum(values) / len(values)
        return self.head_x

    @property
    def observed(self) -> bool:
        return any(
            getattr(self, name) is not None and name not in self.estimated
            for name in _BODY_FIELDS
        )

    def mapped(self, scale_x: float, offset_x: float, scale_y: float, offset_y: float) -> "BodyAnchors":
        """The same anchors after an axis-aligned image transform."""

        def x(value: float | None) -> float | None:
            return None if value is None else value * scale_x + offset_x

        def y(value: float | None) -> float | None:
            return None if value is None else value * scale_y + offset_y

        return BodyAnchors(
            x(self.head_x), y(self.head_y), y(self.head_top),
            x(self.shoulder_x), y(self.shoulder_y), x(self.hip_x), y(self.hip_y),
            x(self.ankle_x), y(self.ankle_y),
            self.estimated,
        )

    def between(self, old: "NormalizedRect", new: "NormalizedRect") -> "BodyAnchors":
        """Follow the transform that took box ``old`` to box ``new``."""

        scale_x = new.width / old.width if old.width > 1e-9 else 1.0
        scale_y = new.height / old.height if old.height > 1e-9 else 1.0
        return self.mapped(scale_x, new.x - old.x * scale_x, scale_y, new.y - old.y * scale_y)


@dataclass(frozen=True, slots=True)
class PersonCandidate:
    bounds: NormalizedRect
    confidence: float
    body: BodyAnchors | None = None
    # Clothing-colour signature (see tracking/appearance.py); () when unknown.
    appearance: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class TrackedSubject:
    track_id: int
    bounds: NormalizedRect
    confidence: float
    selected: bool
    age_frames: int
    last_seen_monotonic: float
    body: BodyAnchors | None = None
    # When ``bounds`` has been narrowed to the body (Dev), the original box
    # with limbs and raised hands, for framing room.
    extent: NormalizedRect | None = None
    appearance: tuple[float, ...] = ()


@dataclass(frozen=True, slots=True)
class SubjectReferenceTarget:
    """A cross-camera subject expressed in calibrated reference coordinates."""

    lock_id: int
    bounds: NormalizedRect
    confidence: float
    source: str
    # Walking speed across the reference image (reference widths/s), measured
    # from raw observations; 0 when unknown.
    velocity_x: float = 0.0
    # The latest raw (unsmoothed) observation behind this target: its centre x
    # and when it was seen. Lets motion control react to a walker without the
    # lag of the identity lock's smoothing.
    observed_x: float | None = None
    observed_at: float = 0.0
    # Top edge (head) of that observation: a box that changes shape with a
    # gesture moves its centre, not the head.
    observed_top: float | None = None
    observed_bottom: float | None = None


@dataclass(slots=True)
class TrackingSnapshot:
    source: VideoSourceKey
    state: TrackingState = TrackingState.DISABLED
    message: str = "Person detection is disabled"
    backend: str = "Apple Vision"
    subjects: tuple[TrackedSubject, ...] = ()
    analyzed_sequence: int = 0
    analyzed_frames: int = 0
    analysis_fps: float = 0.0
    inference_ms: float = 0.0
    raw_candidates: int = 0
    suppressed_candidates: int = 0
    active_region_names: tuple[str, ...] = ()
    last_analysis_monotonic: float = 0.0
    frame_captured_monotonic: float = 0.0
    last_error: str = ""

    @property
    def analysis_age_seconds(self) -> float | None:
        if self.last_analysis_monotonic <= 0:
            return None
        return max(0.0, monotonic() - self.last_analysis_monotonic)

    @property
    def selected_count(self) -> int:
        return sum(subject.selected for subject in self.subjects)

    def copy(self) -> TrackingSnapshot:
        return replace(
            self,
            subjects=tuple(self.subjects),
            active_region_names=tuple(self.active_region_names),
        )


# Frame aspect of the PTZ camera (16:9): converts a vertical image distance
# into the matching horizontal one.
_ASPECT = 16.0 / 9.0


# Head top to hips is about half a standing person's height.
_FEET_FROM_HIPS = 1.95
_SOLE_BELOW_ANKLE = 0.06


def body_box(
    bounds: NormalizedRect, body: BodyAnchors | None, *, podium: bool = False,
    full_width: bool = True,
) -> NormalizedRect | None:
    """The person sized for framing: head top to feet, as wide as the full
    box (side room includes the arms). None when pose cannot place them.
    Pan follows the torso (``BodyAnchors.torso_x``), not this box's centre.

    Off the podium the feet are the ankles when the pose sees them, else
    head top to hips, doubled: Vision's box flips between upper-body and
    full-body readings and made the zoom request jump 2x. At a podium or stand the visible bottom (the
    lectern) is the frame's bottom, as the preacher view has always been.

    Pan, tilt and zoom size follow this box; the full box only sets the
    room the limbs need (user design, 2026-10-25).
    """

    if body is None or body.head_top is None or body.torso_x is None:
        return None
    if body.shoulder_y is not None and body.shoulder_y > body.head_top:
        unit = body.shoulder_y - body.head_top
    elif body.head_y is not None and body.head_y > body.head_top:
        unit = (body.head_y - body.head_top) * 2.4
    else:
        return None
    if full_width:
        left, right = bounds.x, bounds.x + bounds.width
    else:
        # Shoulder-wide around the torso: what identity matching uses, so a
        # neighbour's outstretched arm does not make two people overlap.
        half_width = unit / _ASPECT
        left = max(bounds.x, body.torso_x - half_width)
        right = min(bounds.x + bounds.width, body.torso_x + half_width)
        if right <= left:
            left, right = body.torso_x - half_width, body.torso_x + half_width
    top = body.head_top
    ankle_seen = (
        body.ankle_y is not None and "ankle_y" not in body.estimated
        and body.ankle_y > max(top, body.hip_y if body.hip_y is not None else top)
    )
    if not podium and ankle_seen:
        # Feet seen: no estimate needed. The sole is a little below the
        # ankle joint (6% of head-to-ankle on the virtual stage's people).
        bottom = body.ankle_y + _SOLE_BELOW_ANKLE * (body.ankle_y - top)
    elif not podium and body.hip_y is not None and body.hip_y > top:
        bottom = top + _FEET_FROM_HIPS * (body.hip_y - top)
    else:
        bottom = max(bounds.y + bounds.height, top + 1.5 * unit)
    # Not clamped: feet below the frame (a tight shot) or a head above it
    # are exactly what framing must see; clamping read a person 1.5 frames
    # tall as one who fits.
    return NormalizedRect(left, top, right - left, bottom - top)
