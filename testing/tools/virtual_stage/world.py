"""People moving through the sanctuary, and what each camera truly sees of them.

A scene is JSON (scenes/*.json): actors, where they start, and a script of
walks, waits, gestures and exits. ``Scene.compile`` turns it into states at
30 Hz; ``Scene.at(t)`` interpolates. ``truth(person, view)`` projects one
person into a camera with occlusion by the venue's furniture: the visible box
(what a detector can find), the true extent (hands included, hidden or not)
and the torso/head/hip anchors the framing is meant to follow.

Every person is a billboard of a real cut-out that turns to face whichever
camera is looking (the browser renders it the same way), so the picture
Production Hub analyses and the truth recorded here are the same object.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from testing.tools.virtual_stage.cast import load_cast, sprite_world_size
from testing.tools.virtual_stage.optics import View
from testing.tools.virtual_stage.venue import PEW_BANKS, PEW_FIRST, PEW_SPACING, VENUE, Venue

RATE = 30.0
ACCELERATION = 1.1      # m/s^2, starting and stopping a walk
STEP_SECONDS = 0.55     # one walking stride: the sprite changes


@dataclass
class PersonState:
    id: str
    actor: str
    sprite: str
    x: float
    y: float
    z: float
    mode: str = "stand"          # stand | walk | gesture | seated | away
    visible: bool = True
    mirrored: bool = False
    upper_body: bool = False
    top: float | None = None     # seated: absolute head-top height
    role: str = ""
    crop: float = 1.0            # fraction of the sprite kept from the top (seated: to the hips)

    def as_json(self) -> dict:
        return {"id": self.id, "actor": self.actor, "sprite": self.sprite, "x": round(self.x, 4),
                "y": round(self.y, 4), "z": round(self.z, 4), "mode": self.mode, "visible": self.visible,
                "mirrored": self.mirrored, "upper_body": self.upper_body, "top": self.top, "role": self.role,
                "crop": self.crop}


def seat_position(bank: str, row: int, fraction: float) -> tuple[float, float]:
    x0, x1 = PEW_BANKS[bank]
    return x0 + (x1 - x0) * fraction, PEW_FIRST + (row - 1) * PEW_SPACING + 0.22


def _floor(venue: Venue, x: float, z: float) -> float:
    # Average a small footprint so walking up or down steps is a ramp.
    samples = [(x, z), (x + 0.12, z), (x - 0.12, z), (x, z + 0.12), (x, z - 0.12)]
    return sum(venue.floor_height(a, b) for a, b in samples) / len(samples)


def _trapezoid(length: float, speed: float, accel: float = ACCELERATION):
    """Distance along a walk at time t, accelerating from and to a stop."""
    ramp = speed / accel
    if length < speed * ramp:  # never reaches full speed
        ramp = math.sqrt(length / accel)
        speed = accel * ramp
    cruise = max(0.0, (length - speed * ramp) / speed)
    total = 2 * ramp + cruise

    def distance(t: float) -> float:
        if t <= 0:
            return 0.0
        if t < ramp:
            return 0.5 * accel * t * t
        if t < ramp + cruise:
            return 0.5 * accel * ramp * ramp + speed * (t - ramp)
        if t < total:
            left = total - t
            return length - 0.5 * accel * left * left
        return length
    return total, distance


class Scene:
    def __init__(self, spec: dict, venue: Venue = VENUE) -> None:
        self.spec = spec
        self.venue = venue
        self.name = spec.get("name", "scene")
        self.duration = float(spec.get("duration", 60.0))
        self.cast = load_cast()
        self.tracks: dict[str, list[PersonState]] = {}
        self._compile()

    @classmethod
    def load(cls, path: Path) -> "Scene":
        return cls(json.loads(Path(path).read_text()))

    def _actor(self, name: str) -> dict:
        actors = self.cast["actors"]
        if name in actors:
            return actors[name]
        if name.startswith("congregant") and any(k.startswith("congregant") for k in actors):
            seated = sorted(k for k in actors if k.startswith("congregant"))
            return actors[seated[hash(name) % len(seated)]]
        raise KeyError(f"No actor {name!r}; known: {', '.join(sorted(actors))}")

    def _compile(self) -> None:
        frames = int(self.duration * RATE) + 1
        for person in self.spec.get("people", []):
            actor = self._actor(person["actor"])
            pid = person["id"]
            role = person.get("role", "")
            if "seat" in person:
                bank, row, fraction = person["seat"]
                x, z = seat_position(bank, int(row), float(fraction))
                sprite = (actor.get("seated") or actor["stand"])[0]
                state = PersonState(pid, person["actor"], sprite, x, 0.0, z, "seated",
                                    upper_body=True, top=0.45 + 0.52 * actor["height"], role=role)
                self.tracks[pid] = [state] * frames
                continue
            if "path" in person:
                self.tracks[pid] = self._follow_path(person, actor, frames)
                continue
            x, z = person["at"]
            states: list[PersonState] = []
            stand_index = 0
            mode, visible, mirrored = "stand", True, bool(person.get("mirrored", False))
            hold_sprite: str | None = None

            def emit(px, pz, m, sprite, count):
                for _ in range(max(0, count)):
                    if len(states) >= frames:
                        return
                    states.append(PersonState(pid, person["actor"], sprite, px, _floor(self.venue, px, pz), pz,
                                              m, visible, mirrored, role=role))

            def stand_sprite():
                return hold_sprite or actor["stand"][stand_index % len(actor["stand"])]

            for action in person.get("script", []) + [{"wait": self.duration}]:
                if len(states) >= frames:
                    break
                if "at" in action:
                    x, z = action["at"]
                if "visible" in action:
                    visible = bool(action["visible"])
                if "mirrored" in action:
                    mirrored = bool(action["mirrored"])
                if "walk" in action:
                    points = [(x, z)] + [tuple(p) for p in action["walk"]]
                    lengths = [math.dist(a, b) for a, b in zip(points, points[1:])]
                    total_length = sum(lengths)
                    duration, distance = _trapezoid(max(1e-6, total_length), float(action.get("speed", 0.9)))
                    walkers = actor["walk"] or actor["stand"]
                    for k in range(int(duration * RATE) + 1):
                        s = distance(k / RATE)
                        for (a, b), seg in zip(zip(points, points[1:]), lengths):
                            if s <= seg or (a, b) == (points[-2], points[-1]):
                                f = 0.0 if seg <= 0 else min(1.0, s / seg)
                                px, pz = a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f
                                break
                            s -= seg
                        stride = int(k / (STEP_SECONDS * RATE))
                        emit(px, pz, "walk", walkers[stride % len(walkers)], 1)
                    x, z = points[-1]
                    stand_index += 1
                    hold_sprite = None
                    continue
                count = int(float(action.get("wait", action.get("for", 0))) * RATE)
                pose = action.get("pose", "stand")
                if pose == "gesture" and actor.get("gesture"):
                    emit(x, z, "gesture", actor["gesture"][0], count)
                elif pose == "away":
                    emit(x, z, "away", stand_sprite(), count)
                elif "sprite" in action:
                    hold_sprite = action["sprite"]
                    emit(x, z, "stand", hold_sprite, count)
                else:
                    emit(x, z, "stand", stand_sprite(), count)
            self.tracks[pid] = states[:frames] + [states[-1]] * (frames - len(states[:frames]))

    def _follow_path(self, person: dict, actor: dict, frames: int) -> list[PersonState]:
        """A recorded path: [[t, x, z, posture], ...] with posture stand|walk|seated|hidden.

        Positions interpolate between samples; walking cycles the walk
        sprites by stride, standing holds one stand sprite per stop, seated
        keeps the head at sitting height with the stand sprite.
        """
        path = person["path"]
        times = np.array([p[0] for p in path], float)
        xs = np.array([p[1] for p in path], float)
        zs = np.array([p[2] for p in path], float)
        postures = [p[3] for p in path]
        pid, role = person["id"], person.get("role", "")
        walkers = actor["walk"] or actor["stand"]
        states, stops, stride, last_mode = [], 0, 0.0, None
        for k in range(frames):
            t = k / RATE
            i = int(np.clip(np.searchsorted(times, t, side="right") - 1, 0, len(path) - 1))
            j = min(len(path) - 1, i + 1)
            f = 0.0 if times[j] <= times[i] else float(np.clip((t - times[i]) / (times[j] - times[i]), 0, 1))
            x = xs[i] + (xs[j] - xs[i]) * f
            z = zs[i] + (zs[j] - zs[i]) * f
            posture = postures[i] if f < 0.5 else postures[j]
            if postures[i] == "hidden" or postures[j] == "hidden":
                posture = "hidden"
            if states:
                stride += math.dist((x, z), (states[-1].x, states[-1].z))
            if posture != last_mode and posture == "stand":
                stops += 1
            last_mode = posture
            floor = _floor(self.venue, x, z)
            if posture == "walk":
                sprite = walkers[int(stride / 0.7) % len(walkers)]
                state = PersonState(pid, person["actor"], sprite, x, floor, z, "walk", role=role)
            elif posture == "seated":
                # A standing cut-out cut at the hips, head at sitting height
                # (0.45 m seat + 0.52 of height); the pew hides the rest.
                sprite = actor["stand"][0]
                hips = [j[1] for n, j in self.cast["sprites"][sprite]["joints"].items() if n.endswith("_hip")]
                state = PersonState(pid, person["actor"], sprite, x, floor, z, "seated",
                                    top=floor + 0.45 + 0.52 * actor["height"], role=role,
                                    crop=min(1.0, (max(hips) if hips else 0.55) + 0.06))
            else:
                sprite = actor["stand"][stops % len(actor["stand"])]
                state = PersonState(pid, person["actor"], sprite, x, floor, z, "stand", visible=posture != "hidden",
                                    role=role)
            states.append(state)
        return states

    def at(self, t: float) -> list[PersonState]:
        k = max(0, min(int(self.duration * RATE), int(round(t * RATE))))
        return [track[k] for track in self.tracks.values()]

    def initial_pose(self, rig, truth=None) -> tuple[int, int, int]:
        """The shot an operator sets up by hand before arming."""
        camera = self.spec.get("camera", {})
        if "pose" in camera:
            return tuple(int(v) for v in camera["pose"])
        target = camera.get("frame") or next((p["id"] for p in self.spec.get("people", []) if p.get("role") == "target"), None)
        people = {p.id: p for p in self.at(0.0)}
        if target in people:
            p = people[target]
            height = self._actor(p.actor)["height"]
            occupancy = float(camera.get("occupancy", 0.7))
            point = (p.x, p.y + height * 0.55, p.z)
            distance = math.dist(point, rig.position)
            vfov = 2 * math.degrees(math.atan(height / occupancy / 2 / distance))
            hfov = math.degrees(2 * math.atan(math.tan(math.radians(vfov) / 2) * 16 / 9))
            pan, tilt, _ = rig.pose_for_point(point, 0)
            return pan, tilt, rig.zoom_for_hfov(hfov, truth)
        return rig.pan_center, 33946, 2238


# --- truth ---------------------------------------------------------------------


def billboard(person: PersonState, camera_position, cast: dict) -> dict:
    """World placement of a person's billboard facing a camera."""
    sprite = cast["sprites"][person.sprite]
    actor = cast["actors"].get(person.actor) or {"height": 1.7}
    width, height, feet = sprite_world_size(sprite, actor["height"], person.upper_body)
    to_camera = np.array([camera_position[0] - person.x, 0.0, camera_position[2] - person.z])
    to_camera /= max(1e-9, np.linalg.norm(to_camera))
    right = np.array([to_camera[2], 0.0, -to_camera[0]])
    if person.top is not None:  # seated: the head top is fixed, the bottom hides behind the pew
        base = person.top - (1.0 - sprite["top"]) * height
    else:
        base = person.y - feet
    return {"right": right, "origin": np.array([person.x, base, person.z]), "width": width, "height": height,
            "sprite": sprite}


