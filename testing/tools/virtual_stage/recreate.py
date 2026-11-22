"""Recreate recorded live tests as virtual-stage scenes, people only.

  python3 -m testing.tools.virtual_stage.recreate [--date 20261025]

For each armed stretch of a live test (the telemetry's armed segments), the
fixed Audience camera's detections say where everyone really was. This turns
them into a scene:

1. Audience detections come from the telemetry (exact times, ~4/s); boxes
   that cannot be a person (wider than tall, huge) are dropped.
2. Who is who: every Audience track is matched by colour histogram (torso
   region, sampled from the diagnostic recording's Audience video) against
   the cast's cut-outs of the people in that test. The live lock's own
   "speaker" label is not trusted for identity: it switched people live.
3. Where: each box is placed on the floor through the Audience camera fitted
   to the real one (fit_room.py): by the feet if the box is a whole standing
   person, by the head top at the person's height if it is cut (pulpit,
   upper-body detection), or as seated if it is a short, wide, still box.
4. Paths are median-smoothed; a gap of more than 8 s that ends 2 m away hides
   the person (they left), shorter or nearer gaps interpolate, and walking/standing/seated is read from
   speed and pose.

The PTZ is NOT replayed: the scene starts from the operator's shot at arm
time (the real actualPose then) and the tracking under test does the rest.
The real camera's pose track is stored as ``reference`` for comparison and
scoring only; nothing feeds it to the tracking.
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from testing.tools.virtual_stage.cast import load_cast
from testing.tools.virtual_stage.optics import AUDIENCE
from testing.tools.virtual_stage.paths import PEOPLE_DIR, RECORDINGS_ROOT, REPO_ROOT, SCENES_DIR
from testing.tools.virtual_stage.venue import VENUE

OUTPUTS = REPO_ROOT / "testing" / "benchmarks" / "outputs"
LEAD = 4.0          # seconds of scene before the arm (warm-up, as live)
GAP_HIDE = 8.0      # unseen this long and this far: they left (a door); else they walked between
GAP_HIDE_DISTANCE = 2.0

# One entry per test day: telemetry, recording, which cast members took part,
# the code that ran live.
SESSIONS = {
    "20261025": {
        "telemetry": OUTPUTS / "ptz-telemetry-20261025-live.jsonl",
        "recording": "20261025-134600-540340",
        "people": {"gray_jacket": 1.78, "shawl": 1.60},
        "code": "749e7b1",
        "names": ["P", "Q", "R"],
    },
}


def ts(stamp: str) -> float:
    return datetime.fromisoformat(stamp).timestamp()


def armed_segments(rows: list[dict], minimum: float = 10.0) -> list[tuple[float, float]]:
    segments, start, last = [], None, None
    for row in rows:
        armed = bool((row.get("automation") or {}).get("armed"))
        t = ts(row["wall_utc"])
        if armed and start is None:
            start = t
        if not armed and start is not None:
            segments.append((start, last))
            start = None
        last = t
    if start is not None:
        segments.append((start, last))
    return [s for s in segments if s[1] - s[0] >= minimum]


# --- appearance -------------------------------------------------------------------


def histogram(bgr: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    h = cv2.calcHist([hsv], [0, 1, 2], mask, [12, 4, 4], [0, 180, 0, 256, 0, 256])
    return cv2.normalize(h, None).flatten()


def torso(image: np.ndarray, box) -> np.ndarray | None:
    H, W = image.shape[:2]
    x, y, w, h = box
    x0, x1 = int((x + 0.2 * w) * W), int((x + 0.8 * w) * W)
    y0, y1 = int((y + 0.12 * h) * H), int((y + 0.7 * h) * H)
    if x1 - x0 < 4 or y1 - y0 < 6:
        return None
    return image[max(0, y0):y1, max(0, x0):x1]


def sprite_histograms(actor: str) -> list[np.ndarray]:
    cast = load_cast()
    ids = set()
    for group in ("stand", "walk", "gesture", "reference"):
        ids.update(cast["actors"].get(actor, {}).get(group, []))
    out = []
    for sid in ids:
        image = cv2.imread(str(PEOPLE_DIR / f"{sid}.png"), cv2.IMREAD_UNCHANGED)
        if image is None:
            continue
        h = image.shape[0]
        region = image[int(0.15 * h):int(0.65 * h)]
        out.append(histogram(region[:, :, :3], (region[:, :, 3] > 128).astype(np.uint8)))
    return out


def _distance(a: list[np.ndarray], b: list[np.ndarray]) -> float:
    return float(np.median([cv2.compareHist(x, y, cv2.HISTCMP_BHATTACHARYYA) for x in a for y in b]))


def cluster_identities(features: dict, spans: dict, actors: list[str]) -> dict:
    """{track id: (actor, {actor: distance})} with cannot-link for co-visible tracks."""
    clusters = [{"tracks": [tid], "hists": list(h), "span": dict(spans[tid])} for tid, h in features.items()]

    def apart(a: dict, b: dict) -> int:
        """Moments both were seen, well apart: two different people (a tracker
        hand-over overlaps two IDs on one person for a moment, side by side)."""
        return sum(1 for t in a.keys() & b.keys() if math.dist(a[t], b[t]) > 0.05)
    while len(clusters) > len(actors):
        best = None
        for i in range(len(clusters)):
            for j in range(i + 1, len(clusters)):
                a, b = clusters[i], clusters[j]
                if apart(a["span"], b["span"]) > 6:   # 1.5 s side by side; a stale tail is not a person
                    continue   # seen together: two people
                d = _distance(a["hists"][::3], b["hists"][::3])
                if best is None or d < best[0]:
                    best = (d, i, j)
        if best is None or best[0] > 0.85:
            break
        _, i, j = best
        a, b = clusters[i], clusters.pop(j)
        a["tracks"] += b["tracks"]
        a["hists"] += b["hists"]
        a["span"].update(b["span"])
    # The biggest groups are the people; a leftover joins whichever person it
    # never contradicts and looks most like, or is dropped as noise.
    clusters.sort(key=lambda c: -len(c["span"]))
    keep, rest = clusters[: len(actors)], clusters[len(actors):]
    for extra in rest:
        options = [(_distance(extra["hists"], c["hists"][::3]), i) for i, c in enumerate(keep)
                   if apart(extra["span"], c["span"]) <= 2]
        if options and min(options)[0] < 0.9:
            c = keep[min(options)[1]]
            c["tracks"] += extra["tracks"]
            c["hists"] += extra["hists"]
            c["span"].update(extra["span"])
    refs = {actor: sprite_histograms(actor) for actor in actors}
    scores = [{a: _distance(c["hists"][::2], refs[a]) if refs[a] else 1.0 for a in actors} for c in keep]
    best_total, best_assign = None, None
    from itertools import permutations
    for order in permutations(actors, len(keep)):
        total = sum(s[a] for s, a in zip(scores, order))
        if best_total is None or total < best_total:
            best_total, best_assign = total, order
    identity = {}
    for cluster, actor, score in zip(keep, best_assign or (), scores):
        for tid in cluster["tracks"]:
            identity[tid] = (actor, score)
    return identity


def classify_sprites(recording: str, actors: list[str]) -> dict[str, list[str]]:
    """Group a recording's full-body cut-outs by the nearest cast member."""
    refs = {actor: sprite_histograms(actor) for actor in actors}
    groups = {actor: [] for actor in refs}
    for meta_path in sorted(PEOPLE_DIR.glob(f"{recording}-ptz-*.json")):
        meta = json.loads(meta_path.read_text())
        image = cv2.imread(str(PEOPLE_DIR / meta["file"]), cv2.IMREAD_UNCHANGED)
        if image is None or not meta["full_body"] or meta["size"][1] < 220 or meta["touches_edge"]:
            continue
        h = image.shape[0]
        region = image[int(0.15 * h):int(0.65 * h)]
        hist = histogram(region[:, :, :3], (region[:, :, 3] > 128).astype(np.uint8))
        scores = {a: min(cv2.compareHist(r, hist, cv2.HISTCMP_BHATTACHARYYA) for r in rs) for a, rs in refs.items() if rs}
        best = min(scores, key=scores.get)
        others = [v for a, v in scores.items() if a != best]
        if scores[best] < 0.5 and (not others or min(others) - scores[best] > 0.08):
            groups[best].append(meta["id"])
    return groups


