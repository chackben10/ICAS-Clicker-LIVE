from __future__ import annotations

import math
from dataclasses import dataclass, replace
from typing import Any, Iterable

from production_hub.calibration.relocalization import RelocalizationSnapshot
from production_hub.integrations.panasonic_awp import speed_model
from production_hub.tracking.models import (
    NormalizedRect,
    SubjectReferenceTarget,
    TrackedSubject,
    TrackingSnapshot,
)
from production_hub.tracking.ptz_geometry import (
    PtzMotorPose,
    transform_live_rect_to_reference,
)


@dataclass(frozen=True, slots=True)
class SubjectLockObservation:
    """Only the observations belonging to the subjects locked at arm time."""

    audience: TrackingSnapshot
    ptz: TrackingSnapshot
    initialized: bool
    lock_count: int
    matched_lock_count: int = 0
    audience_matches: int = 0
    audience_coasts: int = 0
    held_locks: int = 0
    ptz_matches: int = 0
    reference_targets: tuple[SubjectReferenceTarget, ...] = ()
    # Audience matches whose detector ID was bound while the PTZ saw the same
    # person -- identity proven, not merely inferred from motion.
    verified_audience_matches: int = 0
    # Someone is passing the locked speaker and the lock is withholding the
    # PTZ match until they separate: hold the shot, it is not a loss.
    crossing: bool = False


@dataclass(slots=True)
class _LockedSubject:
    lock_id: int
    reference_bounds: NormalizedRect
    last_seen_monotonic: float
    # The last raw observation, before smoothing. Composition needs the
    # smoothed path; matching needs this one. See `_match_prediction`.
    observed_bounds: NormalizedRect | None = None
    velocity_x: float = 0.0
    velocity_y: float = 0.0
    ptz_track_id: int | None = None
    audience_track_id: int | None = None
    pending_audience_track_id: int | None = None
    pending_audience_frames: int = 0
    audience_offset_x: float = 0.0
    audience_offset_y: float = 0.0
    # Strict identity (Dev): when the PTZ last saw this person, how tall they
    # were there, and whether the Audience ID was proven against the PTZ.
    ptz_seen_monotonic: float = 0.0
    ptz_reference_height: float = 0.0  # angular (see _ReferenceCandidate)
    ptz_height_samples: int = 0
    # The same height learned slowly. Identity scoring compares against it,
    # so the few seconds a lock spends on the wrong person do not teach it
    # that person's height.
    ptz_slow_height: float = 0.0
    audience_verified: bool = False
    # Strict identity: someone crossing in front (overlap, or a box that
    # swells as two people merge) makes the detector ID worthless; match
    # only near where the person was heading before the crossing began.
    crossing_until: float = 0.0
    last_ptz_height: float = 0.0
    crossing_started: float = 0.0
    crossing_anchor: NormalizedRect | None = None
    crossing_velocity: tuple[float, float] = (0.0, 0.0)
    # Strict identity: a new PTZ detector ID is adopted only after it stays
    # plausible for several analyses in a row.
    pending_ptz_track_id: int | None = None
    pending_ptz_frames: int = 0
    # Where the PTZ last saw them, and the PTZ-minus-Audience offset last
    # proven for them; a new Audience binding that needs a very different
    # offset is someone else standing nearby.
    ptz_seen_center: tuple[float, float] | None = None
    trusted_offset: tuple[float, float] | None = None
    # This update's verified Audience observation (offset-applied), if any.
    witness: NormalizedRect | None = None
    # Their size and last position in the Audience view under a proven ID.
    audience_reference_height: float = 0.0
    audience_seen_center: tuple[float, float] | None = None
    audience_seen_monotonic: float = 0.0


@dataclass(frozen=True, slots=True)
class _ReferenceCandidate:
    subject: TrackedSubject
    reference_bounds: NormalizedRect
    # PTZ only: box height x the frame height at this pose (tilt motor
    # units), meant to stay put as the lens zooms. Measured on the 10-18 and
    # 10-25 telemetry, the approved calibration's frame height holds a
    # standing speaker steadier across zoom (1.75-1.86x spread) than the
    # speed model's (2.1-2.4x), whose zoom curve is off at 2600-3600; with
    # it, a zoom-out read the speaker as 1.7x taller and handed the lock to a
    # bystander (Sunday replay A). 0 is unknown: the feet were a guess.
    angular_height: float = 0.0
    # The detector's full box (limbs included) when ``reference_bounds`` is
    # a narrower body box: people crossing touch here first, so crossings
    # are judged on it.
    reference_extent: NormalizedRect | None = None

    @property
    def crossing_bounds(self) -> NormalizedRect:
        return self.reference_extent or self.reference_bounds