def sprite_points(board: dict, coords, mirrored: bool) -> np.ndarray:
    coords = np.asarray(coords, float)
    sx = 1.0 - coords[:, 0] if mirrored else coords[:, 0]
    return (board["origin"][None, :] + board["right"][None, :] * ((sx - 0.5) * board["width"])[:, None]
            + np.array([0.0, 1.0, 0.0])[None, :] * ((1.0 - coords[:, 1]) * board["height"])[:, None])


def occluded(origin, points: np.ndarray, boxes) -> np.ndarray:
    """True where the segment from the camera to a point passes through a box."""
    boxes = list(boxes)
    if not boxes or len(points) == 0:
        return np.zeros(len(points), bool)
    key = id(boxes[0]), len(boxes)
    if _BOX_CACHE.get("key") != key:
        _BOX_CACHE.update(key=key, lo=np.array([b.min for b in boxes], float), hi=np.array([b.max for b in boxes], float))
    lo, hi = _BOX_CACHE["lo"], _BOX_CACHE["hi"]
    origin = np.asarray(origin, float)
    points = np.asarray(points, float)
    # Only boxes that overlap the bundle of segments can block any of them.
    reach_lo = np.minimum(points.min(axis=0), origin)
    reach_hi = np.maximum(points.max(axis=0), origin)
    near_boxes = np.all((lo <= reach_hi) & (hi >= reach_lo), axis=1)
    if not near_boxes.any():
        return np.zeros(len(points), bool)
    lo, hi = lo[near_boxes], hi[near_boxes]
    direction = points - origin
    direction = np.where(np.abs(direction) < 1e-12, 1e-12, direction)[:, None, :]   # N,1,3
    inverse = 1.0 / direction
    a = (lo[None] - origin) * inverse                                               # N,M,3
    b = (hi[None] - origin) * inverse
    near = np.minimum(a, b).max(axis=2)
    far = np.maximum(a, b).min(axis=2)
    return ((near <= far) & (far > 0.0) & (near < 0.995)).any(axis=1)