class VideoClock:
    """The diagnostic recording stamps 30 fps but delivers ~10 unevenly; frame
    times are spread linearly over the manifest's start/end (±1-2 s)."""

    def __init__(self, recording: str, camera: str = "audience") -> None:
        folder = RECORDINGS_ROOT / recording
        manifest = json.loads((folder / "manifest.json").read_text())
        self.start, self.end = ts(manifest["started_at"]), ts(manifest["ended_at"])
        self.capture = cv2.VideoCapture(str(folder / manifest["files"][camera]))
        self.count = int(self.capture.get(cv2.CAP_PROP_FRAME_COUNT))

    def frame(self, t: float):
        k = int((t - self.start) / (self.end - self.start) * self.count)
        if not 0 <= k < self.count:
            return None
        self.capture.set(cv2.CAP_PROP_POS_FRAMES, k)
        ok, image = self.capture.read()
        return image if ok else None


# --- geometry -----------------------------------------------------------------------


def _surface_hit(u: float, v: float, *, height: float = 0.0) -> np.ndarray | None:
    """First point along the Audience ray through (u, v) that is ``height``
    above the walkable surface under it."""
    view = AUDIENCE.view()
    origin = np.asarray(view.position, float)
    d = view.ray(u, v)
    for t in np.arange(1.0, 30.0, 0.02):
        p = origin + d * t
        if abs(p[0]) > 6.5 or p[2] < -6.0:
            return None
        if p[1] <= VENUE.floor_height(p[0], p[2]) + height:
            return p
    return None


