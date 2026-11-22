from __future__ import annotations

from dataclasses import dataclass, replace
from time import monotonic

from production_hub.tracking import appearance
from production_hub.tracking.models import BodyAnchors, NormalizedRect, PersonCandidate, TrackedSubject

# How long remembered anchors may follow the box without a fresh pose.
_BODY_MEMORY_SECONDS = 1.0
# How quickly learned body proportions follow new observations.
_PROPORTION_BLEND = 0.3

# Colour distance above which a lone-track handoff is refused. Well above the
# same-person spread in our streams (median 0.10-0.21) so ordinary turning and
# motion blur never split a track.
HANDOFF_DIFFERENT_APPEARANCE = 0.65


@dataclass(slots=True)
class _Track:
    track_id: int
    bounds: NormalizedRect
    confidence: float
    first_seen_monotonic: float
    last_seen_monotonic: float
    age_frames: int = 1
    missed_frames: int = 0
    # Blended over the track, for handoff decisions; the latest raw signature
    # is what subjects report, so a reused ID never carries the previous
    # person's colours into the identity lock.
    appearance: tuple[float, ...] = ()
    latest_appearance: tuple[float, ...] = ()
    body: BodyAnchors | None = None
    body_seen_at: float = -1e9
    # Learned offsets between body parts (head/shoulders/hips), so a part
    # hidden this frame is estimated instead of the torso centre jumping.
    proportions: dict[str, float] | None = None