_BOX_CACHE: dict = {}
_GEOMETRY_CACHE: dict = {}
ANCHORS = {"head": ("head", "left_ear", "right_ear"), "shoulders": ("left_shoulder", "right_shoulder"),
           "hips": ("left_hip", "right_hip")}


def _rect(uv: np.ndarray) -> list[float] | None:
    if len(uv) == 0:
        return None
    x0, y0 = uv[:, 0].min(), uv[:, 1].min()
    return [round(float(x0), 4), round(float(y0), 4), round(float(uv[:, 0].max() - x0), 4),
            round(float(uv[:, 1].max() - y0), 4)]


def _world_geometry(person: PersonState, camera_position, cast: dict, venue: Venue):
    """Silhouette and anchors in the world, and which are hidden from this camera.

    Cameras do not move (the PTZ only turns), and a billboard depends only on
    where the camera is, so this is cached until the person moves or changes.
    """
    key = (person.sprite, round(person.x, 4), round(person.y, 4), round(person.z, 4), person.mirrored,
           person.upper_body, person.top, person.crop, tuple(round(v, 3) for v in camera_position))
    cached = _GEOMETRY_CACHE.get(key)
    if cached is not None:
        return cached
    board = billboard(person, camera_position, cast)
    sprite = board["sprite"]
    joints = sprite["joints"]
    names, coords = [], []
    for label, joint_names in ANCHORS.items():
        found = [joints[n][:2] for n in joint_names if n in joints]
        if found:
            names.append(label)
            coords.append(np.mean(found, axis=0))
    kept = [p for p in sprite["silhouette"] if p[1] <= person.crop] or sprite["silhouette"]
    silhouette = sprite_points(board, kept, person.mirrored)
    anchors = sprite_points(board, coords, person.mirrored) if coords else np.zeros((0, 3))
    top = sprite_points(board, [[sprite["silhouette"][-1][0], sprite["top"]]], person.mirrored)
    hidden = occluded(camera_position, np.vstack([silhouette, anchors]), venue.occluders())
    result = (silhouette, hidden[: len(silhouette)], names, anchors, hidden[len(silhouette):], top)
    if len(_GEOMETRY_CACHE) > 20000:
        _GEOMETRY_CACHE.clear()
    _GEOMETRY_CACHE[key] = result
    return result