# Vision's person boxes start a little above the head and end at the ankles:
# against the fitted camera, real full-body boxes of the 2026-10-25 speakers sit
# this much (normalised height) above where a 1.6-1.78 m person's head top and
# soles project.
BOX_TOP_TO_HEAD = 0.028
BOX_BOTTOM_TO_FEET = 0.022
ROOM_X = (-5.2, 5.2)
PULPIT_STAND_Z = -1.95


def place(box, height: float, *, seated_ok: bool = True) -> tuple[float, float, str, float] | None:
    """(x, z, posture, error) when the box shows the feet; None when it does not.

    A head on the platform is at about the Audience camera's height, so the
    head top alone says nothing about depth; only a box that reaches the floor
    places someone. Cut boxes are placed later from the person's known depth.
    """
    view = AUDIENCE.view()
    x, y, w, h = box
    cx, top, bottom = x + w / 2, y + BOX_TOP_TO_HEAD, y + h + BOX_BOTTOM_TO_FEET
    feet = _surface_hit(cx, bottom)
    if feet is None:
        return None
    floor = VENUE.floor_height(feet[0], feet[2])
    span = max(bottom - top, 1e-3)
    best = None
    postures = (("stand", height), ("seated", 0.8 * height)) if seated_ok and h < 2.2 * w else (("stand", height),)
    for posture, head_height in postures:
        head = view.project([feet[0], floor + head_height, feet[2]])[0]
        error = abs(head[1] - top) / span + (0.08 if posture == "seated" else 0.0)
        if best is None or error < best[3]:
            best = (float(np.clip(feet[0], *ROOM_X)), float(feet[2]), posture, error)
    return best if best[3] < 0.22 else None


def place_seated(box, height: float) -> tuple[float, float] | None:
    """A person sitting in a pew: the head top at seated height fixes them (the
    pew hides the rest); snapped to the nearest pew row."""
    from testing.tools.virtual_stage.venue import PEW_FIRST, PEW_SPACING
    view = AUDIENCE.view()
    x, y, w, h = box
    origin = np.asarray(view.position, float)
    d = view.ray(x + w / 2, y + BOX_TOP_TO_HEAD)
    head = 0.45 + 0.52 * height
    if d[1] >= 0:
        return None
    t = (head - origin[1]) / d[1]
    px, pz = origin[0] + d[0] * t, origin[2] + d[2] * t
    if pz > PEW_FIRST - 0.4:
        row = max(0, round((pz - PEW_FIRST - 0.22) / PEW_SPACING))
        pz = PEW_FIRST + row * PEW_SPACING + 0.22
    return float(np.clip(px, *ROOM_X)), float(pz)


