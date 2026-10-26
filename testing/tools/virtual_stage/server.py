"""The virtual stage: viewer, fast runs, and live runs against Production Hub Dev.

  cd ICAS-Clicker-LIVE-dev
  PYTHONPATH=Production_Hub_App:. /Library/Frameworks/Python.framework/Versions/3.12/bin/python3 \\
      -m testing.tools.virtual_stage.server            # then open http://127.0.0.1:8700/

Ports: 8700 viewer + API, 8701 renderer WebSocket, 8650 the virtual AW-HE120.

Live mode: the browser renders the PTZ and Audience views of the 3D room and
streams JPEG frames here over the WebSocket; they are published as NDI
sources after the configured video delay. Production Hub Dev, started with
PRODUCTION_HUB_HOME at the virtual home, receives them like the real feeds,
runs Apple Vision and its tracking, and drives the virtual AW-HE120 over HTTP.
This server records the ground truth (true pose, each person's torso, head
and extent in both images), every AW command, each published frame's capture
time and pose, and the app's own /api/camera/tracking and /automation
telemetry, into one run the viewer replays.
"""
from __future__ import annotations

import json
import os
import queue
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import cv2
import numpy as np

from testing.tools.virtual_stage import fast, metrics
from testing.tools.virtual_stage.aw_camera import AwHttpServer, VirtualAwCamera
from testing.tools.virtual_stage.calibration import SWEEP, install_reference_images
from testing.tools.virtual_stage.cast import load_cast, sprite_world_size
from testing.tools.virtual_stage.optics import AUDIENCE, PTZ, CameraTruth
from testing.tools.virtual_stage.paths import PEOPLE_DIR, REPO_ROOT, RUNS_DIR, SCENES_DIR, VIRTUAL_HOME, WEB_DIR
from testing.tools.virtual_stage.venue import VENUE
from testing.tools.virtual_stage.virtual_home import (
    API_PORT, AUDIENCE_SOURCE, AW_PORT, PTZ_SOURCE, ensure_home, launch_command,
)
from testing.tools.virtual_stage.world import Scene, list_scenes, load_scene, truth

HTTP_PORT, WS_PORT = 8700, 8701
STATE_RATE = 60.0
RECORD_RATE = 30.0
TELEMETRY_RATE = 10.0
APP = f"http://127.0.0.1:{API_PORT}"

# Constants the tracking chat tunes most (velocity_controller unless noted);
# the viewer offers them in the fast-run form.
SUGGESTED = [
    "velocity_controller._HEADROOM", "velocity_controller._ROOM_EDGE", "velocity_controller._COMPOSE_LIMIT",
    "velocity_controller._ROOM_HOLD_SECONDS", "models._FEET_FROM_HIPS", "velocity_controller._ZOOM_IN_SETTLE_SECONDS",
    "velocity_controller._ZOOM_IN_WINDOW_SECONDS", "velocity_controller._ZOOM_IN_MAXIMUM_SPEED",
    "velocity_controller._ZOOM_CEILING_MARGIN", "velocity_controller._ZOOM_CEILING_RELAX",
    "velocity_controller._LOST_WIDEN_UNITS", "velocity_controller._OVERFULL_HEIGHT",
    "velocity_controller._OVERFULL_CLIPPED_HEIGHT", "velocity_controller._ZOOM_START", "velocity_controller._ZOOM_STOP",
    "velocity_controller._PURSUIT_GAIN", "velocity_controller._CALM_START_X", "velocity_controller._CALM_STOP",
]


def _current_constants() -> dict:
    import importlib
    values = {}
    for name in SUGGESTED:
        module_name, constant = name.rsplit(".", 1)
        try:
            module = importlib.import_module(f"production_hub.tracking.{module_name}")
            if hasattr(module, constant):
                values[name] = getattr(module, constant)
        except Exception:
            continue
    return values


