"""The two cameras: where they are, where they point, what they see.

PTZ (Panasonic AW-HE120). Motor units are the AW protocol's: pan spans
+/-175 degrees over 0x2D08..0xD2F7 and tilt uses the same 121.4 units per
degree. Pan coordinates grow as the camera turns left (an AW speed above 50
lowers pan and turns right; see velocity_controller.update). Tilt
coordinates grow as it looks down; 0x8000 is level, and the real sweep's
foreground pose (36249, 28.7 degrees down) sits near the 30-degree limit.

The lens is a pinhole that zooms about the frame centre. Its field of view
comes from speed_model.frame_units (the frame width the controller
believes), times a per-zoom ``fov_scale`` that defaults to 1. The tilt
frame is the true 16:9 one (0.5625 of the width), not the controller's 0.75,
so tilt already runs ~1.33x faster in picture terms than the model thinks.
``CameraTruth`` adds per-axis, zoom-dependent rate errors on top; the
defaults land near what live showed (tilt ~2x the model at zoom 2600-3000,
pan smaller).

Audience: fixed, wide, pinhole (the real lens has some barrel distortion
this does not model).
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np

from production_hub.integrations.panasonic_awp import speed_model

UNITS_PER_DEGREE = 121.4
ASPECT = 16 / 9
PAN_LIMITS = (0x2D08, 0xD2F7)
TILT_LIMITS = (0x5555, 0x8E38)
ZOOM_LIMITS = (0x555, 0xFFF)


def _table(points: dict, zoom: float) -> float:
    """Log-linear in value between zoom points, flat beyond them."""
    keys = sorted(points)
    zoom = max(keys[0], min(keys[-1], zoom))
    for z0, z1 in zip(keys, keys[1:]):
        if z0 <= zoom <= z1:
            a, b = points[z0], points[z1]
            f = (zoom - z0) / (z1 - z0)
            return math.exp(math.log(a) + (math.log(b) - math.log(a)) * f)
    return points[keys[0]]


@dataclass
class CameraTruth:
    """How the virtual AW-HE120 really behaves, against the speed model."""
    pan_rate_error: dict = field(default_factory=lambda: {1365: 1.0, 2238: 1.15, 2800: 1.35, 3500: 1.3})
    tilt_rate_error: dict = field(default_factory=lambda: {1365: 1.0, 2238: 1.25, 2800: 1.55, 3500: 1.4})
    # Lens width against speed_model.frame_units, fitted to the sweep photos.
    fov_scale: dict = field(default_factory=lambda: {1365: 0.876, 2238: 0.960, 4095: 0.960})
    command_delay: float = 0.15      # seconds from HTTP command to the motor acting on it
    response: float = 0.12           # first-order motor speed response
    zoom_units_per_second: float = 900.0   # at full zoom speed (offset 49), linear in offset
    query_delay: float = 0.012       # HTTP reply time for #APC / #GZ

    def rate(self, axis: str, offset: float, zoom: float) -> float:
        table = self.pan_rate_error if axis == "pan" else self.tilt_rate_error
        return speed_model.rate(axis, abs(offset), zoom) * _table(table, zoom)

    def as_json(self) -> dict:
        return {k: ({str(z): v for z, v in val.items()} if isinstance(val, dict) else val)
                for k, val in asdict(self).items()}

    @classmethod
    def from_json(cls, payload: dict | None) -> "CameraTruth":
        truth = cls()
        for key, value in (payload or {}).items():
            if isinstance(value, dict):
                value = {int(float(z)): float(v) for z, v in value.items()}
            setattr(truth, key, value)
        return truth


@dataclass
class PtzRig:
    # Fitted to the calibration photos (fit_room.py).
    position: tuple = (0.274, 2.526, 10.731)
    pan_center: int = 43660    # pan facing straight down the room (-z)
    tilt_level: int = 33148    # the mount tilts ~3 degrees from the AW's own level

    def hfov(self, zoom: float, truth: CameraTruth | None = None) -> float:
        scale = _table((truth or DEFAULT_TRUTH).fov_scale, zoom)
        return speed_model.frame_units("pan", zoom) * scale / UNITS_PER_DEGREE

    def view(self, pan: float, tilt: float, zoom: float, truth: CameraTruth | None = None) -> "View":
        yaw = (self.pan_center - pan) / UNITS_PER_DEGREE
        pitch = (tilt - self.tilt_level) / UNITS_PER_DEGREE
        return View(self.position, yaw, pitch, self.hfov(zoom, truth))

    def pose_for_point(self, point, zoom: float) -> tuple[int, int, int]:
        dx, dy, dz = (np.asarray(point, float) - np.asarray(self.position, float))
        yaw = math.degrees(math.atan2(dx, -dz))
        pitch = math.degrees(math.atan2(-dy, math.hypot(dx, dz)))
        return (round(self.pan_center - yaw * UNITS_PER_DEGREE),
                round(self.tilt_level + pitch * UNITS_PER_DEGREE), round(zoom))

    def zoom_for_hfov(self, degrees: float, truth: CameraTruth | None = None) -> int:
        low, high = ZOOM_LIMITS
        for _ in range(40):
            mid = (low + high) / 2
            if self.hfov(mid, truth) > degrees:
                low = mid
            else:
                high = mid
        return round((low + high) / 2)


@dataclass
class AudienceRig:
    # Fitted to the reference Audience photo (fit_room.py).
    position: tuple = (0.002, 2.364, 12.196)
    yaw: float = 0.139
    pitch: float = 22.607
    hfov: float = 79.04

    def view(self) -> "View":
        return View(self.position, self.yaw, self.pitch, self.hfov)


@dataclass(frozen=True)
class View:
    """A pinhole camera: yaw right and pitch down in degrees, horizontal FOV."""
    position: tuple
    yaw: float
    pitch: float
    hfov: float

    @property
    def vfov(self) -> float:
        return math.degrees(2 * math.atan(math.tan(math.radians(self.hfov) / 2) / ASPECT))

    def basis(self):
        y, p = math.radians(self.yaw), math.radians(self.pitch)
        sy, cy, sp, cp = math.sin(y), math.cos(y), math.sin(p), math.cos(p)
        forward = np.array([sy * cp, -sp, -cy * cp])
        right = np.array([cy, 0.0, sy])
        up = np.array([sy * sp, cp, -cy * sp])   # right x forward
        return right, up, forward

    def project(self, points) -> np.ndarray:
        """(N, 3) world points -> (N, 3) of (u, v, depth); u, v normalised 0..1, v down."""
        points = np.atleast_2d(np.asarray(points, float))
        right, up, forward = self.basis()
        d = points - np.asarray(self.position, float)
        x, y, z = d @ right, d @ up, d @ forward
        tx = math.tan(math.radians(self.hfov) / 2)
        ty = tx / ASPECT
        z_safe = np.where(z > 1e-6, z, np.nan)
        return np.stack([0.5 + x / (2 * tx * z_safe), 0.5 - y / (2 * ty * z_safe), z], axis=1)

    def ray(self, u: float, v: float) -> np.ndarray:
        right, up, forward = self.basis()
        tx = math.tan(math.radians(self.hfov) / 2)
        ty = tx / ASPECT
        direction = forward + right * (u - 0.5) * 2 * tx - up * (v - 0.5) * 2 * ty
        return direction / np.linalg.norm(direction)

    def as_json(self) -> dict:
        return {"position": list(self.position), "yaw": self.yaw, "pitch": self.pitch,
                "hfov": self.hfov, "vfov": self.vfov}


DEFAULT_TRUTH = CameraTruth()
PTZ = PtzRig()
AUDIENCE = AudienceRig()