def place_at_depth(box, z: float) -> float:
    """x of a cut box's person, given how deep they stand."""
    view = AUDIENCE.view()
    x, y, w, h = box
    origin = np.asarray(view.position, float)
    d = view.ray(x + w / 2, y + h / 2)
    t = (z - origin[2]) / d[2]
    return float(np.clip(origin[0] + d[0] * t, *ROOM_X))


def _pulpit_span() -> tuple[float, float, float]:
    """Audience-image x span and top v of the pulpit (a cut box there is behind it)."""
    view = AUDIENCE.view()
    from testing.tools.virtual_stage.venue import DECK, PULPIT_HALF, PULPIT_HEIGHT, PULPIT_Z
    left = view.project([-PULPIT_HALF - 0.26, DECK + PULPIT_HEIGHT, PULPIT_Z])[0]
    right = view.project([PULPIT_HALF + 0.26, DECK + PULPIT_HEIGHT, PULPIT_Z])[0]
    return left[0], right[0], left[1]


# --- recreation ----------------------------------------------------------------------


def _median(values, k):
    out = []
    for i in range(len(values)):
        window = values[max(0, i - k // 2): i + k // 2 + 1]
        out.append(float(np.median(window)))
    return out


def analyze(start: float, end: float, rows: list[dict], video: VideoClock) -> dict:
    """Audience analyses for one armed stretch, split into track segments with appearance."""
    t0 = start - LEAD
    window = [r for r in rows if t0 - 0.5 <= ts(r["wall_utc"]) <= end + 0.5]
    # Audience analyses, deduplicated by sequence.
    analyses, last = [], None
    for r in window:
        a = r["tracking"]["audience"]
        if a.get("analyzedSequence") == last:
            continue
        last = a.get("analyzedSequence")
        subjects = []
        for s in a.get("subjects", []):
            b = s["bounds"]
            box = (b["x"], b["y"], b["width"], b["height"])
            if b["width"] > 0.12 or b["height"] < 0.03 or b["height"] < 0.9 * b["width"]:
                continue   # not a person (piano, a pew end, a merged blob)
            subjects.append((s["id"], box))
        analyses.append((ts(r["wall_utc"]) - t0, subjects))
    # Identity per Audience track. Tracks seen at the same moment are
    # different people; the rest merge by appearance (Audience-video crops,
    # same camera, so colours compare) until there are as many groups as
    # people in the test. Only then are groups named, by which cast member's
    # cut-outs each looks more like, relative to the other.
    # Vision's tracker can hand an ID from one person to another, so a track
    # is split wherever its box jumps or it pauses; segments are the units.
    raw_tracks: dict[int, list] = {}
    for t, subjects in analyses:
        for tid, box in subjects:
            raw_tracks.setdefault(tid, []).append((t, box))
    # Two people passing close can swap IDs without any jump, so a track is
    # also split when someone else's box comes within reach of it.
    close: dict[int, set] = {}
    for t, subjects in analyses:
        centres = [(tid, (b[0] + b[2] / 2, b[1] + b[3] / 2)) for tid, b in subjects]
        for tid, c in centres:
            if any(other != tid and math.dist(c, d) < 0.035 for other, d in centres):
                close.setdefault(tid, set()).add(round(t, 3))
    tracks: dict[str, list] = {}
    segment_of: dict[tuple, str] = {}
    for tid, seen in raw_tracks.items():
        part, prev, was_close = 0, None, False
        for t, box in seen:
            centre = (box[0] + box[2] / 2, box[1] + box[3] / 2)
            is_close = round(t, 3) in close.get(tid, ())
            if prev is not None and (t - prev[0] > 1.0 or math.dist(centre, prev[1]) > 0.05 or is_close != was_close):
                part += 1
            key = f"{tid}.{part}"
            tracks.setdefault(key, []).append((t, box))
            segment_of[(round(t, 3), tid)] = key
            prev, was_close = (t, centre), is_close
    features, spans = {}, {}
    for tid, seen in tracks.items():
        if len(seen) < 2:
            continue
        hists = []
        for t, box in seen[:: max(1, len(seen) // 14)]:
            image = video.frame(t0 + t)
            region = None if image is None else torso(image, box)
            if region is not None:
                hists.append(histogram(region))
        if hists:
            features[tid] = hists
            spans[tid] = {round(t, 2): (box[0] + box[2] / 2, box[1] + box[3] / 2) for t, box in seen}
    return {"t0": t0, "start": start, "end": end, "window": window, "analyses": analyses,
            "segment_of": segment_of, "features": features, "spans": spans}


def classify_segments(features: dict, spans: dict, refs: dict[str, list]) -> dict:
    """Each segment to the person whose Audience-camera crops it looks most like;
    two segments seen apart at the same moment cannot be the same person, so the
    less certain of a clashing pair takes the other name."""
    def apart(a, b):
        return sum(1 for t in a.keys() & b.keys() if math.dist(a[t], b[t]) > 0.05)

    scores = {k: {a: _distance(h, r) for a, r in refs.items()} for k, h in features.items()}
    label = {k: min(s, key=s.get) for k, s in scores.items()}
    margin = {k: abs(s[list(refs)[0]] - s[list(refs)[-1]]) for k, s in scores.items()}
    keys = sorted(features, key=lambda k: -margin[k])
    for _ in range(3):
        for i, a in enumerate(keys):
            for b in keys[i + 1:]:
                if label[a] == label[b] and apart(spans[a], spans[b]) > 2:
                    others = [x for x in refs if x != label[b]]
                    if others:
                        label[b] = others[0]
    return {k: (label[k], scores[k]) for k in features}


def build(session_id: str, name: str, ctx: dict, identity: dict, session: dict, labels: dict) -> dict:
    t0, start, end = ctx["t0"], ctx["start"], ctx["end"]
    window, analyses, segment_of = ctx["window"], ctx["analyses"], ctx["segment_of"]
    # Positions per person: boxes that reach the floor place them; cut boxes
    # (pulpit, upper-body detection) take the depth of the nearest placed
    # moment within 8 s, or stand behind the pulpit when that is where they are.
    pl, pr, ptop = _pulpit_span()
    raw: dict[str, list] = {actor: [] for actor in session["people"]}
    for t, subjects in analyses:
        here = {}
        for tid, box in subjects:
            key = segment_of.get((round(t, 3), tid))
            if key not in identity:
                continue
            actor = identity[key][0]
            if identity[key][1] == "seated":
                seat = place_seated(box, session["people"][actor])
                placed = None if seat is None else (seat[0], seat[1], "seated", 0.0)
            else:
                placed = place(box, session["people"][actor], seated_ok=identity[key][1] != "stand")
            entry = (t, box, placed)
            # Two tracks on one person: prefer the one that reaches the floor, then the taller.
            if actor not in here or (placed is not None, box[3]) > (here[actor][2] is not None, here[actor][1][3]):
                here[actor] = entry
        for actor, entry in here.items():
            raw[actor].append(entry)
    people: dict[str, list] = {actor: [] for actor in session["people"]}
    for actor, entries in raw.items():
        anchored = [(t, p[1]) for t, _b, p in entries if p is not None]
        for t, box, placed in entries:
            if placed is not None:
                people[actor].append((t, placed[0], placed[1], placed[2]))
                continue
            cx, bottom = box[0] + box[2] / 2, box[1] + box[3]
            near = [(abs(ta - t), z) for ta, z in anchored if abs(ta - t) < 8.0]
            if pl <= cx <= pr and bottom <= ptop + 0.03:
                z = PULPIT_STAND_Z
            elif near:
                z = min(near)[1]
            else:
                z = -1.6
            people[actor].append((t, place_at_depth(box, z), z, "stand"))
    duration = end - t0
    scene_people = []
    for actor, samples in people.items():
        if len(samples) < 8:
            continue
        ts_, xs, zs, postures = zip(*samples)
        xs, zs = _median(list(xs), 5), _median(list(zs), 5)
        path, last_t = [], None
        for t, x, z, posture in zip(ts_, xs, zs, postures):
            if last_t is not None and t - last_t > GAP_HIDE:
                gone = math.dist(path[-1][1:3], (x, z)) > GAP_HIDE_DISTANCE
                if gone:
                    path.append([round(last_t + 0.3, 2), path[-1][1], path[-1][2], "hidden"])
                    path.append([round(t - 0.3, 2), round(x, 3), round(z, 3), "hidden"])
            path.append([round(t, 2), round(x, 3), round(z, 3), posture])
            last_t = t
        for i, p in enumerate(path):   # walking from speed
            if p[3] == "stand" and 0 < i < len(path) - 1:
                a, b = path[i - 1], path[i + 1]
                if a[3] != "hidden" and b[3] != "hidden" and b[0] > a[0]:
                    if math.dist(a[1:3], b[1:3]) / (b[0] - a[0]) > 0.35:
                        p[3] = "walk"
        if path[0][0] > 0.5:
            path.insert(0, [0.0, path[0][1], path[0][2], path[0][3] if path[0][0] < GAP_HIDE else "hidden"])
        if path[-1][0] < duration - 0.5:
            path.append([round(duration, 2), path[-1][1], path[-1][2], path[-1][3] if duration - path[-1][0] < GAP_HIDE else "hidden"])
        scene_people.append({"id": actor, "actor": actor, "path": path})
    # The target: whoever the live lock had at arm (by identity, not its label).
    target = None
    for t, subjects in analyses:
        if t < LEAD:
            continue
        label = labels.get("lock", {}).get(round(t0 + t, 1))
        key = None if label is None else segment_of.get((round(t, 3), label))
        if key in identity:
            target = identity[key][0]
            break
    if labels.get("target"):
        target = labels["target"]
    if target is None and scene_people:
        target = scene_people[0]["id"]
    for p in scene_people:
        if p["id"] == target:
            p["role"] = "target"
    poses = [(ts(r["wall_utc"]) - t0, r["automation"].get("actualPose")) for r in window]
    poses = [(round(t, 2), p["pan"], p["tilt"], p["zoom"]) for t, p in poses if p]
    arm_pose = next((p[1:] for p in poses if p[0] >= LEAD - 0.05), poses[0][1:] if poses else None)
    return {
        "name": f"Live test {name} ({datetime.fromtimestamp(start).strftime('%Y-%m-%d %H:%M:%S')})",
        "description": (f"Recreated from the {session_id} live test {name}: people placed from the Audience camera's "
                        f"detections ({len(analyses)} analyses, ~4/s) through the camera fitted to the real one; "
                        f"identities labelled by eye per track segment. The PTZ starts from the operator's shot at arm "
                        f"(the real pose then) and is driven only by the tracking under test."),
        "duration": round(duration, 2), "arm_at": LEAD,
        "camera": {"pose": list(arm_pose)} if arm_pose else {"frame": target},
        "people": scene_people,
        "reference": {"session": session_id, "test": name, "code": session["code"],
                      "telemetry": str(session["telemetry"].relative_to(REPO_ROOT)),
                      "recording": session["recording"], "armed_utc": [datetime.fromtimestamp(start, UTC).isoformat(),
                                                                         datetime.fromtimestamp(end, UTC).isoformat()],
                      "pose_track": poses,
                      "identities": {str(k): "/".join(x for x in v if isinstance(x, str) and x) for k, v in identity.items()}},
    }


def speaker_labels(name: str) -> dict:
    """The live lock's speaker label per Audience analysis (time rounded to 0.1 s)."""
    path = OUTPUTS / "sunday_paths" / "pose" / f"{name}.json"
    if not path.is_file():
        path = OUTPUTS / "sunday_paths" / f"{name}.json"
    if not path.is_file():
        return {}
    return {"lock": {round(f[0], 1): (None if f[2] is None else int(f[2])) for f in json.loads(path.read_text())}}


def write_sheets(name: str, ctx: dict, video: VideoClock, folder: Path) -> Path:
    """Thumbnails (start, middle, end) of every segment, for labelling by eye."""
    boxes = {}
    for t, subjects in ctx["analyses"]:
        for tid, box in subjects:
            key = ctx["segment_of"].get((round(t, 3), tid))
            if key:
                boxes.setdefault(key, []).append((t, box))
    tiles = []
    for key, seen in sorted(boxes.items(), key=lambda kv: kv[1][0][0]):
        usable = [s for s in seen if ctx["t0"] + s[0] > video.start + 0.2]
        crops = []
        for t, (x, y, w, h) in ((usable[0], usable[len(usable) // 2], usable[-1]) if usable else ()):
            image = video.frame(ctx["t0"] + t)
            if image is None:
                continue
            H, W = image.shape[:2]
            cx, cy, size = (x + w / 2) * W, (y + h / 2) * H, max(w * W, h * H * 0.6) * 1.3
            crop = image[int(max(0, cy - size * 0.9)):int(min(H, cy + size * 0.9)), int(max(0, cx - size / 2)):int(min(W, cx + size / 2))]
            if crop.size:
                crops.append(cv2.resize(crop, (max(1, int(150 * crop.shape[1] / crop.shape[0])), 150)))
        strip = np.hstack(crops) if crops else np.zeros((150, 120, 3), np.uint8)
        strip = np.vstack([strip, np.zeros((22, strip.shape[1], 3), np.uint8)])
        cv2.putText(strip, f"{key} {seen[0][0]:.0f}-{seen[-1][0]:.0f}s", (2, 166), 0, 0.5, (255, 255, 255), 1)
        tiles.append(strip)
    rows, row, width = [], [], 0
    for tile in tiles:
        if width + tile.shape[1] > 1900 and row:
            rows.append(row)
            row, width = [], 0
        row.append(tile)
        width += tile.shape[1] + 6
    if row:
        rows.append(row)
    sheet = np.vstack([np.hstack([np.hstack([np.hstack([t, np.zeros((t.shape[0], 6, 3), np.uint8)]) for t in r]),
                                  np.zeros((172, max(0, 1950 - sum(t.shape[1] + 6 for t in r)), 3), np.uint8)])[:, :1950]
                       for r in rows])
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"segments_{name}.jpg"
    cv2.imwrite(str(path), sheet)
    return path


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Recreate recorded live tests as scenes.")
    parser.add_argument("--date", default="20261025")
    parser.add_argument("--sheets", default="", help="write segment thumbnails to this folder for labelling")
    args = parser.parse_args(argv)
    session = SESSIONS[args.date]
    actors = list(session["people"])
    rows = [json.loads(line) for line in open(session["telemetry"])]
    rows = [r for r in rows if "tracking" in r and "automation" in r]
    video = VideoClock(session["recording"])
    runs = {name: analyze(start, end, rows, video)
            for name, (start, end) in zip(session["names"], armed_segments(rows))}
    # Name people once, in the test where it is clearest (groups that differ
    # most against the cast cut-outs), then use that test's own Audience crops
    # (same camera, same day, same light) as the references for every test.
    best, refs = None, None
    for name, ctx in runs.items():
        identity = cluster_identities(ctx["features"], ctx["spans"], actors)
        groups = {a: [h for k, (actor, _s) in identity.items() if actor == a for h in ctx["features"][k]] for a in actors}
        if any(not g for g in groups.values()):
            continue
        sprite_refs = {a: sprite_histograms(a) for a in actors}
        own = sum(_distance(groups[a][::3], sprite_refs[a]) for a in actors)
        swapped = sum(_distance(groups[a][::3], sprite_refs[b]) for a, b in zip(actors, reversed(actors)))
        confidence = swapped - own
        if best is None or confidence > best:
            best, refs = confidence, groups
    print(f"appearance references from the clearest test (margin {best:.3f})")
    labels_path = SCENES_DIR / f"live_{args.date}_labels.json"
    manual = json.loads(labels_path.read_text()) if labels_path.is_file() else {}
    for name, ctx in runs.items():
        if args.sheets:
            print("sheet:", write_sheets(name, ctx, video, Path(args.sheets)))
        lock = speaker_labels(name)
        if name in manual:
            # Labelled by eye: (actor, posture) per segment; anything else is dropped.
            identity = {key: tuple(value.split("/")) + (("stand",) if "/" not in value else ())
                        for key, value in manual[name]["segments"].items()}
            identity = {k: (v[0], v[1]) for k, v in identity.items()}
            lock["target"] = manual[name].get("target")
        else:
            identity = {k: (v[0], "stand") for k, v in classify_segments(ctx["features"], ctx["spans"], refs).items()}
        spec = build(args.date, name, ctx, identity, session, lock)
        out = SCENES_DIR / f"live_{args.date}_{name}.json"
        out.write_text(json.dumps(spec, indent=1) + "\n")
        people = ", ".join(f"{p['id']}{' (target)' if p.get('role') == 'target' else ''}: {len(p['path'])} pts"
                           for p in spec["people"])
        print(f"{name}: {spec['duration']} s, {people}, arm pose {spec['camera']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