def world_payload() -> dict:
    cast = load_cast()
    sprites = {}
    for sid, s in cast["sprites"].items():
        sprites[sid] = {k: s[k] for k in ("id", "file", "size", "joints", "full_body", "top", "bottom")}
    actors = {}
    for name, a in cast["actors"].items():
        sizes = {sid: sprite_world_size(cast["sprites"][sid], a["height"], a.get("upper_body", False))
                 for group in ("stand", "walk", "gesture", "seated") for sid in a.get(group, [])}
        actors[name] = {**a, "sizes": {k: [round(x, 4) for x in v] for k, v in sizes.items()}}
    return {"venue": VENUE.as_json(), "sprites": sprites, "actors": actors,
            "ptz": {"position": list(PTZ.position), "pan_center": PTZ.pan_center, "tilt_level": PTZ.tilt_level},
            "audience": AUDIENCE.view().as_json(), "scenes": list_scenes(), "constants": _current_constants(),
            "noise": sorted(fast.NOISE), "truth": CameraTruth().as_json(), "sweep": SWEEP,
            "sweep_views": [PTZ.view(p, t, z).as_json() for _name, p, t, z in SWEEP],
            "ports": {"http": HTTP_PORT, "ws": WS_PORT, "aw": AW_PORT, "app": API_PORT}}


# --- live ------------------------------------------------------------------------