class SubjectAssociator:
    """Deterministic short-horizon identity association for detector observations."""

    def __init__(
        self,
        *,
        minimum_iou: float = 0.12,
        maximum_center_distance: float = 0.18,
        maximum_missed_frames: int = 4,
        retain_missed_with_active: bool = True,
    ) -> None:
        self.minimum_iou = max(0.0, min(1.0, float(minimum_iou)))
        self.maximum_center_distance = max(0.01, min(1.0, float(maximum_center_distance)))
        self.maximum_missed_frames = max(0, int(maximum_missed_frames))
        self.retain_missed_with_active = bool(retain_missed_with_active)
        self._tracks: dict[int, _Track] = {}
        self._selected_ids: set[int] = set()
        self._dormant: dict[int, _Track] = {}
        self._next_id = 1

    @property
    def selected_ids(self) -> frozenset[int]:
        return frozenset(self._selected_ids)

    def update(
        self,
        candidates: list[PersonCandidate],
        *,
        observed_monotonic: float | None = None,
    ) -> tuple[TrackedSubject, ...]:
        observed_at = float(monotonic() if observed_monotonic is None else observed_monotonic)
        self._dormant = {key: track for key, track in self._dormant.items()
                         if 0 <= observed_at - track.last_seen_monotonic <= 2.0}
        normalized = [
            PersonCandidate(
                item.bounds.clamped(), max(0.0, min(1.0, item.confidence)), item.body, appearance=item.appearance,
            )
            for item in candidates
            if item.bounds.clamped().area > 0
        ]
        pair_scores: list[tuple[float, int, int]] = []
        single_subject_handoff = len(self._tracks) == 1 and len(normalized) == 1
        for track_id, track in self._tracks.items():
            for candidate_index, candidate in enumerate(normalized):
                iou = track.bounds.intersection_over_union(candidate.bounds)
                distance = track.bounds.center_distance(candidate.bounds)
                maximum_distance = (
                    max(self.maximum_center_distance, 0.36)
                    if single_subject_handoff
                    else self.maximum_center_distance
                )
                if iou < self.minimum_iou and distance > maximum_distance:
                    continue
                if (
                    single_subject_handoff
                    and iou < self.minimum_iou
                    and _clearly_different(track.appearance, candidate.appearance)
                ):
                    # The lone-track handoff bridges a detector gap; it must
                    # not hand the last speaker's identity to the next one.
                    continue
                proximity = max(0.0, 1.0 - distance / maximum_distance)
                pair_scores.append((iou * 0.8 + proximity * 0.2, track_id, candidate_index))

        matched_tracks: set[int] = set()
        matched_candidates: set[int] = set()
        for _score, track_id, candidate_index in sorted(pair_scores, reverse=True):
            if track_id in matched_tracks or candidate_index in matched_candidates:
                continue
            track = self._tracks[track_id]
            candidate = normalized[candidate_index]
            previous_bounds = track.bounds
            track.bounds = _smoothed_bounds(track.bounds, candidate.bounds)
            _update_body(track, candidate, previous_bounds, observed_at)
            track.confidence = _lerp(track.confidence, candidate.confidence, 0.45)
            track.appearance = appearance.blend(track.appearance, candidate.appearance, 0.3)
            track.latest_appearance = candidate.appearance
            track.last_seen_monotonic = observed_at
            track.age_frames += 1
            track.missed_frames = 0
            matched_tracks.add(track_id)
            matched_candidates.add(candidate_index)

        for track_id, track in list(self._tracks.items()):
            if track_id not in matched_tracks:
                track.missed_frames += 1
                if track.missed_frames > self.maximum_missed_frames:
                    if 0 <= observed_at - track.last_seen_monotonic <= 2.0:
                        self._dormant[track_id] = track
                    self._tracks.pop(track_id, None)
                    self._selected_ids.discard(track_id)

        for candidate_index, candidate in enumerate(normalized):
            if candidate_index in matched_candidates:
                continue
            # Hidden identity memory is not a visible/coasted subject and is
            # never selected for steering. Reuse an ID only for an unambiguous,
            # nearby return with compatible size; active matches take priority.
            possible = []
            for dormant_id, old in self._dormant.items():
                ratio = candidate.bounds.area / max(old.bounds.area, 1e-9)
                overlap = old.bounds.intersection_over_union(candidate.bounds)
                if (1/3 <= ratio <= 3 and overlap >= .35
                        and old.bounds.center_distance(candidate.bounds) <= .08):
                    possible.append((overlap, dormant_id))
            possible.sort(reverse=True)
            if possible and (len(possible) == 1 or possible[0][0] - possible[1][0] >= .15):
                track_id = possible[0][1]
                self._dormant.pop(track_id)
            else:
                track_id = self._next_id
                self._next_id += 1
            self._tracks[track_id] = _Track(
                track_id=track_id,
                bounds=candidate.bounds,
                confidence=candidate.confidence,
                first_seen_monotonic=observed_at,
                last_seen_monotonic=observed_at,
                appearance=candidate.appearance,
                latest_appearance=candidate.appearance,
            )
            _update_body(self._tracks[track_id], candidate, candidate.bounds, observed_at)

        return self.visible_subjects()

    def visible_subjects(self) -> tuple[TrackedSubject, ...]:
        has_active_track = any(track.missed_frames == 0 for track in self._tracks.values())
        subjects = [
            TrackedSubject(
                track_id=track.track_id,
                bounds=track.bounds,
                confidence=track.confidence,
                selected=track.track_id in self._selected_ids,
                age_frames=track.age_frames,
                last_seen_monotonic=track.last_seen_monotonic,
                body=track.body,
                appearance=track.latest_appearance,
            )
            for track in self._tracks.values()
            # Apple Vision can omit an otherwise stable person for an isolated
            # frame, especially during gestures or motion blur. Keep the last
            # observation visible for the configured short association horizon
            # so framing does not drop and reacquire the same speaker.
            if track.missed_frames <= self.maximum_missed_frames
            and (
                self.retain_missed_with_active
                or not has_active_track
                or track.missed_frames == 0
            )
        ]
        return tuple(sorted(subjects, key=lambda item: (item.bounds.x, item.track_id)))

    def toggle(self, track_id: int) -> bool:
        if track_id not in self._tracks:
            return False
        if track_id in self._selected_ids:
            self._selected_ids.remove(track_id)
            return False
        self._selected_ids.add(track_id)
        return True

    def toggle_at(self, x: float, y: float) -> int | None:
        matches = [
            track
            for track in self._tracks.values()
            if track.missed_frames == 0 and track.bounds.contains(float(x), float(y))
        ]
        if not matches:
            return None
        chosen = min(matches, key=lambda item: (item.bounds.area, -item.confidence))
        self.toggle(chosen.track_id)
        return chosen.track_id

    def select_all_visible(self) -> None:
        self._selected_ids.update(
            track.track_id for track in self._tracks.values() if track.missed_frames == 0
        )

    def clear_selection(self) -> None:
        self._selected_ids.clear()

    def reset(self) -> None:
        self._tracks.clear()
        self._dormant.clear()
        self._selected_ids.clear()
        self._next_id = 1


