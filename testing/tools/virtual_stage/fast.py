"""Fast mode: Production Hub's tracking, in-process, faster than real time.

The real PtzAutomationService runs against the virtual AW-HE120 (the same
VirtualAwCamera the live mode serves over HTTP, on a simulated clock), the
virtual home's calibration (loaded through PtzGeometryModel) and the live
profile's tracking settings. What differs from live is the detector: instead
of Apple Vision on a rendered frame, each analysis reports the true visible
box and joints with Vision-like faults (jitter, upper-body flips, drops when
small, the odd ID renewal), delayed by the video latency, at the analysis
rate the automation asks for. Use it to sweep constants; confirm in live mode.

  python3 -m testing.tools.virtual_stage.fast SCENE [--set velocity_controller._HEADROOM=0.12 ...]
          [--seed N] [--noise clean|live|harsh] [--label NAME]
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import random
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from production_hub.core.config.models import CameraTrackingConfig
import dataclasses

from production_hub.calibration.relocalization import RelocalizationSnapshot, RelocalizationState
from production_hub.tracking.models import NormalizedRect, TrackedSubject, TrackingSnapshot, TrackingState
from production_hub.tracking.ptz_automation import PtzAutomationService
from production_hub.video.models import VideoSourceKey, VideoSourceSnapshot, VideoSourceState

try:  # body anchors arrived in 909882c; older code (e.g. the 2026-10-25 live 749e7b1) has none
    from production_hub.tracking.models import BodyAnchors
except ImportError:
    BodyAnchors = None
_SUBJECT_FIELDS = {f.name for f in dataclasses.fields(TrackedSubject)}
from testing.tools.virtual_stage import metrics
from testing.tools.virtual_stage.aw_camera import VirtualAwCamera
from testing.tools.virtual_stage.calibration import load_geometry
from testing.tools.virtual_stage.cast import load_cast
from testing.tools.virtual_stage.optics import AUDIENCE, PTZ, CameraTruth
from testing.tools.virtual_stage.paths import RUNS_DIR
from testing.tools.virtual_stage.virtual_home import ensure_home
from testing.tools.virtual_stage.world import Scene, load_scene, truth

FRAME_RATE = 30.0
# Of the video latency, the part before the app receives the frame (camera
# encode, NDI): the app cannot see it. The rest it knows from the frame's
# capture stamp.
UNSEEN_LATENCY = 0.10
PHYSICS = 1 / 120

NOISE = {
    "clean": {"jitter": 0.0, "flip": 0.0, "miss": 0.0, "small_miss": 0.0, "renew": 0.0},
    "typical": {"jitter": 1.0, "flip": 0.12, "miss": 0.03, "small_miss": 0.35, "renew": 0.004},
    "harsh": {"jitter": 1.6, "flip": 0.25, "miss": 0.06, "small_miss": 0.5, "renew": 0.01},
}


class FakeClock:
    # PtzAutomationService judges freshness against time.monotonic(), so the
    # simulated clock starts there (as the harness's does) and runs ahead.
    def __init__(self) -> None:
        self.now = time.monotonic()

    def __call__(self) -> float:
        return self.now


class VirtualVideo:
    """The video service surface PtzAutomationService reads: per-camera tracking
    snapshots, a locked relocalization, and activity calls (as the harness's
    SimulatedVideo, kept here so any code version can be run)."""

    class _Tracking:
        def __init__(self) -> None:
            self.values = {VideoSourceKey.AUDIENCE: TrackingSnapshot(VideoSourceKey.AUDIENCE),
                           VideoSourceKey.PTZ: TrackingSnapshot(VideoSourceKey.PTZ)}
            self.rate = None

        def snapshot(self, source):
            return self.values[source].copy()

        def set_analysis_rate(self, _source, rate):
            self.rate = rate

    class _Reloc:
        def __init__(self, value) -> None:
            self.value = value

        def snapshot(self):
            return self.value.copy()

    def __init__(self) -> None:
        self.tracking = VirtualVideo._Tracking()
        self.relocalization = VirtualVideo._Reloc(RelocalizationSnapshot(
            state=RelocalizationState.LOCKED, approval_status="approved", reference_size=(1920, 1080),
            live_size=(1920, 1080)))

    def snapshot(self, _source):
        return VideoSourceSnapshot(VideoSourceKey.AUDIENCE, VideoSourceState.RUNNING, last_frame_monotonic=time.monotonic())

    def set_tracking_activity(self, *_args, **_kwargs):
        return None

    def set_calibration_activity(self, *_args, **_kwargs):
        return None

    def set_publish_rate(self, *_args, **_kwargs):
        return None


class CameraAdapter:
    """The Panasonic service surface PtzAutomationService calls, over the AW protocol."""

    def __init__(self, camera: VirtualAwCamera) -> None:
        self.camera = camera
        self.config = SimpleNamespace(enabled=True)

    async def query_pan_tilt_position(self):
        reply = self.camera.handle("#APC")
        return int(reply[3:7], 16), int(reply[7:11], 16)

    async def query_zoom_position(self):
        return int(self.camera.handle("#GZ")[2:5], 16)

    async def pan_tilt(self, pan=50, tilt=50):
        self.camera.handle(f"#PTS{int(pan):02d}{int(tilt):02d}")
        return True

    async def stop_pan_tilt(self):
        return await self.pan_tilt(50, 50)

    async def zoom(self, value):
        self.camera.handle(f"#Z{int(value):02d}")
        return True

    async def stop_zoom(self):
        return await self.zoom(50)

    async def absolute_pan_tilt(self, pan, tilt):
        self.camera.handle(f"#APC{int(pan):04X}{int(tilt):04X}")
        return True

    async def absolute_zoom(self, zoom):
        self.camera.handle(f"#AXZ{int(zoom):03X}")
        return True


class Detector:
    """Truth -> what Apple Vision would plausibly report, per analysis."""

    def __init__(self, seed: int, profile: dict, small_height: float) -> None:
        self.rng = random.Random(seed)
        self.p = profile
        self.small_height = small_height
        self.ids: dict[str, int] = {}
        self.ages: dict[str, int] = {}
        self.next_id = 1

    def track_id(self, pid: str) -> int:
        if pid not in self.ids or self.rng.random() < self.p["renew"]:
            self.ids[pid] = self.next_id
            self.next_id += 1
            self.ages[pid] = 0
        return self.ids[pid]

    def subjects(self, truths: list[dict], now: float) -> tuple[TrackedSubject, ...]:
        g = self.rng.gauss
        out, seen = [], set()
        for t in truths:
            box = t["box"]
            if box is None or t["visible_fraction"] < 0.22 or box[3] < 0.012:
                continue
            small = box[3] < self.small_height
            if self.rng.random() < (self.p["small_miss"] if small else self.p["miss"]):
                continue
            x, y, w, h = box
            j = self.p["jitter"]
            hips = t.get("hips")
            if self.p["flip"] and hips and hips[2] and self.rng.random() < self.p["flip"]:
                h = max(0.02, (hips[1] - y) * 1.15)   # upper-body box
            x, y = x + g(0, 0.04 * w * j), y + g(0, 0.02 * h * j)
            w, h = w * (1 + g(0, 0.05 * j)), h * (1 + g(0, 0.06 * j))

            def joint(name):
                v = t.get(name)
                return (v[0] + g(0, 0.006 * j), v[1] + g(0, 0.008 * j)) if v and v[2] else (None, None)
            hx, hy = joint("head")
            sx, sy = joint("shoulders")
            px, py = joint("hips")
            head_top = t["head_top"][1] if t.get("head_top") and hx is not None else None
            body = BodyAnchors(head_x=hx, head_y=hy, head_top=head_top, shoulder_x=sx, shoulder_y=sy,
                               hip_x=px, hip_y=py) if BodyAnchors and (hx is not None or sx is not None) else None
            pid = t["id"]
            seen.add(pid)
            tid = self.track_id(pid)
            self.ages[pid] = self.ages.get(pid, 0) + 1
            extra = {"body": body} if "body" in _SUBJECT_FIELDS else {}
            out.append(TrackedSubject(track_id=tid, bounds=NormalizedRect(x, y, w, h).clamped(),
                                      confidence=0.9, selected=False, age_frames=self.ages[pid],
                                      last_seen_monotonic=now, **extra))
        for pid in list(self.ages):
            if pid not in seen:
                self.ages.pop(pid)
        return tuple(out)


def analysis_snapshot(source, subjects, stamp: float, video_latency: float, unseen_latency: float) -> TrackingSnapshot:
    """One analysis result as the tracking service publishes it.

    As live (tracking/service.py), it carries when the app got the frame,
    which PtzAutomationService uses as the observation time; only the
    camera/NDI transport before the app (``unseen_latency``) stays hidden.
    """
    return TrackingSnapshot(source=source, state=TrackingState.RUNNING, message="virtual", subjects=subjects,
                            last_analysis_monotonic=stamp,
                            frame_captured_monotonic=stamp - max(0.0, video_latency - unseen_latency))


def apply_overrides(items: list[str]) -> dict:
    """module.CONSTANT=value against production_hub.tracking (as sunday_closed_loop --set)."""
    applied = {}
    for item in items:
        target, value = item.split("=", 1)
        module_name, constant = target.rsplit(".", 1)
        module = importlib.import_module(f"production_hub.tracking.{module_name}")
        current = getattr(module, constant)
        if isinstance(current, bool):
            new = value.strip().lower() in ("1", "true", "yes")
        else:
            new = type(current)(value)
        setattr(module, constant, new)
        applied[target] = new
    return applied


def tracking_config(home: Path) -> CameraTrackingConfig:
    profile = json.loads((home / "config" / "default_profile.json").read_text())
    config = CameraTrackingConfig.from_dict(profile["integrations"]["camera_tracking"])
    config.automation.mode = "subject"
    return config


def run(scene: Scene, *, seed: int = 0, noise: str = "typical", truth_params: dict | None = None,
        overrides: list[str] = (), video_latency: float = 0.25, unseen_latency: float = UNSEEN_LATENCY,
        label: str = "", save: bool = True) -> dict:
    applied = apply_overrides(list(overrides))
    home_info = ensure_home()
    home = Path(home_info["home"])
    geometry = load_geometry(home)
    cast = load_cast()
    camera_truth = CameraTruth.from_json(truth_params)
    clock = FakeClock()
    camera = VirtualAwCamera(scene.initial_pose(PTZ, camera_truth), camera_truth, clock=clock)
    video = VirtualVideo()
    config = tracking_config(home)
    service = PtzAutomationService(video, CameraAdapter(camera), config, home, geometry_loader=lambda _root: geometry)
    service.motion_easing_enabled = True
    service.tracking_refinements_enabled = True
    ptz_detector = Detector(seed * 7919 + 1, NOISE[noise], 0.09)
    audience_detector = Detector(seed * 7919 + 2, NOISE[noise], 0.025)
    targets = [p["id"] for p in scene.spec.get("people", []) if p.get("role") == "target"]
    tracked = [p["id"] for p in scene.spec.get("people", []) if "seat" not in p]
    arm_at = float(scene.spec.get("arm_at", 2.0))
    t0 = clock.now
    frames, detections, events = [], [], []
    next_frame = next_ptz = next_aud = 0.0
    armed = False
    audience_view = AUDIENCE.view()

    def snapshot(source, subjects, stamp):
        return analysis_snapshot(source, subjects, stamp, video_latency, unseen_latency)

    def observe(source, detector, view_fn, capture):
        pose = camera.pose_at(t0 + capture)
        people = [p for p in scene.at(capture) if p.id in tracked or p.mode == "seated"]
        view = view_fn(pose)
        truths = [x for x in (truth(p, view, cast) for p in people) if x]
        return detector.subjects(truths, t0 + capture + video_latency)

    asyncio.set_event_loop(asyncio.new_event_loop())
    steps = int(scene.duration / PHYSICS)
    started = time.perf_counter()
    for k in range(steps + 1):
        t = k * PHYSICS
        clock.now = t0 + t
        camera.step(clock.now)
        if t >= next_aud and t >= video_latency:
            subjects = observe(VideoSourceKey.AUDIENCE, audience_detector, lambda _pose: audience_view, t - video_latency)
            video.tracking.values[VideoSourceKey.AUDIENCE] = snapshot(VideoSourceKey.AUDIENCE, subjects, clock.now)
            detections.append({"t": round(t, 3), "camera": "audience", "subjects": _subjects_json(subjects)})
            next_aud = t + 1.0 / float(config.analysis_fps)
        if t >= next_ptz and t >= video_latency:
            subjects = observe(VideoSourceKey.PTZ, ptz_detector, lambda pose: PTZ.view(*pose, camera_truth), t - video_latency)
            video.tracking.values[VideoSourceKey.PTZ] = snapshot(VideoSourceKey.PTZ, subjects, clock.now)
            detections.append({"t": round(t, 3), "camera": "ptz", "subjects": _subjects_json(subjects)})
            if not armed and t >= arm_at:
                ok, message = service.arm()
                armed = ok
                events.append({"t": round(t, 3), "event": "arm", "ok": ok, "message": message})
            if armed:
                service._cycle(clock.now)
                snap = service.snapshot()
                d = snap.decision
                events.append({"t": round(t, 3), "event": "decision", "state": snap.state.value,
                               "decision": None if d is None else d.state.value,
                               "targets": [] if d is None else list(d.target_ids),
                               "source": snap.tracking_source, "rate": video.tracking.rate})
            rate = video.tracking.rate or float(config.analysis_fps)
            next_ptz = t + 1.0 / rate
        if t >= next_frame:
            frames.append(frame_record(scene, t, camera, camera_truth, cast, tracked, audience_view))
            next_frame = t + 1.0 / FRAME_RATE
    service.disarm("virtual stage finished")
    elapsed = time.perf_counter() - started
    result = {
        "mode": "fast", "scene_id": scene.spec.get("_id", scene.name), "scene": scene.spec, "label": label,
        "created": datetime.now().isoformat(timespec="seconds"), "seed": seed, "noise": noise,
        "overrides": {k: v for k, v in applied.items()}, "truth_params": camera_truth.as_json(),
        "video_latency": video_latency, "unseen_latency": unseen_latency, "rate": FRAME_RATE,
        "targets": targets, "frames": frames,
        "commands": [{**c, "t": round(c["t"] - t0, 3)} for c in camera.commands if c["cmd"] not in ("#APC", "#GZ")],
        "detections": detections, "events": events, "compute_seconds": round(elapsed, 2),
    }
    result["metrics"] = metrics.score(frames, targets, start=arm_at + 1.0)
    reference = scene.spec.get("reference", {}).get("pose_track")
    if reference:
        # The real camera's recorded track, scored on the same recreated people
        # (for comparison only: the tracking above never saw it).
        ref_frames = reference_frames(scene, reference, frames, camera_truth, cast, tracked)
        result["reference_metrics"] = metrics.score(ref_frames, targets, start=arm_at + 1.0)
        for frame, ref in zip(frames, ref_frames):
            frame["ref_pose"] = ref["pose"]
            frame["ref_view"] = ref["view"]
            frame["ref_truth"] = ref["truth"]["ptz"]
    import production_hub
    from testing.tools.virtual_stage.codever import describe
    result["code"] = describe(production_hub.__file__)
    if save:
        result["id"] = save_run(result)
    return result


def reference_frames(scene, track, frames, camera_truth, cast, tracked) -> list[dict]:
    """Frames posed as the real camera was (interpolated), with truth for them."""
    times = [p[0] for p in track]
    out = []
    for frame in frames:
        t = frame["t"]
        i = max(0, min(len(track) - 1, __import__("bisect").bisect_right(times, t) - 1))
        j = min(len(track) - 1, i + 1)
        f = 0.0 if track[j][0] <= track[i][0] else max(0.0, min(1.0, (t - track[i][0]) / (track[j][0] - track[i][0])))
        pose = [track[i][k] + (track[j][k] - track[i][k]) * f for k in (1, 2, 3)]
        view = PTZ.view(*pose, camera_truth)
        people = scene.at(t)
        out.append({"t": t, "pose": [round(v, 1) for v in pose], "view": view.as_json(),
                    "truth": {"ptz": {p.id: truth(p, view, cast) for p in people if p.id in tracked}}})
    return out


def frame_record(scene, t, camera, camera_truth, cast, tracked, audience_view) -> dict:
    pose = camera.pose()
    people = scene.at(t)
    view = PTZ.view(*pose, camera_truth)
    ptz_truth, aud_truth = {}, {}
    for p in people:
        if p.id in tracked:
            ptz_truth[p.id] = truth(p, view, cast)
            aud_truth[p.id] = truth(p, audience_view, cast)
    s = camera.state
    return {"t": round(t, 4), "pose": [round(v, 1) for v in pose],
            "speeds": [round(s.pan_speed, 1), round(s.tilt_speed, 1), round(s.zoom_speed, 1)],
            "view": view.as_json(), "people": [p.as_json() for p in people],
            "truth": {"ptz": ptz_truth, "audience": aud_truth}}


def _subjects_json(subjects) -> list[dict]:
    out = []
    for s in subjects:
        b = s.bounds
        body = getattr(s, "body", None)
        out.append({"id": s.track_id, "box": [round(b.x, 4), round(b.y, 4), round(b.width, 4), round(b.height, 4)],
                    "body": None if body is None else {k: (None if getattr(body, k) is None else round(getattr(body, k), 4))
                                                         for k in ("head_x", "head_y", "head_top", "shoulder_x", "shoulder_y", "hip_x", "hip_y")}})
    return out


def save_run(result: dict) -> str:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    label = "".join(c if c.isalnum() or c in "-_" else "-" for c in (result.get("label") or ""))[:40]
    run_id = f"{stamp}-{result['mode']}-{result['scene_id']}" + (f"-{label}" if label else "")
    folder = RUNS_DIR / run_id
    folder.mkdir(parents=True, exist_ok=True)
    result["id"] = run_id
    (folder / "run.json").write_text(json.dumps(result, separators=(",", ":")))
    (folder / "summary.json").write_text(json.dumps({k: result[k] for k in (
        "id", "mode", "scene_id", "label", "created", "seed", "noise", "overrides", "metrics", "reference_metrics",
        "code") if k in result}, indent=1))
    return run_id


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run a virtual-stage scene through the tracking, fast.")
    parser.add_argument("scene")
    parser.add_argument("--set", action="append", default=[], dest="overrides", metavar="module.CONSTANT=value")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--noise", choices=sorted(NOISE), default="typical")
    parser.add_argument("--latency", type=float, default=0.25, help="capture to analysis result, seconds")
    parser.add_argument("--unseen-latency", type=float, default=UNSEEN_LATENCY,
                        help="part of --latency before the app receives the frame (not in its capture stamp)")
    parser.add_argument("--label", default="")
    parser.add_argument("--truth", default="", help="CameraTruth overrides as JSON")
    parser.add_argument("--json", action="store_true", help="one JSON line: id and metrics")
    args = parser.parse_args(argv)
    scene = load_scene(args.scene)
    scene.spec["_id"] = Path(args.scene).stem
    result = run(scene, seed=args.seed, noise=args.noise, overrides=args.overrides, video_latency=args.latency,
                 unseen_latency=args.unseen_latency,
                 label=args.label, truth_params=json.loads(args.truth) if args.truth else None)
    if args.json:
        print(json.dumps({"id": result["id"], "metrics": result["metrics"], "overrides": result["overrides"],
                          "reference_metrics": result.get("reference_metrics"), "code": result.get("code")}))
        return 0
    print(json.dumps({"id": result["id"], "compute_seconds": result["compute_seconds"], **result["metrics"],
                      "lost_at": len(result["metrics"].get("lost_at", []))}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