class Live:
    """Cameras on air, the scene clock, and the run being recorded."""

    def __init__(self) -> None:
        self.camera = VirtualAwCamera()
        self.camera.start()
        self.aw = AwHttpServer(self.camera, port=AW_PORT).start()
        self.ndi = None
        self.ndi_error = ""
        self.scene: Scene | None = None
        self.scene_id = ""
        self.started_at: float | None = None   # monotonic scene t = 0 while running
        self.on_air = False
        self.video_delay = 0.12                # added to the render/encode/NDI path (~0.08 s) ~ live's 0.2-0.25 s
        self.frames_out: dict[str, queue.Queue] = {"ptz": queue.Queue(maxsize=90), "audience": queue.Queue(maxsize=60)}
        self.record: dict | None = None
        self.lock = threading.RLock()
        self.seq = 0
        self.states: dict[int, dict] = {}
        self.status = {"app": None, "armed": False, "message": "", "frames": {"ptz": 0, "audience": 0}}
        self.reference_request = False
        self.app_process = None
        for camera in ("ptz", "audience"):
            threading.Thread(target=self._sender, args=(camera,), daemon=True, name=f"ndi-{camera}").start()
        threading.Thread(target=self._recorder, daemon=True, name="recorder").start()
        threading.Thread(target=self._telemetry, daemon=True, name="telemetry").start()

    # scene and clock

    def scene_time(self) -> float:
        if self.started_at is None:
            return 0.0
        return time.monotonic() - self.started_at

    def load(self, scene_id: str, truth_params: dict | None = None) -> None:
        with self.lock:
            scene = load_scene(scene_id)
            scene.spec["_id"] = scene_id
            self.scene, self.scene_id = scene, scene_id
            self.camera.truth = CameraTruth.from_json(truth_params)
            self.camera.set_pose(*scene.initial_pose(PTZ, self.camera.truth))
            self.started_at = None

    def go_on_air(self) -> dict:
        info = ensure_home()
        if self.ndi is None:
            try:
                from testing.tools.virtual_stage.ndi_out import NdiOutputs
                self.ndi = NdiOutputs([PTZ_SOURCE, AUDIENCE_SOURCE])
            except Exception as exc:  # pragma: no cover - needs the NDI runtime
                self.ndi_error = str(exc)
        if self.scene is None:
            self.load(list_scenes()[0]["id"])
        self.on_air = True
        self.reference_request = not (Path(info["full_sync"]).parent / "reference" / ".rendered").exists()
        return info

    def start_run(self, scene_id: str, truth_params: dict | None, label: str = "") -> None:
        self.load(scene_id, truth_params)
        with self.lock:
            self.camera.commands.clear()
            self.record = {"mode": "live", "scene_id": scene_id, "scene": self.scene.spec, "label": label,
                           "created": datetime.now().isoformat(timespec="seconds"), "rate": RECORD_RATE,
                           "truth_params": self.camera.truth.as_json(), "video_delay": self.video_delay,
                           "targets": [p["id"] for p in self.scene.spec.get("people", []) if p.get("role") == "target"],
                           "frames": [], "telemetry": [], "published": [], "events": [], "detections": []}
            self.started_at = time.monotonic()
        threading.Thread(target=self._arm, daemon=True, name="arm").start()

    def stop_run(self) -> str | None:
        with self.lock:
            record, self.record = self.record, None
            started = self.started_at
            self.started_at = None
        self._app("POST", "/api/camera/automation/disarm")
        if not record:
            return None
        record["commands"] = [{**c, "t": round(c["t"] - started, 3)} for c in self.camera.commands
                              if c["cmd"] not in ("#APC", "#GZ")]
        record["detections"] = _detections_from_telemetry(record["telemetry"])
        arm = float(record["scene"].get("arm_at", 2.0))
        record["metrics"] = metrics.score(record["frames"], record["targets"], start=arm + 1.0)
        return fast.save_run(record)

    def _arm(self) -> None:
        scene = self.scene
        arm_at = float(scene.spec.get("arm_at", 2.0))
        self._app("POST", "/api/camera/automation/configure", {"mode": "subject"})
        while self.record is not None and self.scene_time() < arm_at:
            time.sleep(0.05)
        deadline = time.monotonic() + 20
        while self.record is not None and time.monotonic() < deadline:
            ok, payload = self._app("POST", "/api/camera/automation/arm")
            self._event("arm", ok=ok, detail=payload if not ok else payload.get("state"))
            if ok:
                return
            time.sleep(0.5)

    def _event(self, name: str, **extra) -> None:
        with self.lock:
            if self.record is not None:
                self.record["events"].append({"t": round(self.scene_time(), 3), "event": name, **extra})

    # state for the renderer

    def state(self) -> dict:
        t = self.scene_time()
        scene = self.scene
        if scene is not None and self.started_at is not None and t > scene.duration:
            threading.Thread(target=self.stop_run, daemon=True).start()
        people = [] if scene is None else [p.as_json() for p in scene.at(min(t, scene.duration if scene else 0))]
        pan, tilt, zoom = self.camera.pose()
        view = PTZ.view(pan, tilt, zoom, self.camera.truth)
        with self.lock:
            self.seq += 1
            message = {"type": "state", "seq": self.seq, "t": round(t, 4), "mono": time.monotonic(),
                       "running": self.started_at is not None, "on_air": self.on_air,
                       "pose": [round(pan, 1), round(tilt, 1), round(zoom, 1)], "view": view.as_json(),
                       "people": people, "scene": self.scene_id,
                       "reference": self.reference_request}
            self.states[self.seq] = message
            for old in [k for k in self.states if k < self.seq - 600]:
                self.states.pop(old)
        return message

    # frames from the renderer

    def frame(self, header: dict, jpeg: bytes) -> None:
        camera = header["camera"]
        if camera.startswith("reference"):
            self._reference(camera, jpeg)
            return
        if not self.on_air:
            return
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return
        bgra = cv2.cvtColor(image, cv2.COLOR_BGR2BGRA)
        due = time.monotonic() + self.video_delay
        state = self.states.get(int(header.get("seq", -1)))
        try:
            self.frames_out[camera].put_nowait((due, bgra, header, state))
        except queue.Full:
            pass

    def _sender(self, camera: str) -> None:
        name = PTZ_SOURCE if camera == "ptz" else AUDIENCE_SOURCE
        count = 0
        while True:
            due, bgra, header, state = self.frames_out[camera].get()
            wait = due - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            if self.ndi is None:
                continue
            try:
                self.ndi.send(name, bgra, fps=30 if camera == "ptz" else 15, timecode=count)
            except Exception as exc:
                self.ndi_error = str(exc)
                continue
            count += 1
            self.status["frames"][camera] = count
            with self.lock:
                if self.record is not None and state is not None:
                    self.record["published"].append({"camera": camera, "seq": header.get("seq"),
                                                     "scene_t": state["t"], "rendered_mono": state["mono"],
                                                     "published_mono": time.monotonic(),
                                                     "t": round(self.scene_time(), 4), "pose": state["pose"]})

    def _reference(self, camera: str, jpeg: bytes) -> None:
        info = ensure_home()
        folder = Path(info["full_sync"]).parent / "reference"
        name = "audience.jpg" if camera == "reference_audience" else "ptz.jpg"
        (folder / name).write_bytes(jpeg)
        if (folder / "audience.jpg").stat().st_size > 20000 and (folder / "ptz.jpg").stat().st_size > 20000:
            (folder / ".rendered").write_text(datetime.now().isoformat())
            self.reference_request = False

    # recording

    def _recorder(self) -> None:
        cast = load_cast()
        audience_view = AUDIENCE.view()
        next_tick = time.monotonic()
        while True:
            next_tick += 1.0 / RECORD_RATE
            time.sleep(max(0.0, next_tick - time.monotonic()))
            with self.lock:
                record, scene = self.record, self.scene
            if record is None or scene is None:
                continue
            t = self.scene_time()
            tracked = [p["id"] for p in scene.spec.get("people", []) if "seat" not in p]
            pose = self.camera.pose()
            view = PTZ.view(*pose, self.camera.truth)
            people = scene.at(min(t, scene.duration))
            s = self.camera.state
            frame = {"t": round(t, 4), "pose": [round(v, 1) for v in pose],
                     "speeds": [round(s.pan_speed, 1), round(s.tilt_speed, 1), round(s.zoom_speed, 1)],
                     "view": view.as_json(), "people": [p.as_json() for p in people],
                     "truth": {"ptz": {p.id: truth(p, view, cast) for p in people if p.id in tracked},
                               "audience": {p.id: truth(p, audience_view, cast) for p in people if p.id in tracked}}}
            with self.lock:
                if self.record is record:
                    record["frames"].append(frame)

    def _telemetry(self) -> None:
        while True:
            time.sleep(1.0 / TELEMETRY_RATE)
            ok_t, tracking = self._app("GET", "/api/camera/tracking")
            ok_a, automation = self._app("GET", "/api/camera/automation")
            self.status["app"] = ok_t and ok_a
            if ok_a:
                self.status["armed"] = bool(automation.get("armed"))
                self.status["message"] = automation.get("message", "")
                self.status["automation"] = automation
            with self.lock:
                if self.record is not None and ok_t and ok_a:
                    self.record["telemetry"].append({"t": round(self.scene_time(), 4), "mono": time.monotonic(),
                                                     "tracking": tracking, "automation": automation})

    @staticmethod
    def _app(method: str, path: str, body: dict | None = None):
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(APP + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=0.8) as response:
                return True, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            try:
                return False, json.loads(exc.read() or b"{}")
            except Exception:
                return False, {"detail": str(exc)}
        except Exception as exc:
            return False, {"detail": str(exc)}

    def launch_app(self) -> str:
        if self.app_process is not None and self.app_process.poll() is None:
            return "already running"
        env = {**os.environ, "PRODUCTION_HUB_HOME": str(VIRTUAL_HOME)}
        env.pop("PYTHONPATH", None)
        log = open(VIRTUAL_HOME / "production-hub-dev.log", "ab")
        self.app_process = subprocess.Popen([sys.executable, "Production_Hub_App/main.py"], cwd=REPO_ROOT, env=env,
                                            stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        return f"started pid {self.app_process.pid}"

    def summary(self) -> dict:
        return {"on_air": self.on_air, "running": self.started_at is not None, "scene": self.scene_id,
                "t": round(self.scene_time(), 2), "ndi_error": self.ndi_error,
                "ndi_connections": {} if self.ndi is None else {c: self.ndi.connections(n) for c, n in
                                                                 (("ptz", PTZ_SOURCE), ("audience", AUDIENCE_SOURCE))},
                "status": {k: v for k, v in self.status.items() if k != "automation"},
                "automation": self.status.get("automation"), "pose": [round(v) for v in self.camera.pose()],
                "launch_command": launch_command(), "home": str(VIRTUAL_HOME), "app_url": APP,
                "app_process": None if self.app_process is None else self.app_process.poll()}


def _detections_from_telemetry(rows: list[dict]) -> list[dict]:
    """The app's own PTZ/Audience detections, in the fast-run format, deduplicated."""
    out, last = [], {}
    for row in rows:
        for camera in ("ptz", "audience"):
            payload = row["tracking"].get(camera) or {}
            sequence = payload.get("analyzedSequence")
            if sequence is None or last.get(camera) == sequence:
                continue
            last[camera] = sequence
            subjects = []
            for s in payload.get("subjects", []):
                b = s["bounds"]
                body = s.get("body") or None
                subjects.append({"id": s["id"], "box": [b["x"], b["y"], b["width"], b["height"]],
                                 "body": None if not body else {
                                     "head_x": body.get("headX"), "head_y": body.get("headY"), "head_top": body.get("headTop"),
                                     "shoulder_x": body.get("shoulderX"), "shoulder_y": body.get("shoulderY"),
                                     "hip_x": body.get("hipX"), "hip_y": body.get("hipY")}})
            out.append({"t": row["t"], "camera": camera, "subjects": subjects})
    return out


# --- runs -------------------------------------------------------------------------


def list_runs() -> list[dict]:
    rows = []
    if RUNS_DIR.exists():
        for folder in sorted(RUNS_DIR.iterdir(), reverse=True):
            summary = folder / "summary.json"
            if summary.is_file():
                row = json.loads(summary.read_text())
                notes = folder / "notes.json"
                row["notes"] = len(json.loads(notes.read_text())) if notes.is_file() else 0
                rows.append(row)
    return rows


# --- HTTP -------------------------------------------------------------------------

LIVE: Live | None = None


def _fast_command(body: dict, overrides: list[str], seed: int) -> list[str]:
    command = [sys.executable, "-m", "testing.tools.virtual_stage.fast", body["scene"], "--seed", str(seed),
               "--noise", body.get("noise", "typical"), "--latency", str(float(body.get("latency", 0.25))),
               "--unseen-latency", str(float(body.get("unseen_latency", fast.UNSEEN_LATENCY))),
               "--label", body.get("label", ""), "--json"]
    if body.get("truth"):
        command += ["--truth", json.dumps(body["truth"])]
    for item in overrides:
        command += ["--set", item]
    return command


def _run_subprocess(command: list[str]) -> dict:
    """Each fast run is its own process: current code, no constants leaking between runs."""
    env = {**os.environ, "PYTHONPATH": f"{REPO_ROOT / 'Production_Hub_App'}:{REPO_ROOT}"}
    done = subprocess.run(command, cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=900)
    lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
    if done.returncode != 0 or not lines:
        raise RuntimeError((done.stderr or done.stdout)[-3000:])
    return json.loads(lines[-1])


def run_fast(body: dict) -> dict:
    overrides = [line.strip() for line in body.get("overrides", []) if line.strip() and "=" in line]
    return _run_subprocess(_fast_command(body, overrides, int(body.get("seed", 0))))


def run_sweep(body: dict) -> dict:
    """One constant over several values (x seeds), in parallel; returns each run's metrics."""
    from concurrent.futures import ThreadPoolExecutor

    base = [line.strip() for line in body.get("overrides", []) if line.strip() and "=" in line]
    constant, values = body["constant"], body["values"]
    seeds = range(int(body.get("seeds", 1)))
    jobs = [(value, seed) for value in values for seed in seeds]

    def one(job):
        value, seed = job
        label = f"{body.get('label') or 'sweep'}-{constant.rsplit('.', 1)[-1]}={value}"
        try:
            result = _run_subprocess(_fast_command({**body, "label": label}, base + [f"{constant}={value}"], seed))
            return {"value": value, "seed": seed, **result}
        except Exception as exc:
            return {"value": value, "seed": seed, "error": str(exc)[-500:]}
    with ThreadPoolExecutor(max_workers=max(1, min(len(jobs), (os.cpu_count() or 4) - 2))) as pool:
        return {"constant": constant, "results": list(pool.map(one, jobs))}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        return

    def _send(self, code: int, body: bytes, kind: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, payload, code: int = 200) -> None:
        self._send(code, json.dumps(payload).encode(), "application/json")

    def _body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(length) or b"{}") if length else {}

    def _video(self, path: Path) -> None:
        """MP4 with Range support, so the browser can seek the recording."""
        if not path.is_file():
            self._send(404, b"not found", "text/plain")
            return
        size = path.stat().st_size
        start, end = 0, size - 1
        ranged = self.headers.get("Range", "")
        if ranged.startswith("bytes="):
            a, _, b = ranged[6:].partition("-")
            start = int(a or 0)
            end = min(size - 1, int(b) if b else min(size - 1, start + 4 * 1024 * 1024))
        with open(path, "rb") as f:
            f.seek(start)
            body = f.read(end - start + 1)
        self.send_response(206 if ranged else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(len(body)))
        if ranged:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        self.wfile.write(body)

    def _file(self, path: Path) -> None:
        if not path.is_file():
            self._send(404, b"not found", "text/plain")
            return
        kinds = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".png": "image/png",
                 ".jpg": "image/jpeg", ".json": "application/json", ".svg": "image/svg+xml"}
        self._send(200, path.read_bytes(), kinds.get(path.suffix, "application/octet-stream"))

    def do_GET(self):  # noqa: N802
        try:
            path = urllib.parse.urlparse(self.path).path
            if path in ("/", "/index.html"):
                return self._file(WEB_DIR / "index.html")
            if path.startswith("/web/"):
                return self._file(WEB_DIR / path[5:].replace("..", ""))
            if path.startswith("/people/"):
                return self._file(PEOPLE_DIR / Path(path).name)
            if path.startswith("/recordings/"):
                parts = path.split("/")
                name = "".join(c for c in parts[2] if c.isalnum() or c in "-_")
                return self._video(playable_recording(name, Path(parts[3]).stem))
            if path.startswith("/api/recordings/"):
                from datetime import datetime as _dt
                from testing.tools.virtual_stage.paths import RECORDINGS_ROOT
                name = "".join(c for c in path.split("/")[3] if c.isalnum() or c in "-_")
                manifest = json.loads((RECORDINGS_ROOT / name / "manifest.json").read_text())
                return self._json({**manifest, "start": _dt.fromisoformat(manifest["started_at"]).timestamp(),
                                   "end": _dt.fromisoformat(manifest["ended_at"]).timestamp()})
            if path.startswith("/reference/"):
                return self._file(_reference_photo(Path(path).name))
            if path == "/api/world":
                return self._json(world_payload())
            if path == "/api/scenes":
                return self._json(list_scenes())
            if path.startswith("/api/scenes/"):
                name = Path(path).name
                spec = json.loads((SCENES_DIR / f"{name}.json").read_text())
                scene = Scene(spec)
                step = 3   # 10 Hz preview
                tracks = {pid: [s.as_json() for s in states[::step]] for pid, states in scene.tracks.items()}
                pose = scene.initial_pose(PTZ)
                return self._json({"spec": spec, "tracks": tracks, "rate": 30 / step, "pose": pose,
                                   "view": PTZ.view(*pose).as_json()})
            if path == "/api/runs":
                return self._json(list_runs())
            if path.startswith("/api/runs/"):
                parts = path.split("/")
                folder = RUNS_DIR / parts[3]
                if len(parts) > 4 and parts[4] == "notes":
                    notes = folder / "notes.json"
                    return self._json(json.loads(notes.read_text()) if notes.is_file() else [])
                return self._file(folder / "run.json")
            if path == "/api/live":
                return self._json(LIVE.summary())
            self._send(404, b"not found", "text/plain")
        except Exception as exc:
            traceback.print_exc()
            self._json({"error": str(exc)}, 500)

    def do_POST(self):  # noqa: N802
        try:
            path = urllib.parse.urlparse(self.path).path
            body = self._body()
            if path == "/api/fast":
                return self._json(run_fast(body))
            if path == "/api/sweep":
                return self._json(run_sweep(body))
            if path.startswith("/api/runs/") and path.endswith("/notes"):
                folder = RUNS_DIR / path.split("/")[3]
                notes_path = folder / "notes.json"
                notes = json.loads(notes_path.read_text()) if notes_path.is_file() else []
                if body.get("delete") is not None:
                    notes = [n for k, n in enumerate(notes) if k != int(body["delete"])]
                else:
                    notes.append({"t": round(float(body["t"]), 2), "verdict": body.get("verdict", "note"),
                                  "text": str(body.get("text", ""))[:2000], "created": datetime.now().isoformat(timespec="seconds")})
                    notes.sort(key=lambda n: n["t"])
                notes_path.write_text(json.dumps(notes, indent=1))
                return self._json(notes)
            if path.startswith("/api/scenes/"):
                name = "".join(c for c in Path(path).name if c.isalnum() or c in "-_")
                Scene(body)  # validate before saving
                (SCENES_DIR / f"{name}.json").write_text(json.dumps(body, indent=1) + "\n")
                return self._json({"ok": True, "id": name})
            if path == "/api/debug/snapshot":
                import base64
                folder = RUNS_DIR.parent / "debug"
                folder.mkdir(parents=True, exist_ok=True)
                name = "".join(c for c in body.get("name", "snapshot") if c.isalnum() or c in "-_")
                (folder / f"{name}.png").write_bytes(base64.b64decode(body["png"].split(",", 1)[1]))
                return self._json({"ok": True, "path": str(folder / f"{name}.png")})
            if path == "/api/live/on-air":
                info = LIVE.go_on_air()
                if body.get("scene"):
                    LIVE.load(body["scene"], body.get("truth"))
                return self._json({**info, **LIVE.summary()})
            if path == "/api/live/off-air":
                LIVE.on_air = False
                return self._json(LIVE.summary())
            if path == "/api/live/start":
                LIVE.go_on_air()
                LIVE.start_run(body["scene"], body.get("truth"), body.get("label", ""))
                return self._json(LIVE.summary())
            if path == "/api/live/stop":
                run_id = LIVE.stop_run()
                return self._json({"id": run_id, **LIVE.summary()})
            if path == "/api/live/launch-app":
                ensure_home()
                return self._json({"result": LIVE.launch_app(), **LIVE.summary()})
            if path == "/api/live/rebuild-home":
                info = ensure_home(rebuild=True, truth=CameraTruth.from_json(body.get("truth")))
                LIVE.reference_request = True
                return self._json(info)
            self._send(404, b"not found", "text/plain")
        except Exception as exc:
            traceback.print_exc()
            self._json({"error": str(exc)}, 500)


