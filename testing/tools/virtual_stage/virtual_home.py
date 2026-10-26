"""A PRODUCTION_HUB_HOME for Production Hub Dev that sees only virtual cameras.

The profile is the live one (read, never written), so tracking and framing
settings match what runs on Sunday. Only what must change is changed:

- panasonic.camera_ip -> the virtual AW-HE120 on 127.0.0.1:8650;
- both video sources -> NDI ("Virtual Stage - PTZ Cam" / "... - Audience
  Cam"). Live, the PTZ arrives through a capture card; here both arrive as
  NDI, which reaches the same tracking service;
- API on its own port (1347) so it can run beside another instance;
- ProPresenter, OBS, MIDI and VISCA off: a virtual run must never reach a
  production service;
- the calibration is generated for the virtual cameras (calibration.py), and
  the stage/podium regions are projected from the venue into the virtual
  Audience camera.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import numpy as np

from testing.tools.virtual_stage.calibration import copy_placeholder_images, write_calibration
from testing.tools.virtual_stage.optics import AUDIENCE, CameraTruth
from testing.tools.virtual_stage.paths import LIVE_HOME, VIRTUAL_HOME

AW_PORT = 8650
API_PORT = 1347
PTZ_SOURCE = "Virtual Stage - PTZ Cam"
AUDIENCE_SOURCE = "Virtual Stage - Audience Cam"

# Region polygons on the floor plan (x, z) and the height they sit at.
REGIONS = [
    ("virtual-stage", "Stage", "stage", [(-4.6, -4.4), (4.6, -4.4), (4.6, 0.0), (-4.6, 0.0)], 0.55),
    ("virtual-front", "Front of stage", "front_stage", [(-3.0, 0.0), (3.0, 0.0), (3.0, 2.0), (-3.0, 2.0)], 0.0),
    ("virtual-podium", "Podium", "podium", [(-0.8, -3.0), (0.8, -3.0), (0.8, -1.75), (-0.8, -1.75)], 0.55),
]


def _project_region(points, height: float, raise_to: float = 1.7) -> list[dict]:
    """Audience-image outline of a floor region extruded to head height."""
    view = AUDIENCE.view()
    corners = [(x, y, z) for x, z in points for y in (height, height + raise_to)]
    uv = view.project(np.array(corners))[:, :2]
    hull = _hull([tuple(p) for p in uv.tolist()])
    return [{"x": round(min(1, max(0, x)), 5), "y": round(min(1, max(0, y)), 5)} for x, y in hull]


def _hull(points):
    points = sorted(set(points))
    if len(points) <= 2:
        return points

    def cross(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
    lower, upper = [], []
    for p in points:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(points):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def build_profile(live_profile: dict, calibration_reference: str) -> dict:
    profile = copy.deepcopy(live_profile)
    integrations = profile["integrations"]
    integrations["panasonic"].update({"enabled": True, "camera_ip": f"127.0.0.1:{AW_PORT}", "request_timeout_seconds": 1.0})
    video = integrations["video"]
    video.update({"enabled": True, "audience_enabled": True, "audience_source_type": "ndi",
                  "audience_ndi_source_name": AUDIENCE_SOURCE, "ptz_enabled": True, "ptz_source_type": "ndi",
                  "ptz_ndi_source_name": PTZ_SOURCE, "ptz_device_id": "", "audience_device_id": "",
                  "audience_auto_connect": True, "ptz_auto_connect": True, "recording_fps": 10.0})
    for name in ("propresenter", "obs", "midi", "visca"):
        if isinstance(integrations.get(name), dict):
            integrations[name]["enabled"] = False
    profile["api"].update({"port": API_PORT, "bind_host": "127.0.0.1", "lan_access_enabled": False, "access_token": ""})
    tracking = integrations["camera_tracking"]
    tracking["enabled"] = True
    tracking["automation"]["mode"] = "off"
    tracking["scene_regions"] = [{
        "id": rid, "name": name, "kind": kind, "enabled": True, "color": "#25d0c8",
        "points": _project_region(points, height), "source": "audience", "suggested": False,
        "coordinate_space": "calibration_reference", "calibration_reference": calibration_reference,
        "confidence": 1.0, "generated_at": "", "generation_method": "virtual stage venue", "support_points": 0,
        "supporting_poses": []} for rid, name, kind, points, height in REGIONS]
    profile["app_name"] = "Production Hub (Virtual Stage)"
    return profile


def ensure_home(home: Path = VIRTUAL_HOME, *, truth: CameraTruth | None = None, rebuild: bool = False) -> dict:
    """Create (or refresh) the virtual home. Returns its paths and settings."""
    home.mkdir(parents=True, exist_ok=True)
    active = home / "calibration" / "active-map.json"
    if rebuild or not active.is_file():
        full_sync = write_calibration(home, truth)
        copy_placeholder_images(full_sync)
    else:
        full_sync = Path(json.loads(active.read_text())["active_map"])
    created = json.loads(full_sync.read_text())["created_at"]
    live = json.loads((LIVE_HOME / "config" / "default_profile.json").read_text())
    config = home / "config"
    config.mkdir(parents=True, exist_ok=True)
    (config / "default_profile.json").write_text(json.dumps(build_profile(live, created), indent=2))
    return {"home": str(home), "full_sync": str(full_sync), "api": f"http://127.0.0.1:{API_PORT}",
            "aw": f"127.0.0.1:{AW_PORT}", "ptz_source": PTZ_SOURCE, "audience_source": AUDIENCE_SOURCE}


def launch_command(home: Path = VIRTUAL_HOME) -> str:
    from testing.tools.virtual_stage.paths import REPO_ROOT
    return (f"cd {json.dumps(str(REPO_ROOT))} && PRODUCTION_HUB_HOME={json.dumps(str(home))} "
            "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3 Production_Hub_App/main.py")