class SubjectTargetLock:
    """Long-horizon identity lock for the operator's initial PTZ subjects.

    Apple Vision's per-camera association IDs are deliberately short lived.
    They are useful hints, but cannot define automation identity: a brief edge
    clipping can destroy one ID and a newcomer can receive the next. This lock
    is created from the stable people visible in the PTZ image after arming.

    People do not all become stable detections on the same frame, so the roster
    stays open for a short formation window and then closes for good: after it
    expires no later arrival can join, however long the camera runs. A locked
    person who has been absent from both cameras for the retirement timeout is
    dropped, because holding a place for somebody who has left keeps the camera
    off the people who are still there. The last remaining lock is never
    retired -- that case is a detector failure to wait out, not an empty stage.
    """

    def __init__(
        self,
        *,
        maximum_match_distance: float = 0.30,
        maximum_locked_subjects: int = 3,
        formation_grace_seconds: float = 1.5,
        retire_seconds: float = 8.0,
        hold_seconds: float = 1.0,
    ) -> None:
        self.maximum_match_distance = max(0.08, min(0.60, float(maximum_match_distance)))
        self.maximum_locked_subjects = max(1, min(5, int(maximum_locked_subjects)))
        self.formation_grace_seconds = max(0.0, min(6.0, float(formation_grace_seconds)))
        self.retire_seconds = max(2.0, min(60.0, float(retire_seconds)))
        self.hold_seconds = max(0.0, min(4.0, float(hold_seconds)))
        self._locks: list[_LockedSubject] = []
        self._next_lock_id = 1
        self._formation_deadline = 0.0
        # Dev: re-acquiring someone the PTZ lost needs a tight, speed-limited
        # position match and a similar height. The wide release gate let the
        # PTZ adopt a child or a passer-by as the locked speaker live.
        self.strict_identity = False
        # Recent reference-space positions of every PTZ detector ID, so a
        # candidate's own motion can be compared with the locked person's.
        self._ptz_history: dict[int, tuple[float, float, float]] = {}
        # Per detector ID: when it was first seen continuously and its recent
        # speeds, so a newcomer who has stood calmly in shot for a while can
        # be taken back even without an Audience witness.
        self._ptz_steady: dict[int, tuple[float, list[float]]] = {}
        # Detector ID -> when it began overlapping the locked speaker.
        self._overlap_since: dict[int, float] = {}

    @property
    def initialized(self) -> bool:
        return bool(self._locks)

    @property
    def lock_count(self) -> int:
        return len(self._locks)

    def reset(self) -> None:
        self._ptz_history.clear()
        self._ptz_steady.clear()
        self._overlap_since.clear()
        self._locks.clear()
        self._next_lock_id = 1
        self._formation_deadline = 0.0

    def update(
        self,
        ptz: TrackingSnapshot,
        audience: TrackingSnapshot,
        relocalization: RelocalizationSnapshot,
        geometry: Any,
        current_pose: PtzMotorPose,
        *,
        minimum_age_frames: int,
        now: float,
    ) -> SubjectLockObservation:
        ptz_candidates = self._ptz_candidates(ptz, geometry, current_pose, now)
        audience_candidates = self._audience_candidates(
            audience,
            relocalization,
            now,
        )

        if not self._locks:
            stable = [
                item
                for item in ptz_candidates
                if item.subject.age_frames >= minimum_age_frames
            ]
            # Stable left-to-right ordering gives logical lock IDs deterministic
            # meaning for diagnostics and multi-person regression tests. Later
            # arrivals during the formation window take the next free ID rather
            # than renumbering, because a lock ID that moved under a settled
            # group would restart the framing dwell for everybody.
            for candidate in self._formation_order(stable):
                self._append_lock(candidate, now)
            if self._locks:
                self._formation_deadline = now + self.formation_grace_seconds

        if not self._locks:
            return SubjectLockObservation(
                audience=_filtered_snapshot(audience, ()),
                ptz=_filtered_snapshot(ptz, ()),
                initialized=False,
                lock_count=0,
            )

        if self.strict_identity:
            self._detect_crossings(ptz_candidates, now)
            for locked in self._locks:
                observed = next(
                    (
                        _offset_candidate(item, locked.audience_offset_x, locked.audience_offset_y)
                        for item in audience_candidates
                        if locked.audience_verified
                        and item.subject.track_id == locked.audience_track_id
                    ),
                    None,
                )
                locked.witness = observed.reference_bounds if observed is not None else None
        # Match both views against the same pre-update prediction so neither
        # camera wins simply because it happened to be processed first.
        ptz_matches = self._match(ptz_candidates, source="ptz", now=now)
        added = self._admit_late_arrivals(
            ptz_candidates,
            ptz_matches,
            minimum_age_frames=minimum_age_frames,
            now=now,
        )
        if added:
            # Give the new locks their own match pass so they contribute a
            # target on the very frame they join.
            ptz_matches = self._match(ptz_candidates, source="ptz", now=now)
        if self.strict_identity:
            ptz_matches = self._confirm_reacquisitions(ptz_matches, audience_candidates, now)
            self._remember_ptz_positions(ptz_candidates, now)
        audience_matches = self._match_audience(
            audience_candidates,
            ptz_matches,
            now=now,
        )

        for locked in self._locks:
            ptz_match = ptz_matches.get(locked.lock_id)
            audience_match = audience_matches.get(locked.lock_id)
            # A live PTZ observation is the composition authority. The wide
            # camera only advances the world-space estimate while the locked
            # person is outside the PTZ frame.
            selected = ptz_match or audience_match
            if selected is None:
                continue
            self._update_motion(locked, selected.reference_bounds, now)
            if ptz_match is not None:
                same_track = ptz_match.subject.track_id == locked.ptz_track_id
                locked.ptz_track_id = ptz_match.subject.track_id
                locked.ptz_seen_monotonic = now
                locked.ptz_seen_center = ptz_match.reference_bounds.center
                height = ptz_match.angular_height
                # In a packed group the crossing flag can stay up for many
                # seconds while the speaker's visible height genuinely
                # changes; freezing it there handed the lock to a bystander
                # of the old height (Sunday replay A). Keep learning while it
                # is plainly the same detection changing gradually -- a box
                # merged with someone stepping in front jumps at once.
                gradual = (
                    same_track
                    and locked.last_ptz_height > 0.0
                    and abs(height / locked.last_ptz_height - 1.0) <= _HEIGHT_GRADUAL
                )
                locked.last_ptz_height = height
                if (now >= locked.crossing_until or gradual) and height > 0.0:
                    locked.ptz_reference_height = (
                        height if locked.ptz_reference_height <= 0
                        else locked.ptz_reference_height + (height - locked.ptz_reference_height) * 0.2
                    )
                    locked.ptz_height_samples += 1
                    locked.ptz_slow_height = (
                        height if locked.ptz_slow_height <= 0
                        else locked.ptz_slow_height + (height - locked.ptz_slow_height) * _SLOW_HEIGHT_ALPHA
                    )
            if audience_match is not None:
                locked.audience_track_id = audience_match.subject.track_id
                if locked.audience_verified:
                    height = audience_match.reference_bounds.height
                    locked.audience_reference_height = (
                        height if locked.audience_reference_height <= 0
                        else locked.audience_reference_height
                        + (height - locked.audience_reference_height) * 0.2
                    )
                    locked.audience_seen_center = audience_match.reference_bounds.center
                    locked.audience_seen_monotonic = now

        # Retirement runs on post-update freshness: a lock that just matched
        # has only now had its timestamp advanced.
        retired = self._retire_absent_locks(now)
        if retired:
            ptz_matches = {
                lock_id: candidate
                for lock_id, candidate in ptz_matches.items()
                if lock_id not in retired
            }
            audience_matches = {
                lock_id: candidate
                for lock_id, candidate in audience_matches.items()
                if lock_id not in retired
            }

        reference_targets: list[SubjectReferenceTarget] = []
        audience_coasts = 0
        held = 0
        for locked in self._locks:
            ptz_match = ptz_matches.get(locked.lock_id)
            audience_match = audience_matches.get(locked.lock_id)
            selected = ptz_match or audience_match
            if selected is not None:
                reference_targets.append(
                    SubjectReferenceTarget(
                        lock_id=locked.lock_id,
                        # Drive cross-camera geometry from the logical lock's
                        # filtered world-space path, not a raw Vision box. A
                        # person detected in two overlapping Audience crops
                        # can move a few pixels between requests; at telephoto
                        # zoom that noise otherwise becomes a large motor
                        # reversal even though the identity never changed.
                        bounds=locked.reference_bounds,
                        confidence=selected.subject.confidence,
                        source="ptz" if ptz_match is not None else "audience",
                    )
                )
                continue
            hold = self._recent_hold_target(locked, now)
            if hold is not None:
                reference_targets.append(hold)
                held += 1
                continue
            coast = _audience_coast_target(locked, now)
            if coast is not None:
                reference_targets.append(coast)
                audience_coasts += 1

        return SubjectLockObservation(
            audience=_matched_snapshot(audience, audience_matches),
            ptz=_matched_snapshot(ptz, ptz_matches),
            crossing=self.strict_identity and any(
                now < getattr(item, "crossing_until", 0.0) for item in self._locks
            ),
            initialized=True,
            lock_count=len(self._locks),
            matched_lock_count=(
                len(set(ptz_matches) | set(audience_matches))
                + audience_coasts
                + held
            ),
            audience_matches=len(audience_matches),
            audience_coasts=audience_coasts,
            held_locks=held,
            ptz_matches=len(ptz_matches),
            reference_targets=tuple(reference_targets),
            verified_audience_matches=sum(
                1
                for locked in self._locks
                if locked.lock_id in audience_matches and locked.audience_verified
            ),
        )

    def _recent_hold_target(
        self,
        locked: _LockedSubject,
        now: float,
    ) -> SubjectReferenceTarget | None:
        """Keep a briefly-missed group member in the composition.

        Apple Vision drops a stationary person for a frame or two routinely.
        Without a hold the group envelope collapses onto whoever was still
        detected, the camera starts correcting toward them, and it lurches back
        when the missing person returns -- several times a minute.

        This is deliberately unavailable to a single locked subject. One person
        missing is the lost-subject case, which has its own tuned hold-and-wait
        behaviour, and feeding it a stale rectangle would drive the camera from
        an observation that no longer exists.
        """

        if len(self._locks) <= 1 or self.hold_seconds <= 0:
            return None
        elapsed = now - locked.last_seen_monotonic
        if elapsed <= 0 or elapsed > self.hold_seconds:
            return None
        return SubjectReferenceTarget(
            lock_id=locked.lock_id,
            bounds=_predicted_bounds(locked, now),
            confidence=max(0.20, 0.60 - elapsed * 0.30),
            source="hold",
        )

    def _formation_order(
        self,
        candidates: list[_ReferenceCandidate],
        locked: Iterable[_ReferenceCandidate] = (),
    ) -> list[_ReferenceCandidate]:
        """Left to right, and never more people than the operator wants framed.

        Over the cap the most confident, most central people win: a shot of
        four is a stage-wide shot, not the group the operator pointed at.
        Someone in the foreground below the stage is not in the group either:
        a front-row listener locked at arm later handed their lock to a
        crosser, and the pair's shot followed them into the pews (virtual
        11_crowd_duo, every seed; the user: "why is this too zoomed out").
        """

        candidates = _without_the_audience_below(candidates, locked)
        if len(candidates) > self.maximum_locked_subjects:
            candidates = sorted(
                candidates,
                key=lambda item: (
                    -item.subject.confidence,
                    abs(item.reference_bounds.center[0] - 0.5),
                ),
            )[: self.maximum_locked_subjects]
        return sorted(
            candidates,
            key=lambda item: (item.reference_bounds.center[0], item.subject.track_id),
        )

    def _append_lock(self, candidate: _ReferenceCandidate, now: float) -> None:
        self._locks.append(
            _LockedSubject(
                lock_id=self._next_lock_id,
                reference_bounds=candidate.reference_bounds,
                last_seen_monotonic=now,
                observed_bounds=candidate.reference_bounds,
                ptz_track_id=candidate.subject.track_id,
            )
        )
        self._next_lock_id += 1

    def _admit_late_arrivals(
        self,
        candidates: list[_ReferenceCandidate],
        ptz_matches: dict[int, _ReferenceCandidate],
        *,
        minimum_age_frames: int,
        now: float,
    ) -> int:
        """Finish forming the roster from the frames just after arming.

        Apple Vision does not promote everybody to a stable track on the same
        frame, so the person standing beside the speaker can be missing from
        the single frame that used to define the roster for the whole service.
        Only candidates that failed to match an existing lock are considered,
        which is what keeps a subject returning from a dropout out of this path.
        """

        if now > self._formation_deadline:
            return 0
        if len(self._locks) >= self.maximum_locked_subjects:
            return 0
        matched = {candidate.subject.track_id for candidate in ptz_matches.values()}
        arrivals = [
            candidate
            for candidate in candidates
            if candidate.subject.track_id not in matched
            and candidate.subject.age_frames >= minimum_age_frames
            and not self._overlaps_existing_lock(candidate, now)
        ]
        room = self.maximum_locked_subjects - len(self._locks)
        admitted = self._formation_order(arrivals, ptz_matches.values())[:room]
        for candidate in admitted:
            self._append_lock(candidate, now)
        return len(admitted)

    def _overlaps_existing_lock(
        self,
        candidate: _ReferenceCandidate,
        now: float,
    ) -> bool:
        # A candidate sitting on top of a lock that simply missed its match this
        # frame is that lock, not a new person. The test is physical overlap,
        # deliberately not the match gate: that gate is wide enough to span the
        # distance between two people standing side by side, so reusing it here
        # would reject exactly the late arrivals this path exists to admit.
        for locked in self._locks:
            predicted = _predicted_bounds(locked, now)
            if predicted.intersection_over_union(candidate.reference_bounds) >= 0.25:
                return True
            body_width = max(0.02, candidate.reference_bounds.width * 0.5)
            if _anchor_distance(predicted, candidate.reference_bounds) <= body_width:
                return True
        return False

    def _retire_absent_locks(self, now: float) -> set[int]:
        if len(self._locks) <= 1:
            return set()
        newest = max(item.last_seen_monotonic for item in self._locks)
        retired = {
            locked.lock_id
            for locked in self._locks
            if now - locked.last_seen_monotonic > self.retire_seconds
            and locked.last_seen_monotonic < newest
        }
        if not retired:
            return set()
        self._locks = [item for item in self._locks if item.lock_id not in retired]
        return retired

    def _candidate_velocity(
        self, candidate: _ReferenceCandidate, now: float,
    ) -> tuple[float, float] | None:
        previous = self._ptz_history.get(candidate.subject.track_id)
        if previous is None:
            return None
        stamp, x, y = previous
        elapsed = now - stamp
        if not (0.05 <= elapsed <= 1.0):
            return None
        cx, cy = candidate.reference_bounds.center
        return (cx - x) / elapsed, (cy - y) / elapsed

    def _settled_newcomer(
        self, candidate: _ReferenceCandidate, locked: _LockedSubject, now: float,
    ) -> bool:
        """Someone who has stood calmly in the PTZ shot for a while.

        Live 2026-10-18 the speaker walked away and came back to the podium
        under a new ID with no Audience witness, and the far-unwitnessed rule
        refused her for 41 s. A speaker back at the lectern stands still; a
        child running about, the case that rule exists for, does not.
        """

        since, speeds = self._ptz_steady.get(candidate.subject.track_id, (now, []))
        if now - since < _SETTLED_SECONDS or len(speeds) < 4:
            return False
        if not _height_consistent(locked, candidate, _REACQUIRE_HEIGHT_RANGE[1]):
            return False
        ordered = sorted(speeds)
        return ordered[len(ordered) // 2] < _SETTLED_SPEED

    def _remember_ptz_positions(self, candidates: list[_ReferenceCandidate], now: float) -> None:
        present = set()
        for candidate in candidates:
            track = candidate.subject.track_id
            present.add(track)
            x, y = candidate.reference_bounds.center
            previous = self._ptz_history.get(track)
            since, speeds = self._ptz_steady.get(track, (now, []))
            if previous is not None and now - previous[0] > 0.6:
                since, speeds = now, []  # a gap breaks continuity
            if previous is not None and 0.02 < now - previous[0] <= 0.6:
                speeds = (speeds + [abs(x - previous[1]) / (now - previous[0])])[-24:]
            self._ptz_steady[track] = (since, speeds)
            self._ptz_history[track] = (now, x, y)
        self._ptz_steady = {
            track: value for track, value in self._ptz_steady.items()
            if track in present or now - self._ptz_history.get(track, (0.0,))[0] <= 0.6
        }
        self._ptz_history = {
            track: value for track, value in self._ptz_history.items() if now - value[0] <= 2.0
        }

    def _confirm_reacquisitions(
        self,
        ptz_matches: dict[int, _ReferenceCandidate],
        audience_candidates: list[_ReferenceCandidate],
        now: float,
    ) -> dict[int, _ReferenceCandidate]:
        """Adopt a *new* detector ID only after it holds up for a while.

        A child running through the spot a speaker just vacated passes every
        single-frame test; she does not pass three in a row, and her own speed
        does not match a person who was standing still.
        """

        confirmed: dict[int, _ReferenceCandidate] = {}
        # Locked group members trading detector IDs (the contested geometry
        # in `_match`) is not a stranger arriving; the group shot is the same.
        group_tracks = {
            item.ptz_track_id for item in self._locks if item.ptz_track_id is not None
        } if len(self._locks) > 1 else set()
        for locked in self._locks:
            candidate = ptz_matches.get(locked.lock_id)
            if candidate is None:
                continue
            track = candidate.subject.track_id
            if (track == locked.ptz_track_id or track in group_tracks) and now >= locked.crossing_until:
                locked.pending_ptz_track_id = None
                locked.pending_ptz_frames = 0
                confirmed[locked.lock_id] = candidate
                continue
            # The wide camera still sees the locked person under an ID the
            # PTZ proved earlier: a newcomer in the PTZ must be where that
            # says they are. Live, a man seated in the front pews lined up
            # within 0.07 of the speaker in reference space and was adopted.
            witness = next(
                (
                    _offset_candidate(item, locked.audience_offset_x, locked.audience_offset_y)
                    for item in audience_candidates
                    if locked.audience_verified
                    and item.subject.track_id == locked.audience_track_id
                ),
                None,
            )
            # The wide camera's view is up to ~0.6 s old (4 analyses a second
            # plus latency): a sprinter is that far past it, and the witness
            # refused him while the camera coasted to a stop (virtual 10-25
            # P, seed 4, 142.2-143.3 s).
            if witness is not None and _anchor_distance(
                candidate.reference_bounds, witness.reference_bounds,
            ) > _REACQUIRE_WITNESS_DISTANCE + abs(locked.velocity_x) * _WITNESS_AGE:
                locked.pending_ptz_track_id = None
                locked.pending_ptz_frames = 0
                continue
            if witness is None and locked.ptz_seen_center is not None and math.hypot(
                candidate.reference_bounds.center[0] - locked.ptz_seen_center[0],
                candidate.reference_bounds.center[1] - locked.ptz_seen_center[1],
            ) > _REACQUIRE_UNWITNESSED_DISTANCE and not self._settled_newcomer(candidate, locked, now):
                # Far from where the PTZ last saw them and nobody to vouch:
                # wait for the person, or for the wide camera to find them.
                locked.pending_ptz_track_id = None
                locked.pending_ptz_frames = 0
                continue
            velocity = self._candidate_velocity(candidate, now)
            # Horizontal only: people cross the stage sideways, while a box's
            # vertical centre jumps whenever a lectern hides more or less of
            # the body -- that jitter rejected the real speaker live.
            # Unseen, a mover may have slowed: a sprinter who stopped was
            # refused for his old speed until a stranger took his place
            # (virtual 10-25 P, 143 s). Someone moving where a still person
            # was is still refused (a child running through, live 10-18).
            allowance = _REACQUIRE_VELOCITY_MISMATCH
            if velocity is not None and locked.ptz_seen_monotonic > 0.0 and (
                abs(velocity[0]) < abs(locked.velocity_x)
                and (velocity[0] * locked.velocity_x >= 0.0 or abs(velocity[0]) < _REACQUIRE_VELOCITY_MISMATCH / 2.0)
            ):
                unseen = max(0.0, now - locked.ptz_seen_monotonic)
                allowance += min(_REACQUIRE_SPEED_CHANGE * unseen, _REACQUIRE_SPEED_CHANGE_MAX)
            # Just after someone crossed them the lock's own speed is stale
            # (it held still while the crossing was unresolved), so a
            # speaker who set off as a musician stepped in behind them read
            # as a stranger moving where a still person stood, and the
            # musician got the lock (virtual 10_crowd_single, 77 s). Their
            # height still tells them apart.
            if (
                velocity is not None
                and 0.0 < locked.crossing_until
                and now - locked.crossing_until < _AFTER_CROSSING_SECONDS
                and _height_matches(locked, candidate)
            ):
                velocity = None
            if velocity is not None and abs(velocity[0] - locked.velocity_x) > allowance:
                locked.pending_ptz_track_id = None
                locked.pending_ptz_frames = 0
                continue
            # A renewal is a new ID. Someone the PTZ saw beside the speaker
            # under an ID of their own is not the speaker renewed, however
            # close: a musician 0.05 away took the lock when the speaker's
            # box blinked as he set off (virtual 10_crowd_single, 38.5 s).
            # A group's members trade IDs among themselves; holding them to
            # this cost the Sunday group replays 3.5 points of framing.
            since = self._ptz_steady.get(track, (now, []))[0]
            fresh = len(self._locks) > 1 or since >= locked.ptz_seen_monotonic
            if fresh and _looks_like_id_renewal(
                locked, candidate, ptz_matches, now,
            ):
                locked.pending_ptz_track_id = None
                locked.pending_ptz_frames = 0
                confirmed[locked.lock_id] = candidate
                continue
            if track == locked.pending_ptz_track_id:
                locked.pending_ptz_frames += 1
            else:
                locked.pending_ptz_track_id = track
                locked.pending_ptz_frames = 1
            if locked.pending_ptz_frames >= _REACQUIRE_CONFIRMATIONS:
                locked.pending_ptz_track_id = None
                locked.pending_ptz_frames = 0
                confirmed[locked.lock_id] = candidate
        return confirmed

    def _detect_crossings(self, candidates: list[_ReferenceCandidate], now: float) -> None:
        # Locked group members meeting each other is the contested-candidate
        # case, handled by geometry in `_match`; crossings are bystanders
        # passing a lone locked speaker.
        if len(self._locks) != 1:
            return
        for locked in self._locks:
            if locked.ptz_track_id is None or locked.ptz_seen_monotonic <= 0.0:
                continue
            mine = next(
                (c for c in candidates if c.subject.track_id == locked.ptz_track_id),
                None,
            )
            if mine is None:
                continue
            others = [other for other in candidates if other is not mine]
            # A crossing is someone newly passing over the speaker. In a
            # packed group neighbours overlap for minutes without crossing;
            # re-flagging them kept identity on its weakest cues and handed
            # the lock to a bystander (Sunday replay A).
            overlapping_now = {
                other.subject.track_id
                for other in others
                if other.crossing_bounds.intersection_over_union(mine.crossing_bounds)
                > _CROSSING_OVERLAP
            }
            for track in overlapping_now:
                self._overlap_since.setdefault(track, now)
            self._overlap_since = {
                track: since for track, since in self._overlap_since.items()
                if track in overlapping_now
            }
            overlapped = any(
                now - self._overlap_since[track] <= _CROSSING_HOLD_SECONDS
                for track in overlapping_now
            )
            # A box also grows when someone simply steps out from behind a
            # lectern; that is only a crossing if another person is right
            # there now or was a moment ago (merged into this box).
            nearby = any(
                other.crossing_bounds.center_distance(mine.crossing_bounds) < _CROSSING_NEARBY
                for other in others
            ) or any(
                track != locked.ptz_track_id
                and now - stamp <= 0.5
                and math.hypot(x - mine.reference_bounds.center[0], y - mine.reference_bounds.center[1])
                < _CROSSING_NEARBY
                for track, (stamp, x, y) in self._ptz_history.items()
            )
            swollen = (
                nearby
                and locked.ptz_height_samples >= _HEIGHT_SAMPLES
                and mine.angular_height
                > locked.ptz_reference_height * _CROSSING_SWELL
            )
            if not (swollen or overlapped):
                continue
            if now >= locked.crossing_until:
                locked.crossing_started = now
                locked.crossing_anchor = locked.observed_bounds or locked.reference_bounds
                locked.crossing_velocity = (locked.velocity_x, locked.velocity_y)
            locked.crossing_until = now + _CROSSING_HOLD_SECONDS

    def _contested_candidates(
        self,
        candidates: list[_ReferenceCandidate],
        now: float,
    ) -> list[bool]:
        """Flag detections that more than one lock could plausibly claim.

        A remembered Apple Vision ID is good evidence right up until two people
        meet, which is exactly when Vision is most likely to renew or exchange
        it. Treating it as evidence there lets a scrambled ID outvote the
        motion of both people and swap the pair permanently. Where the geometry
        is ambiguous, only the geometry gets a say.
        """

        if len(self._locks) < 2:
            return [False] * len(candidates)
        predictions = [_match_prediction(locked, now) for locked in self._locks]
        flags: list[bool] = []
        for candidate in candidates:
            close = sum(
                1
                for prediction in predictions
                if _anchor_distance(prediction, candidate.reference_bounds)
                <= _CONTESTED_DISTANCE
            )
            flags.append(close > 1)
        return flags

    def _match_audience(
        self,
        candidates: list[_ReferenceCandidate],
        ptz_matches: dict[int, _ReferenceCandidate],
        *,
        now: float,
    ) -> dict[int, _ReferenceCandidate]:
        """Return only wide-camera identities proven against the PTZ view.

        A wide church view often contains many people. A geometrically nearby
        audience detection is therefore not sufficient identity evidence. We
        bind its detector ID only after consecutive, simultaneous PTZ/wide
        observations, and never switch to a new wide ID while the subject is
        absent from the PTZ frame.
        """

        matches: dict[int, _ReferenceCandidate] = {}
        used_candidates: set[int] = set()
        for locked in self._locks:
            ptz_match = ptz_matches.get(locked.lock_id)
            remembered_index = next(
                (
                    index
                    for index, candidate in enumerate(candidates)
                    if index not in used_candidates
                    and candidate.subject.track_id == locked.audience_track_id
                ),
                None,
            )
            if remembered_index is not None:
                candidate = candidates[remembered_index]
                if ptz_match is not None:
                    if not _cross_view_compatible(ptz_match, candidate):
                        self._clear_audience_binding(locked)
                        continue
                    if (
                        self.strict_identity
                        and not locked.audience_verified
                        and not _offset_consistent(locked, ptz_match, candidate)
                    ):
                        # An ID adopted while the PTZ was blind is promoted to
                        # verified only if it needs this person's usual
                        # offset; live, a child's box nearby got promoted.
                        self._clear_audience_binding(locked)
                        continue
                    self._learn_audience_offset(locked, ptz_match, candidate)
                    locked.audience_verified = True
                    locked.trusted_offset = (locked.audience_offset_x, locked.audience_offset_y)
                adjusted = _offset_candidate(
                    candidate,
                    locked.audience_offset_x,
                    locked.audience_offset_y,
                )
                if not _audience_motion_plausible(locked, adjusted, now):
                    # Detector IDs occasionally jump to another person after
                    # an occlusion. Treat that as a lost observation, never as
                    # permission to drive the camera across the room.
                    if ptz_match is not None:
                        self._clear_audience_binding(locked)
                    continue
                used_candidates.add(remembered_index)
                matches[locked.lock_id] = adjusted
                continue

            if ptz_match is None and locked.audience_track_id is not None:
                # Apple Vision may renew a detector ID as a person becomes
                # partially occluded at the stage edge. Continue the logical
                # lock only when the replacement follows the already-proven
                # wide-camera motion path for two consecutive observations.
                predicted = _predicted_bounds(locked, now)
                compatible_replacements: list[
                    tuple[int, _ReferenceCandidate]
                ] = []
                for index, candidate in enumerate(candidates):
                    if index in used_candidates:
                        continue
                    adjusted = _offset_candidate(
                        candidate,
                        locked.audience_offset_x,
                        locked.audience_offset_y,
                    )
                    if not _audience_motion_plausible(locked, adjusted, now):
                        continue
                    if _area_log_error(
                        predicted,
                        adjusted.reference_bounds,
                    ) > 1.0:
                        continue
                    if self.strict_identity and not _plausible_audience_replacement(
                        locked, adjusted, now,
                    ):
                        continue
                    compatible_replacements.append((index, adjusted))
                if not compatible_replacements:
                    locked.pending_audience_track_id = None
                    locked.pending_audience_frames = 0
                    continue
                candidate_index, adjusted = min(
                    compatible_replacements,
                    key=lambda item: _anchor_distance(
                        predicted,
                        item[1].reference_bounds,
                    ),
                )
                replacement_id = adjusted.subject.track_id
                if replacement_id == locked.pending_audience_track_id:
                    locked.pending_audience_frames += 1
                else:
                    locked.pending_audience_track_id = replacement_id
                    locked.pending_audience_frames = 1
                if locked.pending_audience_frames < 2:
                    continue
                locked.audience_track_id = replacement_id
                locked.pending_audience_track_id = None
                locked.pending_audience_frames = 0
                # Inferred from motion alone while the PTZ was blind; it may
                # be someone else entirely (a child crossing, live 21:38:16).
                locked.audience_verified = False
                used_candidates.add(candidate_index)
                matches[locked.lock_id] = adjusted
                continue

            # A new or replacement Audience ID can only be established while
            # the same logical subject is simultaneously visible in the PTZ.
            if ptz_match is None:
                continue
            compatible = [
                (index, candidate)
                for index, candidate in enumerate(candidates)
                if index not in used_candidates
                and _cross_view_compatible(ptz_match, candidate)
            ]
            if not compatible:
                locked.pending_audience_track_id = None
                locked.pending_audience_frames = 0
                continue
            candidate_index, candidate = min(
                compatible,
                key=lambda item: _anchor_distance(
                    ptz_match.reference_bounds,
                    item[1].reference_bounds,
                ),
            )
            if self.strict_identity and not _offset_consistent(locked, ptz_match, candidate):
                locked.pending_audience_track_id = None
                locked.pending_audience_frames = 0
                continue
            if candidate.subject.track_id == locked.pending_audience_track_id:
                locked.pending_audience_frames += 1
            else:
                locked.pending_audience_track_id = candidate.subject.track_id
                locked.pending_audience_frames = 1
            self._learn_audience_offset(locked, ptz_match, candidate)
            if locked.pending_audience_frames < 2:
                continue
            locked.audience_track_id = candidate.subject.track_id
            locked.pending_audience_track_id = None
            locked.pending_audience_frames = 0
            locked.audience_verified = True
            locked.trusted_offset = (locked.audience_offset_x, locked.audience_offset_y)
            used_candidates.add(candidate_index)
            matches[locked.lock_id] = _offset_candidate(
                candidate,
                locked.audience_offset_x,
                locked.audience_offset_y,
            )
        return matches

    @staticmethod
    def _clear_audience_binding(locked: _LockedSubject) -> None:
        locked.audience_track_id = None
        locked.pending_audience_track_id = None
        locked.pending_audience_frames = 0
        locked.audience_offset_x = 0.0
        locked.audience_offset_y = 0.0
        locked.audience_verified = False

    @staticmethod
    def _learn_audience_offset(
        locked: _LockedSubject,
        ptz: _ReferenceCandidate,
        audience: _ReferenceCandidate,
    ) -> None:
        ptz_x, ptz_y = ptz.reference_bounds.center
        audience_x, audience_y = audience.reference_bounds.center
        measured_x = ptz_x - audience_x
        measured_y = ptz_y - audience_y
        alpha = 1.0 if locked.audience_track_id is None else 0.18
        locked.audience_offset_x += (
            measured_x - locked.audience_offset_x
        ) * alpha
        locked.audience_offset_y += (
            measured_y - locked.audience_offset_y
        ) * alpha

    def _match(
        self,
        candidates: list[_ReferenceCandidate],
        *,
        source: str,
        now: float,
    ) -> dict[int, _ReferenceCandidate]:
        pairs: list[tuple[float, int, int]] = []
        single_lock = len(self._locks) == 1
        contested = self._contested_candidates(candidates, now)
        for locked in self._locks:
            predicted = _match_prediction(locked, now)
            elapsed = max(0.0, now - locked.last_seen_monotonic)
            remembered_id = (
                locked.ptz_track_id if source == "ptz" else locked.audience_track_id
            )
            crossing = (
                self.strict_identity and source == "ptz" and now < locked.crossing_until
            )
            own_prediction = predicted
            if crossing:
                predicted = _crossing_prediction(locked, now)
                remembered_id = None
            for candidate_index, candidate in enumerate(candidates):
                distance = min(
                    predicted.center_distance(candidate.reference_bounds),
                    locked.reference_bounds.center_distance(candidate.reference_bounds),
                )
                if (
                    self.strict_identity
                    and source == "ptz"
                    and locked.ptz_track_id is not None
                    and candidate.subject.track_id == locked.ptz_track_id
                    and not _id_still_this_person(locked, candidate, own_prediction, now)
                ):
                    # The PTZ tracker hands a dropped ID to whoever is
                    # nearest its last box: the person missed for one
                    # analysis, or whipped past at a sprint, and the ID
                    # went to someone a fifth of a frame away, or to a
                    # seated woman a third his height (virtual 10-25 P,
                    # 119 s and 142.7 s). An ID is not a person: forget it,
                    # so whoever holds it now is judged as a newcomer.
                    locked.ptz_track_id = None
                    remembered_id = None
                same_source_id = (
                    candidate.subject.track_id == remembered_id
                    and not contested[candidate_index]
                )
                # Grow the reacquisition gate slowly through detector dropouts,
                # while retaining a finite bound that rejects unrelated people.
                maximum = min(
                    0.55 if single_lock else 0.42,
                    self.maximum_match_distance + elapsed * 0.018,
                )
                if same_source_id:
                    maximum = min(0.60, maximum + 0.10)
                iou = predicted.intersection_over_union(candidate.reference_bounds)
                if distance > maximum and iou < 0.03:
                    continue
                if (
                    self.strict_identity
                    and source == "ptz"
                    and not same_source_id
                    and not _plausible_ptz_reacquisition(locked, candidate, distance, now)
                    and not (not single_lock and _revealed_under_their_head(locked, candidate, own_prediction))
                ):
                    continue
                if crossing and not _plausible_after_crossing(locked, candidate, now):
                    continue
                size_error = abs(
                    math.log(
                        max(candidate.reference_bounds.area, 1e-6)
                        / max(predicted.area, 1e-6)
                    )
                )
                id_bonus = 0.10 if same_source_id else 0.0
                if self.strict_identity and source == "ptz":
                    # A remembered ID now on someone clearly shorter has
                    # been handed to the person standing behind them (B
                    # stopping in front of a musician, virtual 11_crowd_duo,
                    # 48 s): it does not outvote the person's real box.
                    id_bonus *= _id_bonus_share(locked, candidate)
                score = (
                    distance
                    + min(1.5, size_error) * 0.035
                    - iou * 0.10
                    - id_bonus
                )
                if (
                    self.strict_identity and source == "ptz" and single_lock
                    and now < locked.crossing_until + _AFTER_CROSSING_SECONDS
                ):
                    # Two people where one was, a moment after they
                    # overlapped: position cannot tell them apart, height
                    # can (the speaker 20% taller than the musician behind
                    # him, virtual 10_crowd_single, 77 s). Only shorter
                    # counts: taller is more of the same person showing,
                    # stepping out from behind the front row (Sunday A).
                    # Only around a crossing: a speaker who sat or bent down
                    # lost the lock to a neighbour of their old height
                    # (Sunday K, 63 s). Groups keep their own geometry
                    # (`_contested_candidates`); height there lost the pair
                    # more often.
                    score += _height_penalty(locked, candidate)
                pairs.append((score, locked.lock_id, candidate_index))

        return {
            lock_id: candidates[candidate_index]
            for lock_id, candidate_index in _best_assignment(pairs).items()
        }

    @staticmethod
    def _update_motion(
        locked: _LockedSubject,
        observed: NormalizedRect,
        now: float,
    ) -> None:
        elapsed = max(1e-3, now - locked.last_seen_monotonic)
        # Measure speed between raw observations. Differencing the smoothed
        # path against a new observation understates a walking subject's speed,
        # because the smoothed point is itself still catching up.
        previous = locked.observed_bounds or locked.reference_bounds
        old_x, old_y = previous.center
        new_x, new_y = observed.center
        measured_x = max(-0.20, min(0.20, (new_x - old_x) / elapsed))
        measured_y = max(-0.20, min(0.20, (new_y - old_y) / elapsed))
        alpha = 0.35
        locked.velocity_x += (measured_x - locked.velocity_x) * alpha
        locked.velocity_y += (measured_y - locked.velocity_y) * alpha
        locked.reference_bounds = _smooth_reference_bounds(
            locked.reference_bounds,
            observed,
        )
        locked.observed_bounds = observed
        locked.last_seen_monotonic = now

    @staticmethod
    def _ptz_candidates(
        snapshot: TrackingSnapshot,
        geometry: Any,
        current_pose: PtzMotorPose,
        now: float,
    ) -> list[_ReferenceCandidate]:
        candidates: list[_ReferenceCandidate] = []
        if snapshot.last_analysis_monotonic <= 0 or now - snapshot.last_analysis_monotonic > 2.0:
            return candidates
        for subject in _currently_observed(
            snapshot.subjects,
            snapshot.last_analysis_monotonic,
        ):
            try:
                bounds = geometry.ptz_rect_to_reference(subject.bounds, current_pose)
                extent = (
                    None if subject.extent is None
                    else geometry.ptz_rect_to_reference(subject.extent, current_pose)
                )
            except ValueError:
                continue
            try:
                frame_height = float(geometry.image_axis_motor_units(current_pose)[1])
            except (ValueError, AttributeError, TypeError):
                frame_height = speed_model.frame_units("tilt", current_pose.zoom)
            candidates.append(_ReferenceCandidate(
                subject, bounds,
                angular_height=0.0 if _feet_from_a_guess(subject) else subject.bounds.height * frame_height,
                reference_extent=extent,
            ))
        return candidates

    @staticmethod
    def _audience_candidates(
        snapshot: TrackingSnapshot,
        relocalization: RelocalizationSnapshot,
        now: float,
    ) -> list[_ReferenceCandidate]:
        candidates: list[_ReferenceCandidate] = []
        if (
            not relocalization.motion_safe
            or snapshot.last_analysis_monotonic <= 0
            or now - snapshot.last_analysis_monotonic > 2.0
        ):
            return candidates
        for subject in _currently_observed(
            snapshot.subjects,
            snapshot.last_analysis_monotonic,
        ):
            try:
                bounds = transform_live_rect_to_reference(
                    subject.bounds,
                    relocalization.live_to_reference,
                    relocalization.live_size,
                    relocalization.reference_size,
                )
            except ValueError:
                continue
            candidates.append(_ReferenceCandidate(subject, bounds))
        return candidates


def _currently_observed(
    subjects: Iterable[TrackedSubject],
    analysis_monotonic: float,
) -> tuple[TrackedSubject, ...]:
    # SubjectAssociator retains missed rectangles briefly. Their timestamp is
    # unchanged, so exclude them here whenever a fresh detector update exists.
    values = tuple(subjects)
    if not values:
        return ()
    observed_at = float(analysis_monotonic or 0.0)
    if observed_at <= 0:
        observed_at = max(item.last_seen_monotonic for item in values)
    return tuple(
        item
        for item in values
        if observed_at - item.last_seen_monotonic <= 0.08
    )


_CONTESTED_DISTANCE = 0.12


def _plausible_ptz_reacquisition(
    locked: _LockedSubject,
    candidate: _ReferenceCandidate,
    distance: float,
    now: float,
) -> bool:
    """Whether a new PTZ detection can be the locked person (strict identity).

    Continuity under the same detector ID is handled by the normal gate. A
    *different* ID must be where this person could have walked since the
    PTZ last saw them, and about their height: a child is roughly half an
    adult's height, which the wide gate (0.55 of the reference frame, size
    barely weighted) never rejected.
    """

    if locked.ptz_seen_monotonic <= 0.0:
        return True
    unseen = max(0.0, now - locked.ptz_seen_monotonic)
    if distance > min(_REACQUIRE_MAXIMUM, _REACQUIRE_BASE + _REACQUIRE_SPEED * unseen):
        return False
    if not _height_consistent(locked, candidate, _REACQUIRE_HEIGHT_RANGE[1]):
        return False
    return True


def _revealed_under_their_head(
    locked: _LockedSubject, candidate: _ReferenceCandidate, predicted: NormalizedRect,
) -> bool:
    """A group member stepping out from behind someone: taller than the
    re-acquisition bound allows, but their head and their centre line are
    where the lock's own are.

    Two people a fifth of a frame apart make every detection contested, so
    the gray jacket's own box, 1.65x taller as he stepped out at arm, had to
    pass the 1.55x height bound and failed; the shawl's lock took it when
    her detection blinked, and her own became a third lock -- a stale group
    member that held the shot wide (virtual 11-01 R, seed 2, 4.6 s).
    """

    box = candidate.reference_bounds
    return (
        abs(box.y - predicted.y) <= _REVEAL_HEAD
        and abs(box.center[0] - predicted.center[0]) <= _REVEAL_HEAD
        and candidate.angular_height >= locked.ptz_reference_height
    )


def _looks_like_id_renewal(
    locked: _LockedSubject,
    candidate: _ReferenceCandidate,
    matches: dict[int, _ReferenceCandidate],
    now: float,
) -> bool:
    """Vision renewed this person's ID: same spot, a moment later, no one near.

    Detector IDs churn at frame edges and in groups; waiting three analyses
    on every renewal drops the person each time. A stranger does not appear
    exactly where the locked person was a fraction of a second ago.
    """

    if locked.ptz_seen_center is None or now - locked.ptz_seen_monotonic > _RENEWAL_WINDOW:
        return False
    if now < locked.crossing_until:
        return False
    cx, cy = candidate.reference_bounds.center
    if math.hypot(cx - locked.ptz_seen_center[0], cy - locked.ptz_seen_center[1]) > _RENEWAL_DISTANCE:
        return False
    if not _height_consistent(locked, candidate, _REACQUIRE_HEIGHT_RANGE[1]):
        return False
    return True


def _plausible_audience_replacement(
    locked: _LockedSubject, candidate: _ReferenceCandidate, now: float,
) -> bool:
    """A blind-time Audience replacement must look like this person, here.

    Live, a child crossing a hidden speaker's spot became her replacement
    (area within 2.7x, motion plausible) and steered the camera 1,600 units.
    """

    if locked.audience_reference_height > 0.0:
        ratio = candidate.reference_bounds.height / locked.audience_reference_height
        if not (_REACQUIRE_HEIGHT_RANGE[0] <= ratio <= _REACQUIRE_HEIGHT_RANGE[1]):
            return False
    if locked.audience_seen_center is not None:
        unseen = max(0.0, now - locked.audience_seen_monotonic)
        cx, cy = candidate.reference_bounds.center
        if math.hypot(cx - locked.audience_seen_center[0], cy - locked.audience_seen_center[1]) > min(
            _REACQUIRE_MAXIMUM, _REACQUIRE_BASE + _REACQUIRE_SPEED * unseen,
        ):
            return False
    return True


def _id_still_this_person(
    locked: _LockedSubject, candidate: _ReferenceCandidate, predicted: NormalizedRect, now: float,
) -> bool:
    """Whether the locked person's own PTZ ID is still on them: not much
    shorter than they are, and their head no further from where it should
    be than they could have gone since the PTZ last saw them.

    Taller is the same person with more of them showing: the gray jacket
    stepping out from behind the front row grew 0.3 -> 0.8 of the frame
    under the same head, and lost his ID to the 2.4x bound and to a centre
    that moved down with his legs -- held on the Audience camera alone, the
    pair's shot stayed wide for 3 minutes (virtual 10-25 R, seed 0, 35 s).
    """

    box = candidate.subject.bounds
    clipped = (
        box.x <= _FRAME_EDGE or box.y <= _FRAME_EDGE
        or box.x + box.width >= 1.0 - _FRAME_EDGE or box.y + box.height >= 1.0 - _FRAME_EDGE
    )
    # A box cut by the frame edge under-reads their height.
    if not clipped and not _height_consistent(locked, candidate, math.inf):
        return False
    if locked.ptz_seen_monotonic <= 0.0:
        return True
    unseen = max(0.0, now - locked.ptz_seen_monotonic)
    dx = candidate.reference_bounds.center[0] - predicted.center[0]
    dy = candidate.reference_bounds.y - predicted.y
    if dx * locked.velocity_x > 0.0:
        # Ahead along their own walk is where a walker's box lands when it
        # widens or the speed estimate trails: the shawl walking out of the
        # pulpit at 0.2/s lost her own ID that way (virtual 10-25 R).
        dx = math.copysign(max(0.0, abs(dx) - abs(locked.velocity_x) * _ID_JUMP_ALONG), dx)
    return math.hypot(dx, dy) <= _ID_JUMP_BASE + _ID_JUMP_SPEED * unseen


def _feet_from_a_guess(subject: TrackedSubject) -> bool:
    """A body box whose feet come from hips the pose did not see.

    Hidden hips are filled in from an offset learned in image units, so at
    another zoom they land far off: behind a lectern at 1365 the shawl's
    hips, learned at 2500, put her feet at twice her height, and when she
    stepped out the real box read as half of her -- someone else -- and her
    lock never took her back (virtual 11-01 R, 186 s). Such a height says
    nothing about the person.
    """

    body = subject.body
    if body is None or body.hip_y is None or "hip_y" not in body.estimated:
        return False
    return body.ankle_y is None or "ankle_y" in body.estimated


def _height_consistent(
    locked: _LockedSubject, candidate: _ReferenceCandidate, upper: float,
) -> bool:
    """Angular height within range, once a few samples define the person."""

    if locked.ptz_height_samples < _HEIGHT_SAMPLES or candidate.angular_height <= 0.0:
        return True
    ratio = candidate.angular_height / max(1e-6, locked.ptz_reference_height)
    return _REACQUIRE_HEIGHT_RANGE[0] <= ratio <= upper


def _shortfall(locked: _LockedSubject, candidate: _ReferenceCandidate) -> float | None:
    """How much shorter (log) the candidate is than the locked person's
    slowly learned height; 0 when taller. None when unknown, or when the box
    is cut at the top or bottom of the frame and so reads short."""

    if (
        locked.ptz_height_samples < _HEIGHT_SAMPLES
        or locked.ptz_slow_height <= 0.0
        or candidate.angular_height <= 0.0
    ):
        return None
    box = candidate.subject.bounds
    if box.y <= _FRAME_EDGE or box.y + box.height >= 1.0 - _FRAME_EDGE:
        return None
    return max(0.0, math.log(locked.ptz_slow_height / candidate.angular_height))


def _height_matches(locked: _LockedSubject, candidate: _ReferenceCandidate) -> bool:
    if _shortfall(locked, candidate) is None:
        return False
    return abs(math.log(candidate.angular_height / locked.ptz_slow_height)) <= _HEIGHT_MATCH


def _height_penalty(locked: _LockedSubject, candidate: _ReferenceCandidate) -> float:
    shortfall = _shortfall(locked, candidate)
    return 0.0 if shortfall is None else _HEIGHT_WEIGHT * min(_HEIGHT_CAP, shortfall)


def _id_bonus_share(locked: _LockedSubject, candidate: _ReferenceCandidate) -> float:
    """All of the remembered-ID bonus within FULL of the person's height,
    none past NONE shorter."""

    shortfall = _shortfall(locked, candidate)
    if shortfall is None:
        return 1.0
    return max(0.0, min(1.0, (_ID_SHARE_NONE - shortfall) / (_ID_SHARE_NONE - _ID_SHARE_FULL)))


def _without_the_audience_below(
    candidates: list[_ReferenceCandidate], locked: Iterable[_ReferenceCandidate] = (),
) -> list[_ReferenceCandidate]:
    """Drop people whose head is below the middle of the tallest person in
    the PTZ shot and who are much shorter: the front row in the foreground.
    Someone seated beside a standing speaker keeps their head near the
    speaker's chest and stays."""

    boxes = [item.subject.bounds for item in (*candidates, *locked)]
    if not boxes:
        return candidates
    tallest = max(boxes, key=lambda box: box.height)
    below = tallest.y + tallest.height * _AUDIENCE_HEAD_BELOW
    return [
        item
        for item in candidates
        if not (
            item.subject.bounds.y > below
            and item.subject.bounds.height < tallest.height * _AUDIENCE_HEIGHT
        )
    ]


def _offset_consistent(
    locked: _LockedSubject, ptz: _ReferenceCandidate, audience: _ReferenceCandidate,
) -> bool:
    """A new Audience binding must need about the offset this person had."""

    if locked.trusted_offset is None:
        return True
    ptz_x, ptz_y = ptz.reference_bounds.center
    audience_x, audience_y = audience.reference_bounds.center
    return math.hypot(
        (ptz_x - audience_x) - locked.trusted_offset[0],
        (ptz_y - audience_y) - locked.trusted_offset[1],
    ) <= _OFFSET_CONTINUITY


def _crossing_prediction(locked: _LockedSubject, now: float) -> NormalizedRect:
    anchor = locked.crossing_anchor or locked.reference_bounds
    elapsed = min(2.0, max(0.0, now - locked.crossing_started))
    vx, vy = locked.crossing_velocity
    return NormalizedRect(
        anchor.x + vx * elapsed, anchor.y + vy * elapsed, anchor.width, anchor.height,
    ).clamped()


def _plausible_after_crossing(
    locked: _LockedSubject, candidate: _ReferenceCandidate, now: float,
) -> bool:
    predicted = _crossing_prediction(locked, now)
    elapsed = max(0.0, now - locked.crossing_started)
    if predicted.center_distance(candidate.reference_bounds) > (
        _CROSSING_BASE + _CROSSING_SPEED * elapsed
    ):
        return False
    if not _height_consistent(locked, candidate, _CROSSING_SWELL):
        return False
    return True


# A detection overlapping the locked one, or the locked box growing this much
# at once, means someone is crossing in front.
_CROSSING_OVERLAP = 0.15
_CROSSING_SWELL = 1.35
_CROSSING_NEARBY = 0.12
_CROSSING_HOLD_SECONDS = 0.8
_CROSSING_BASE = 0.06
_CROSSING_SPEED = 0.08
_HEIGHT_GRADUAL = 0.10

# Strict PTZ re-acquisition, in reference-frame units (the Audience view
# spans the sanctuary; a brisk walk is ~0.1 of it per second).
_REACQUIRE_BASE = 0.12
_REACQUIRE_SPEED = 0.12
_REACQUIRE_MAXIMUM = 0.40
_REACQUIRE_HEIGHT_RANGE = (0.65, 1.55)
_REACQUIRE_CONFIRMATIONS = 3
_REACQUIRE_VELOCITY_MISMATCH = 0.10
# How fast someone unseen may have slowed (reference units/s per s), up to
# stopping from a sprint (~0.2).
_REACQUIRE_SPEED_CHANGE = 0.15
_REACQUIRE_SPEED_CHANGE_MAX = 0.15
_REACQUIRE_WITNESS_DISTANCE = 0.06
_WITNESS_AGE = 0.6
_REACQUIRE_UNWITNESSED_DISTANCE = 0.15
_OFFSET_CONTINUITY = 0.05
_RENEWAL_WINDOW = 0.35
_RENEWAL_DISTANCE = 0.05
_SETTLED_SECONDS = 2.0
_SETTLED_SPEED = 0.08
_HEIGHT_SAMPLES = 4
# How far the locked person's own ID may move from where they should be, in
# reference units: a sprint is ~0.2/s, an ID handed to a neighbour jumps
# 0.08 in one analysis.
_ID_JUMP_BASE = 0.05
# A revealed body keeps the head within this of where it was.
_REVEAL_HEAD = 0.02
_ID_JUMP_SPEED = 0.25
_ID_JUMP_ALONG = 0.5
_FRAME_EDGE = 0.01
# Identity by height (strict, PTZ). The slow height has a time constant of
# about 4 s at 12 analyses a second.
_SLOW_HEIGHT_ALPHA = 0.02
# Around a crossing a lone lock's match costs this much per unit of log
# height shortfall, up to CAP: 20% shorter costs ~0.055.
_HEIGHT_WEIGHT = 0.25
_HEIGHT_CAP = 0.5
# Height agreeing within this (log) excuses a stale speed after a crossing.
_HEIGHT_MATCH = 0.12
_AFTER_CROSSING_SECONDS = 1.0
_ID_SHARE_FULL = 0.08
_ID_SHARE_NONE = 0.20
# Arm-time roster: a head below this fraction of the tallest person's box,
# on someone shorter than this fraction of them, is the audience in front.
_AUDIENCE_HEAD_BELOW = 0.5
_AUDIENCE_HEIGHT = 0.6


def _best_assignment(pairs: list[tuple[float, int, int]]) -> dict[int, int]:
    """Lowest total cost pairing of locks to candidates.

    Greedy assignment takes each best pair in turn, which can spend the only
    good candidate on the lock that happens to sort first and leave a second
    lock to take something implausible. The numbers here are tiny -- at most a
    handful of locks against a handful of detections -- so the exact answer is
    affordable, with a greedy fallback if a crowded wide view ever makes the
    search large.
    """

    if not pairs:
        return {}
    options: dict[int, list[tuple[float, int]]] = {}
    for score, lock_id, candidate_index in sorted(pairs):
        options.setdefault(lock_id, []).append((score, candidate_index))
    lock_ids = sorted(options)
    # With N locks, at most N-1 better candidates can be occupied by another
    # lock. Keep N choices so trimming cannot reduce the number of matches.
    trimmed = {lock_id: options[lock_id][:len(lock_ids)] for lock_id in lock_ids}
    combinations = 1
    for lock_id in lock_ids:
        combinations *= len(trimmed[lock_id]) + 1
    if len(lock_ids) > 5 or combinations > 4096:
        return _greedy_assignment(pairs)

    best: tuple[float, dict[int, int]] | None = None

    def search(index: int, used: set[int], cost: float, chosen: dict[int, int]) -> None:
        nonlocal best
        # First retain as many gated identities as possible, then minimize
        # their total cost. An unmatched person must not be a free alternative
        # to a valid positive-cost match. Scores can also be negative, so a
        # partial cost cannot safely prune a branch.
        if best is not None and len(chosen) + len(lock_ids) - index < len(best[1]):
            return
        if index == len(lock_ids):
            if chosen and (
                best is None
                or len(chosen) > len(best[1])
                or (len(chosen) == len(best[1]) and cost < best[0])
            ):
                best = (cost, dict(chosen))
            return
        lock_id = lock_ids[index]
        for score, candidate_index in trimmed[lock_id]:
            if candidate_index in used:
                continue
            chosen[lock_id] = candidate_index
            used.add(candidate_index)
            search(index + 1, used, cost + score, chosen)
            used.discard(candidate_index)
            chosen.pop(lock_id, None)
        # A lock with no free candidate simply goes unmatched this frame.
        search(index + 1, used, cost, chosen)

    search(0, set(), 0.0, {})
    return {} if best is None else best[1]


def _greedy_assignment(pairs: list[tuple[float, int, int]]) -> dict[int, int]:
    selected_locks: set[int] = set()
    selected_candidates: set[int] = set()
    matches: dict[int, int] = {}
    for _score, lock_id, candidate_index in sorted(pairs):
        if lock_id in selected_locks or candidate_index in selected_candidates:
            continue
        selected_locks.add(lock_id)
        selected_candidates.add(candidate_index)
        matches[lock_id] = candidate_index
    return matches


def _match_prediction(locked: _LockedSubject, now: float) -> NormalizedRect:
    """Where this lock's person should be now, for matching purposes only.

    `reference_bounds` is deliberately smoothed so composition does not jitter,
    which means it trails a walking subject. Extrapolating from that lagging
    point puts the prediction short of where the person actually is -- and when
    two people cross, "short" lands squarely on the one coming the other way,
    so the locks swap. Predicting from the last raw observation instead keeps
    the smoothing where it belongs without paying for it in identity.
    """

    basis = locked.observed_bounds
    if basis is None:
        return _predicted_bounds(locked, now)
    elapsed = min(2.0, max(0.0, now - locked.last_seen_monotonic))
    return NormalizedRect(
        basis.x + locked.velocity_x * elapsed,
        basis.y + locked.velocity_y * elapsed,
        basis.width,
        basis.height,
    ).clamped()


def _predicted_bounds(locked: _LockedSubject, now: float) -> NormalizedRect:
    elapsed = min(2.0, max(0.0, now - locked.last_seen_monotonic))
    return NormalizedRect(
        locked.reference_bounds.x + locked.velocity_x * elapsed,
        locked.reference_bounds.y + locked.velocity_y * elapsed,
        locked.reference_bounds.width,
        locked.reference_bounds.height,
    ).clamped()


def _audience_coast_target(
    locked: _LockedSubject,
    now: float,
) -> SubjectReferenceTarget | None:
    """Briefly coast a proven wide-camera identity through detector misses.

    Apple Vision regularly misses a distant walking person for one to several
    wide-camera frames. A short, velocity-limited prediction is safer than
    stopping at the PTZ edge: it gives the camera time to bring that same
    person back into its authoritative close view. The prediction is only
    available after a simultaneous PTZ/Audience observation established the
    cross-camera identity, and it expires before it can wander across the
    room.
    """

    elapsed = max(0.0, now - locked.last_seen_monotonic)
    if locked.audience_track_id is None or elapsed > 1.5:
        return None
    speed = math.hypot(locked.velocity_x, locked.velocity_y)
    if speed < 0.004:
        return None
    return SubjectReferenceTarget(
        lock_id=locked.lock_id,
        bounds=_predicted_bounds(locked, now),
        confidence=max(0.25, 0.55 - elapsed * 0.16),
        source="audience",
    )


def _subject_anchor(bounds: NormalizedRect) -> tuple[float, float]:
    """Use the lower body as the most viewpoint-stable person landmark."""

    return (
        bounds.x + bounds.width / 2.0,
        bounds.y + bounds.height * 0.88,
    )


def _anchor_distance(left: NormalizedRect, right: NormalizedRect) -> float:
    left_x, left_y = _subject_anchor(left)
    right_x, right_y = _subject_anchor(right)
    return math.hypot(left_x - right_x, left_y - right_y)


def _cross_view_compatible(
    ptz: _ReferenceCandidate,
    audience: _ReferenceCandidate,
) -> bool:
    # Both candidates have already been projected into the same calibrated
    # reference canvas. The lower-body gate accommodates modest parallax while
    # rejecting congregation detections elsewhere in the wide frame.
    return _anchor_distance(ptz.reference_bounds, audience.reference_bounds) <= 0.13


def _offset_candidate(
    candidate: _ReferenceCandidate,
    offset_x: float,
    offset_y: float,
) -> _ReferenceCandidate:
    bounds = candidate.reference_bounds
    extent = candidate.reference_extent
    return _ReferenceCandidate(
        candidate.subject,
        NormalizedRect(
            bounds.x + offset_x,
            bounds.y + offset_y,
            bounds.width,
            bounds.height,
        ),
        candidate.angular_height,
        None if extent is None else NormalizedRect(
            extent.x + offset_x, extent.y + offset_y, extent.width, extent.height,
        ),
    )


def _audience_motion_plausible(
    locked: _LockedSubject,
    candidate: _ReferenceCandidate,
    now: float,
) -> bool:
    elapsed = max(0.0, now - locked.last_seen_monotonic)
    predicted = _predicted_bounds(locked, now)
    # At the normal 4 fps cadence this admits purposeful walking but rejects
    # the large single-frame jumps produced when a wide-view detector ID is
    # reassigned to somebody in the congregation.
    maximum = min(0.18, 0.045 + elapsed * 0.10)
    return _anchor_distance(predicted, candidate.reference_bounds) <= maximum


def _area_log_error(left: NormalizedRect, right: NormalizedRect) -> float:
    return abs(
        math.log(max(right.area, 1e-6) / max(left.area, 1e-6))
    )


def _smooth_reference_bounds(
    previous: NormalizedRect,
    observed: NormalizedRect,
) -> NormalizedRect:
    # Matching needs responsiveness to a walking subject, but a modest size
    # filter prevents body-pose envelope changes from looking like teleporting.
    alpha = 0.62
    return NormalizedRect(
        previous.x + (observed.x - previous.x) * alpha,
        previous.y + (observed.y - previous.y) * alpha,
        previous.width + (observed.width - previous.width) * 0.35,
        previous.height + (observed.height - previous.height) * 0.35,
    ).clamped()


def _filtered_snapshot(
    snapshot: TrackingSnapshot,
    subjects: Iterable[TrackedSubject],
) -> TrackingSnapshot:
    return replace(snapshot, subjects=tuple(subjects))


def _matched_snapshot(
    snapshot: TrackingSnapshot,
    matches: dict[int, _ReferenceCandidate],
) -> TrackingSnapshot:
    subjects = [
        replace(candidate.subject, track_id=lock_id, selected=True)
        for lock_id, candidate in sorted(matches.items())
    ]
    return _filtered_snapshot(snapshot, subjects)