def playable_recording(name: str, camera: str) -> Path:
    """The diagnostic recording as browser-playable H.264, retimed to real time.

    Qt Multimedia writes MPEG-4 Part 2 stamped 30 fps while delivering ~10-15
    unevenly, so the file plays ~3x fast. The copy (cached under outputs/)
    stretches it over the manifest's start..end, so video time = seconds since
    the recording started (still ±1-2 s where delivery was uneven).
    """
    from datetime import datetime as _dt
    from testing.tools.virtual_stage.paths import OUTPUT_ROOT, RECORDINGS_ROOT
    folder = RECORDINGS_ROOT / name
    manifest = json.loads((folder / "manifest.json").read_text())
    source = folder / manifest["files"][camera]
    out = OUTPUT_ROOT / "recordings" / name / f"{camera}.mp4"
    if out.is_file():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    real = _dt.fromisoformat(manifest["ended_at"]).timestamp() - _dt.fromisoformat(manifest["started_at"]).timestamp()
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(source)],
                           capture_output=True, text=True, check=True)
    factor = real / float(probe.stdout.strip())
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(source), "-vf", f"setpts=PTS*{factor:.5f},scale=960:-2",
                    "-r", "15", "-c:v", "libx264", "-preset", "veryfast", "-crf", "26", "-an", "-movflags", "+faststart",
                    str(out.with_suffix(".tmp.mp4"))], check=True)
    out.with_suffix(".tmp.mp4").rename(out)
    return out


