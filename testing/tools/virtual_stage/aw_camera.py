"""A virtual Panasonic AW-HE120 that answers the real AW HTTP CGI.

Production Hub's PanasonicAwpClient talks to ``http://<camera_ip>/cgi-bin/
aw_ptz?cmd=...&res=1``. Point ``panasonic.camera_ip`` at ``127.0.0.1:8650``
and it drives this instead, with no change to the app.

Motion follows the real camera: speeds latch until the next command, a
command acts after ``command_delay`` and the motor eases toward it over
``response``; pan/tilt rates are the measured AW-HE120 table (with the
camera's own zoom slowdown) times CameraTruth's per-axis, zoom-dependent
error; replies use the camera's lower-case echo format (``aPC``, ``gz``,
``pTS``). Every command is logged with its arrival time for the run record.
"""
from __future__ import annotations

import math
import re
import threading
import time
import urllib.parse
from collections import deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from testing.tools.virtual_stage.optics import PAN_LIMITS, TILT_LIMITS, ZOOM_LIMITS, CameraTruth

TICK = 0.005
ABSOLUTE_SPEED = (2600.0, 1800.0, 900.0)  # units/s for #APC / #AXZ / preset moves


@dataclass
class MotorState:
    pan: float
    tilt: float
    zoom: float
    pan_speed: float = 50.0   # what the motor is doing now (eased)
    tilt_speed: float = 50.0
    zoom_speed: float = 50.0