def _clearly_different(left: tuple[float, ...], right: tuple[float, ...]) -> bool:
    measured = appearance.distance(left, right)
    return measured is not None and measured > HANDOFF_DIFFERENT_APPEARANCE


def _update_body(
    track: _Track, candidate: PersonCandidate, previous_bounds: NormalizedRect, observed_at: float,
) -> None:
    """Fold a detection's pose into the track: learn, complete, smooth."""

    observed = candidate.body
    if observed is None or not observed.observed:
        # No pose this frame: let the last anchors follow the box briefly.
        if track.body is not None and observed_at - track.body_seen_at <= _BODY_MEMORY_SECONDS:
            moved = track.body.between(previous_bounds, track.bounds)
            track.body = replace(
                moved, estimated=frozenset(name for name in _ALL if getattr(moved, name) is not None),
            )
        else:
            track.body = None
        return
    proportions = track.proportions if track.proportions is not None else {}
    _learn(proportions, observed)
    track.proportions = proportions
    completed = _complete(observed, proportions)
    if track.body is not None and observed_at - track.body_seen_at <= _BODY_MEMORY_SECONDS:
        # The same light detector-noise suppression as the box.
        alpha = 0.6
        values = {}
        for name in _ALL:
            new = getattr(completed, name)
            old = getattr(track.body, name)
            values[name] = new if new is None or old is None else _lerp(old, new, alpha)
        completed = BodyAnchors(**values, estimated=completed.estimated)
    track.body = completed
    track.body_seen_at = observed_at


_ALL = ("head_x", "head_y", "head_top", "shoulder_x", "shoulder_y", "hip_x", "hip_y", "ankle_x", "ankle_y")
_PAIRS = {
    # learned offset: (field, reference field)
    "shoulder_from_hip_x": ("shoulder_x", "hip_x"),
    "shoulder_from_hip_y": ("shoulder_y", "hip_y"),
    "head_from_shoulder_x": ("head_x", "shoulder_x"),
    "head_from_shoulder_y": ("head_y", "shoulder_y"),
    "top_from_shoulder_y": ("head_top", "shoulder_y"),
}


def _learn(proportions: dict[str, float], body: BodyAnchors) -> None:
    for key, (field, reference) in _PAIRS.items():
        value, base = getattr(body, field), getattr(body, reference)
        if value is None or base is None:
            continue
        offset = value - base
        old = proportions.get(key)
        proportions[key] = offset if old is None else _lerp(old, offset, _PROPORTION_BLEND)


def _complete(body: BodyAnchors, proportions: dict[str, float]) -> BodyAnchors:
    """Fill hidden parts from visible ones with this person's learned offsets."""

    values = {name: getattr(body, name) for name in _ALL}
    estimated: set[str] = set()

    def fill(field: str, reference: str, key: str, sign: float) -> None:
        if values[field] is None and values[reference] is not None and key in proportions:
            values[field] = values[reference] + sign * proportions[key]
            estimated.add(field)

    fill("shoulder_x", "hip_x", "shoulder_from_hip_x", 1.0)
    fill("shoulder_y", "hip_y", "shoulder_from_hip_y", 1.0)
    fill("hip_x", "shoulder_x", "shoulder_from_hip_x", -1.0)
    fill("hip_y", "shoulder_y", "shoulder_from_hip_y", -1.0)
    fill("head_x", "shoulder_x", "head_from_shoulder_x", 1.0)
    fill("head_y", "shoulder_y", "head_from_shoulder_y", 1.0)
    fill("head_top", "shoulder_y", "top_from_shoulder_y", 1.0)
    return BodyAnchors(**values, estimated=frozenset(estimated))


def _lerp(start: float, end: float, alpha: float) -> float:
    return start + (end - start) * alpha


def _smoothed_bounds(previous: NormalizedRect, observed: NormalizedRect) -> NormalizedRect:
    """Suppress detector noise while remaining responsive to deliberate motion."""

    center_motion = previous.center_distance(observed)
    size_motion = max(
        abs(previous.width - observed.width),
        abs(previous.height - observed.height),
    )
    alpha = min(
        0.82,
        max(0.42, 0.42 + center_motion * 4.0 + size_motion * 1.5),
    )
    return NormalizedRect(
        _lerp(previous.x, observed.x, alpha),
        _lerp(previous.y, observed.y, alpha),
        _lerp(previous.width, observed.width, alpha),
        _lerp(previous.height, observed.height, alpha),
    ).clamped()