def _reference_photo(name: str) -> Path:
    from testing.tools.virtual_stage.paths import LIVE_HOME
    active = json.loads((LIVE_HOME / "calibration" / "active-map.json").read_text())["active_map"]
    folder = Path(active).parent
    return {"audience.jpg": folder / "reference" / "audience.jpg", "ptz.jpg": folder / "reference" / "ptz.jpg",
            "ptz-wide.jpg": folder / "sweep" / "02-structural-wide" / "ptz.jpg"}.get(name, Path("/nonexistent"))


# --- WebSocket (renderer) ----------------------------------------------------------


def serve_websocket() -> None:
    from websockets.sync.server import serve

    def handler(connection):
        stop = threading.Event()

        def push():
            period = 1.0 / STATE_RATE
            next_tick = time.monotonic()
            while not stop.is_set():
                next_tick += period
                try:
                    connection.send(json.dumps(LIVE.state()))
                except Exception:
                    stop.set()
                    return
                time.sleep(max(0.0, next_tick - time.monotonic()))

        threading.Thread(target=push, daemon=True).start()
        try:
            for message in connection:
                if isinstance(message, bytes) and len(message) > 4:
                    (size,) = struct.unpack("<I", message[:4])
                    header = json.loads(message[4:4 + size])
                    LIVE.frame(header, message[4 + size:])
        finally:
            stop.set()

    with serve(handler, "127.0.0.1", WS_PORT, max_size=16 * 1024 * 1024, compression=None) as server:
        server.serve_forever()


def main() -> int:
    global LIVE
    LIVE = Live()
    threading.Thread(target=serve_websocket, daemon=True, name="ws").start()
    server = ThreadingHTTPServer(("127.0.0.1", HTTP_PORT), Handler)
    server.daemon_threads = True
    print(f"Virtual stage: http://127.0.0.1:{HTTP_PORT}/  (AW camera 127.0.0.1:{AW_PORT}, renderer ws :{WS_PORT})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