def truth(person: PersonState, view: View, cast: dict, venue: Venue = VENUE) -> dict | None:
    """What a camera truly sees of one person, in that camera's normalised image."""
    if not person.visible:
        return None
    silhouette, hidden, names, anchors, anchor_hidden, top = _world_geometry(person, view.position, cast, venue)
    uvz = view.project(np.vstack([silhouette, anchors, top]))
    n, m = len(silhouette), len(anchors)
    body, anchor_uvz, top_uv = uvz[:n], uvz[n:n + m], uvz[-1]
    in_front = body[:, 2] > 0.1
    inside = in_front & (body[:, 0] >= 0) & (body[:, 0] <= 1) & (body[:, 1] >= 0) & (body[:, 1] <= 1)
    seen = inside & ~hidden
    found = {}
    for name, uv, blocked in zip(names, anchor_uvz, anchor_hidden):
        if uv[2] > 0.1:
            found[name] = [round(float(uv[0]), 4), round(float(uv[1]), 4), not bool(blocked)]
    torso = [found[k][0] for k in ("shoulders", "hips") if k in found]
    return {
        "id": person.id,
        "visible_fraction": round(float(seen.mean()), 3) if len(seen) else 0.0,
        "in_frame_fraction": round(float(inside.mean()), 3) if len(inside) else 0.0,
        "box": _rect(body[seen, :2]),            # what a detector can see
        "extent": _rect(body[in_front, :2]),     # the whole person, hands included, hidden or not
        "head_top": [round(float(top_uv[0]), 4), round(float(top_uv[1]), 4)] if top_uv[2] > 0.1 else None,
        "head": found.get("head"),
        "shoulders": found.get("shoulders"),
        "hips": found.get("hips"),
        "torso_x": round(sum(torso) / len(torso), 4) if torso else None,
        "depth": round(float(np.median(body[:, 2])), 3),
    }


def load_scene(name_or_path: str) -> Scene:
    from testing.tools.virtual_stage.paths import SCENES_DIR
    path = Path(name_or_path)
    if not path.suffix:
        path = SCENES_DIR / f"{name_or_path}.json"
    return Scene.load(path)


def list_scenes() -> list[dict]:
    from testing.tools.virtual_stage.paths import SCENES_DIR
    rows = []
    for path in sorted(SCENES_DIR.glob("*.json")):
        spec = json.loads(path.read_text())
        rows.append({"id": path.stem, "name": spec.get("name", path.stem), "description": spec.get("description", ""),
                     "duration": spec.get("duration", 60)})
    return rows