class VirtualAwCamera:
    def __init__(self, pose=(43713, 33946, 2238), truth: CameraTruth | None = None, clock=time.monotonic):
        self.truth = truth or CameraTruth()
        self.clock = clock
        self.state = MotorState(*map(float, pose))
        self.requested = [50, 50, 50]
        self.pending: deque = deque()
        self.target: list[float | None] = [None, None, None]   # absolute moves in progress
        self.presets: dict[int, tuple[float, float, float]] = {}
        self.commands: list[dict] = []      # every command, for the run record
        self.history: deque = deque(maxlen=4000)  # (t, pan, tilt, zoom), 20 s at 200 Hz
        self.lock = threading.RLock()
        self.power = True
        self._last = self.clock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- physics -----------------------------------------------------------------

    def step(self, now: float | None = None) -> None:
        with self.lock:
            now = self.clock() if now is None else now
            while self._last < now:
                dt = min(TICK, now - self._last)
                self._advance(self._last + dt, dt)
                self._last += dt
            self.history.append((now, self.state.pan, self.state.tilt, self.state.zoom))

    def _advance(self, at: float, dt: float) -> None:
        while self.pending and self.pending[0][0] <= at:
            _, kind, args = self.pending.popleft()
            if kind == "pan_tilt":
                self.requested[0], self.requested[1] = args
                self.target[0] = self.target[1] = None
            elif kind == "zoom":
                self.requested[2] = args[0]
                self.target[2] = None
            elif kind == "absolute":
                for axis, value in args:
                    self.target[axis] = value
        s, truth = self.state, self.truth
        alpha = 1.0 if truth.response <= 0 else 1 - math.exp(-dt / truth.response)
        s.pan_speed += (self.requested[0] - s.pan_speed) * alpha
        s.tilt_speed += (self.requested[1] - s.tilt_speed) * alpha
        s.zoom_speed += (self.requested[2] - s.zoom_speed) * alpha
        # An AW speed above 50 lowers the pan/tilt coordinates; zoom is not inverted.
        for axis, name, offset in ((0, "pan", s.pan_speed - 50), (1, "tilt", s.tilt_speed - 50)):
            if self.target[axis] is not None:
                current = getattr(s, name)
                gap = self.target[axis] - current
                move = math.copysign(min(abs(gap), ABSOLUTE_SPEED[axis] * dt), gap)
                setattr(s, name, current + move)
                if abs(gap) < 0.5:
                    self.target[axis] = None
            elif abs(offset) > 0.05:
                rate = truth.rate(name, abs(offset), s.zoom)
                setattr(s, name, getattr(s, name) - math.copysign(rate * dt, offset))
        if self.target[2] is not None:
            gap = self.target[2] - s.zoom
            s.zoom += math.copysign(min(abs(gap), ABSOLUTE_SPEED[2] * dt), gap)
            if abs(gap) < 0.5:
                self.target[2] = None
        else:
            s.zoom += (s.zoom_speed - 50) / 49.0 * truth.zoom_units_per_second * dt
        s.pan = max(PAN_LIMITS[0], min(PAN_LIMITS[1], s.pan))
        s.tilt = max(TILT_LIMITS[0], min(TILT_LIMITS[1], s.tilt))
        s.zoom = max(ZOOM_LIMITS[0], min(ZOOM_LIMITS[1], s.zoom))

    def pose(self) -> tuple[float, float, float]:
        with self.lock:
            return self.state.pan, self.state.tilt, self.state.zoom

    def pose_at(self, t: float) -> tuple[float, float, float]:
        """Pose at an earlier moment (frame capture), from the 200 Hz history."""
        with self.lock:
            best = None
            for item in reversed(self.history):
                best = item
                if item[0] <= t:
                    break
            return (best[1], best[2], best[3]) if best else self.pose()

    def set_pose(self, pan: float, tilt: float, zoom: float) -> None:
        with self.lock:
            self.state = MotorState(float(pan), float(tilt), float(zoom))
            self.requested = [50, 50, 50]
            self.pending.clear()
            self.target = [None, None, None]

    def start(self) -> "VirtualAwCamera":
        def run():
            while not self._stop.wait(TICK):
                self.step()
        self._last = self.clock()
        self._thread = threading.Thread(target=run, name="virtual-aw-motor", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    # --- protocol ------------------------------------------------------------------

    def handle(self, command: str, endpoint: str = "aw_ptz") -> str:
        now = self.clock()
        with self.lock:
            self.step(now)
            reply = self._reply(command, endpoint, now)
            self.commands.append({"t": now, "wall": time.time(), "cmd": command, "endpoint": endpoint, "reply": reply,
                                  "pose": [round(self.state.pan, 1), round(self.state.tilt, 1), round(self.state.zoom, 1)]})
            return reply

    def _reply(self, command: str, endpoint: str, now: float) -> str:
        delay = self.truth.command_delay
        if endpoint == "aw_cam":
            return command
        if command == "#APC":
            return f"aPC{round(self.state.pan):04X}{round(self.state.tilt):04X}"
        if command == "#GZ":
            return f"gz{round(self.state.zoom):03X}"
        if m := re.fullmatch(r"#PTS(\d\d)(\d\d)", command):
            pan, tilt = (max(1, min(99, int(v))) for v in m.groups())
            self.pending.append((now + delay, "pan_tilt", (pan, tilt)))
            return f"pTS{pan:02d}{tilt:02d}"
        if m := re.fullmatch(r"#Z(\d\d)", command):
            value = max(1, min(99, int(m.group(1))))
            self.pending.append((now + delay, "zoom", (value,)))
            return f"zS{value:02d}"
        if m := re.fullmatch(r"#APC([0-9A-Fa-f]{4})([0-9A-Fa-f]{4})", command):
            pan, tilt = int(m.group(1), 16), int(m.group(2), 16)
            self.pending.append((now + delay, "absolute", ((0, pan), (1, tilt))))
            return f"aPC{pan:04X}{tilt:04X}"
        if m := re.fullmatch(r"#AXZ([0-9A-Fa-f]{3})", command):
            zoom = int(m.group(1), 16)
            self.pending.append((now + delay, "absolute", ((2, zoom),)))
            return f"axz{zoom:03X}"
        if m := re.fullmatch(r"#R(\d\d)", command):
            preset = self.presets.get(int(m.group(1)))
            if preset:
                self.pending.append((now + delay, "absolute", ((0, preset[0]), (1, preset[1]), (2, preset[2]))))
            return f"s{m.group(1)}"
        if m := re.fullmatch(r"#M(\d\d)", command):
            self.presets[int(m.group(1))] = self.pose()
            return f"s{m.group(1)}"
        if command in ("#O", "#On"):
            self.power = True
            return "p1"
        if command == "#Of":
            self.power = False
            return "p0"
        # Focus, white balance, menus and the rest: accepted and echoed.
        return command[1:2].lower() + command[2:] if command.startswith("#") else command


class AwHttpServer:
    """The camera's HTTP front: /cgi-bin/aw_ptz and /cgi-bin/aw_cam."""

    def __init__(self, camera: VirtualAwCamera, host: str = "127.0.0.1", port: int = 8650):
        self.camera = camera
        camera_ref = camera

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                return

            def do_GET(self):  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                query = urllib.parse.parse_qs(parsed.query)
                command = (query.get("cmd") or [""])[0]
                endpoint = "aw_cam" if parsed.path.endswith("aw_cam") else "aw_ptz"
                if not parsed.path.startswith("/cgi-bin/") or not command:
                    self.send_response(404)
                    self.end_headers()
                    return
                time.sleep(camera_ref.truth.query_delay)
                body = camera_ref.handle(command, endpoint).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer((host, port), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, name="virtual-aw-http", daemon=True)

    def start(self) -> "AwHttpServer":
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
