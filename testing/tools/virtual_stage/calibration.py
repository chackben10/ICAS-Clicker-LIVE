"""An approved Audience-to-PTZ calibration for the virtual cameras.

It mirrors the live sweep (calibration-sweeps/20260811-165212): the same 11
motor poses, a reference pose at zoom 2238, and a 3x3 grid plus a foreground
pose at the widest zoom. For each pose it does what a perfect feature matcher
would: cast rays through a grid of PTZ pixels into the room, take the first
surface hit (wall, pew, step), project that point into the Audience camera,
and fit a homography with RANSAC as the app's calibration does. The two
cameras are not at the same place, so the homography carries real parallax
error, as live.

The files are written in the app's schema and loaded back through
PtzGeometryModel.load_active, the same call Production Hub makes.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import cv2
import numpy as np

from testing.tools.virtual_stage.optics import AUDIENCE, PTZ, CameraTruth
from testing.tools.virtual_stage.venue import VENUE

SIZE = (1920, 1080)
# (name, pan, tilt, zoom), as the live sweep.
SWEEP = [
    ("reference", 43713, 33946, 2238),
    ("structural-wide", 43713, 33946, 1365),
    ("upper-left", 41664, 33945, 1365),
    ("upper-right", 45760, 33945, 1365),
    ("middle-right", 45760, 34969, 1365),
    ("middle-center", 43712, 34969, 1365),
    ("middle-left", 41664, 34969, 1365),
    ("lower-left", 41664, 35993, 1365),
    ("lower-center", 43712, 35993, 1365),
    ("lower-right", 45760, 35993, 1365),
    ("foreground-center", 43712, 36249, 1365),
]


def first_hits(view, grid=(32, 18)) -> list[tuple[float, float, np.ndarray]]:
    """(u, v, world point) for rays through a pixel grid that hit the room."""
    boxes = VENUE.boxes
    lo = np.array([b.min for b in boxes], float)
    hi = np.array([b.max for b in boxes], float)
    origin = np.asarray(view.position, float)
    hits = []
    for j in range(grid[1]):
        for i in range(grid[0]):
            u, v = (i + 0.5) / grid[0], (j + 0.5) / grid[1]
            d = view.ray(u, v)
            with np.errstate(divide="ignore", invalid="ignore"):
                t1, t2 = (lo - origin) / d, (hi - origin) / d
            near = np.nanmax(np.minimum(t1, t2), axis=1)
            far = np.nanmin(np.maximum(t1, t2), axis=1)
            near = np.where(near > 1e-3, near, far)
            ok = (near <= far) & (far > 1e-3)
            if ok.any():
                t = near[ok].min()
                hits.append((u, v, origin + d * t))
    return hits


def pose_homography(pan, tilt, zoom, truth=None):
    view = PTZ.view(pan, tilt, zoom, truth)
    audience = AUDIENCE.view()
    ptz_pts, aud_pts, stage = [], [], []
    for u, v, point in first_hits(view):
        a = audience.project(point)[0]
        if a[2] > 0 and 0 <= a[0] <= 1 and 0 <= a[1] <= 1:
            ptz_pts.append((u * SIZE[0], v * SIZE[1]))
            aud_pts.append((a[0] * SIZE[0], a[1] * SIZE[1]))
            stage.append(point[2] < 2.5)
    # The live sweep's landmarks crowd the stage end; fit there when there
    # is enough of it, so the map is right where people are.
    stage = np.array(stage)
    if stage.sum() >= 30:
        ptz_pts = [p for p, s in zip(ptz_pts, stage) if s]
        aud_pts = [a for a, s in zip(aud_pts, stage) if s]
    ptz_pts, aud_pts = np.float32(ptz_pts), np.float32(aud_pts)
    matrix, inliers = cv2.findHomography(ptz_pts, aud_pts, cv2.RANSAC, 6.0)
    projected = cv2.perspectiveTransform(ptz_pts[None], matrix)[0]
    errors = np.linalg.norm(projected - aud_pts, axis=1)
    return matrix, ptz_pts, aud_pts, errors, int(inliers.sum())


def write_calibration(home: Path, truth: CameraTruth | None = None) -> Path:
    stamp = datetime.now(UTC)
    folder = home / "calibration-sweeps" / ("virtual-" + stamp.strftime("%Y%m%d-%H%M%S"))
    (folder / "reference").mkdir(parents=True, exist_ok=True)
    poses, reference = [], None
    for index, (name, pan, tilt, zoom) in enumerate(SWEEP, start=1):
        matrix, ptz_pts, aud_pts, errors, inliers = pose_homography(pan, tilt, zoom, truth)
        if reference is None:
            reference = (matrix, ptz_pts, aud_pts, errors, inliers)
        inverse = np.linalg.inv(matrix)
        to_pose = inverse @ reference[0]
        poses.append({
            "index": index, "name": name, "status": "accepted", "confidence_score": 0.9,
            "motor_position": {"name": name, "pan": pan, "tilt": tilt, "zoom": zoom},
            "ptz_size": list(SIZE), "audience_size": list(SIZE),
            "ptz_to_audience": (matrix / matrix[2, 2]).tolist(),
            "audience_to_ptz": (inverse / inverse[2, 2]).tolist(),
            "reference_ptz_to_pose": (to_pose / to_pose[2, 2]).tolist(),
            "source": "virtual stage ray-cast",
            "ptz_link": {"inliers": inliers, "median_error_pixels": float(np.median(errors))},
        })
    matrix, ptz_pts, aud_pts, errors, inliers = reference
    correspondences = [{"audience_x": float(a[0]), "audience_y": float(a[1]), "ptz_x": float(p[0]),
                        "ptz_y": float(p[1]), "error_pixels": float(e)}
                       for p, a, e in zip(ptz_pts, aud_pts, errors)]
    markers = [{"marker_id": k, "audience_x": c["audience_x"], "audience_y": c["audience_y"],
                "ptz_x": c["ptz_x"], "ptz_y": c["ptz_y"], "error_pixels": c["error_pixels"],
                "repeatability": 1, "structure_score": 0.6, "stability": "virtual"}
               for k, c in enumerate(correspondences, start=1)]
    inverse = np.linalg.inv(matrix)
    (folder / "reference" / "calibration.json").write_text(json.dumps({
        "created_at": stamp.isoformat(),
        "alignment": {"status": "accepted", "audience_size": list(SIZE), "ptz_size": list(SIZE),
                      "audience_to_ptz": (inverse / inverse[2, 2]).tolist(), "correspondences": correspondences,
                      "inliers": inliers, "median_error_pixels": float(np.median(errors)),
                      "confidence_score": 0.9},
        "artifacts": {"audience_image": "audience.jpg", "ptz_image": "ptz.jpg"},
    }, indent=1))
    full = folder / "full_sync.json"
    full.write_text(json.dumps({
        "schema_version": 2, "status": "accepted", "approval_status": "approved",
        "purpose": "full multi-pose Audience-to-PTZ synchronization map",
        "method": "virtual stage: ray-cast correspondences, RANSAC homography per pose",
        "created_at": stamp.isoformat(), "reference_calibration": "reference/calibration.json",
        "poses": poses, "accepted_poses": len(poses), "total_poses": len(poses),
        "structural_markers": markers, "structural_marker_count": len(markers), "motion_authority": False,
    }, indent=1))
    (folder / "full_sync.review.json").write_text(json.dumps({
        "schema_version": 1, "map_path": str(full), "approval_status": "approved", "excluded_marker_ids": [],
        "updated_at": stamp.isoformat(), "approved_at": stamp.isoformat()}, indent=1))
    registry = home / "calibration"
    registry.mkdir(parents=True, exist_ok=True)
    (registry / "active-map.json").write_text(json.dumps({
        "schema_version": 1, "active_map": str(full), "activated_at": stamp.isoformat(), "history": []}, indent=1))
    return full


def install_reference_images(full_sync: Path, audience_jpg: bytes, ptz_jpg: bytes) -> None:
    folder = full_sync.parent / "reference"
    (folder / "audience.jpg").write_bytes(audience_jpg)
    (folder / "ptz.jpg").write_bytes(ptz_jpg)


def load_geometry(home: Path):
    """Through the app's own loader."""
    from production_hub.tracking.ptz_geometry import PtzGeometryModel
    return PtzGeometryModel.load_active(home)


def copy_placeholder_images(full_sync: Path) -> None:
    folder = full_sync.parent / "reference"
    blank = np.full((SIZE[1], SIZE[0], 3), 90, np.uint8)
    for name in ("audience.jpg", "ptz.jpg"):
        if not (folder / name).exists():
            cv2.imwrite(str(folder / name), blank)

