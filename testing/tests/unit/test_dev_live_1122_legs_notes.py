"""Dev on the first live run of the merged tracking (2026-11-22).

"the motion is much jerkier than it was in the testing environment" and
"it keeps zooming out and staying zoomed". A speaker in a long coat and sari
stood beside the lectern in full view. Vision found her ankles on half the
analyses at most, and none for 5 s once she stood still; the box then ended
at her hips, which read as a lectern. The preacher view came on, and its
box -- cut where she was last visible -- jumped between 0.47 and 0.85 of the
frame on every ankle flicker: the zoom and tilt chased it, and the
wider-at-once rule ratcheted the shot out.
"""
from __future__ import annotations

import json
from pathlib import Path

from production_hub.tracking.models import BodyAnchors, NormalizedRect, TrackedSubject, TrackingSnapshot
from production_hub.tracking.ptz_automation import (
    _cut_at_lectern,
    _LegsVisibility,
    _StatureMemory,
    _widened_to_extent,
    _with_body_boxes,
)
from production_hub.video.models import VideoSourceKey

FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "tracking" / "live_20261122_sari_beside_lectern.json"
_NAMES = {"headX": "head_x", "headY": "head_y", "headTop": "head_top", "shoulderX": "shoulder_x",
          "shoulderY": "shoulder_y", "hipX": "hip_x", "hipY": "hip_y", "ankleX": "ankle_x", "ankleY": "ankle_y"}


def _snapshot(bounds, body: BodyAnchors) -> TrackingSnapshot:
    subject = TrackedSubject(1, NormalizedRect(*bounds), .8, True, 20, 0.0, body=body)
    snapshot = TrackingSnapshot(VideoSourceKey.PTZ, subjects=(subject,))
    return _widened_to_extent(_with_body_boxes(snapshot, podium=False, full_width=False))


def _live():
    doc = json.loads(FIXTURE.read_text())
    for row in doc["analyses"]:
        body = BodyAnchors(**{_NAMES[key]: value for key, value in row["body"].items()},
                           estimated=frozenset(_NAMES.get(name, name) for name in row["estimated"]))
        yield doc, row, _snapshot(row["bounds"], body)


def _person(*, ankles: bool, bottom: float) -> TrackingSnapshot:
    body = BodyAnchors(head_x=.53, head_y=.18, head_top=.10, shoulder_x=.53, shoulder_y=.29,
                       hip_x=.53, hip_y=.47, ankle_x=.53 if ankles else None, ankle_y=.95 if ankles else None)
    return _snapshot((.44, .12, .18, bottom - .12), body)


def test_the_recorded_sari_is_not_a_lectern_but_the_recorded_lectern_is():
    legs = _LegsVisibility()
    behind, beside = [], []
    for doc, row, snapshot in _live():
        hidden = legs.update(snapshot, 1000.0 + row["t"])
        if 3.0 <= row["t"] <= doc["lectern_until"]:
            behind.append(hidden)
        elif row["t"] >= doc["beside_from"]:
            beside.append(hidden)
    assert behind and all(behind)
    assert beside and not any(beside)


def test_the_recorded_run_frames_a_steady_height():
    # Body boxes as the automation frames them: the preacher view's cut held
    # steady, off it the stature. Frame to frame, the live run jumped by more
    # than 0.15 of the frame 33 times in 75 s.
    legs, stature = _LegsVisibility(), _StatureMemory()
    heights = []
    for _doc, row, snapshot in _live():
        now = 1000.0 + row["t"]
        podium = bool(legs.update(snapshot, now))
        snapshot = stature.steady(snapshot, row["zoom"], now, podium=podium)
        if podium:
            snapshot = stature.steady_cut(_cut_at_lectern(snapshot), row["zoom"], now)
        heights.append(snapshot.subjects[0].bounds.height)
    jumps = sum(abs(b - a) > .15 for a, b in zip(heights, heights[1:]))
    assert jumps <= 2


def test_ankles_seen_on_and_off_keep_the_legs_visible():
    # Four seconds of the sari standing still: no ankles at all.
    legs = _LegsVisibility()
    states = [legs.update(_person(ankles=k % 3 == 0, bottom=.98 if k % 3 == 0 else .50), 10 + k / 8)
              for k in range(16)]
    states += [legs.update(_person(ankles=False, bottom=.50), 12 + k / 8) for k in range(40)]
    assert not any(states)


def test_a_lectern_still_brings_the_preacher_view_once_it_holds():
    legs = _LegsVisibility()
    states = [legs.update(_person(ankles=False, bottom=.50), 10 + k / 8) for k in range(40)]
    assert states[0] is False and not any(states[:16])  # 2 s: not yet
    assert all(states[24:])  # from 3 s on: the preacher view


def test_feet_seen_twice_leave_the_preacher_view_at_once_but_one_glimpse_does_not():
    legs = _LegsVisibility()
    for k in range(40):
        legs.update(_person(ankles=False, bottom=.50), 10 + k / 8)
    assert legs.update(_person(ankles=True, bottom=.98), 15.0) is True  # one glimpse
    assert legs.update(_person(ankles=False, bottom=.50), 15.125) is True
    assert legs.update(_person(ankles=True, bottom=.98), 15.25) is False  # confirmed


def test_the_preacher_view_box_does_not_follow_an_ankle_flicker():
    stature = _StatureMemory()
    heights = []
    for k in range(24):
        snapshot = _person(ankles=k % 2 == 0, bottom=.97 if k % 2 == 0 else .59)
        heights.append(stature.steady_cut(_cut_at_lectern(snapshot), 3000, 10 + k / 8).subjects[0].bounds.height)
    late = heights[8:]
    assert max(late) - min(late) < .1
