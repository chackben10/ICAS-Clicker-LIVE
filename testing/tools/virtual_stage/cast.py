"""Actors: people cut out of the recordings, measured for the simulator.

Each sprite is a photo of a real person with Vision's joints. The cast file
adds, per sprite, where the head top and feet are, a sampled silhouette (for
occlusion and the true extent, hands included) and how many metres a pixel
is once the person is given a real height. Actors group sprites of the same
person by what they are doing (standing, walking, gesturing, seated).
"""
from __future__ import annotations

import json
from functools import lru_cache

import cv2
import numpy as np

from testing.tools.virtual_stage.paths import PEOPLE_DIR

# Hand-picked from the 2026-10 recordings (extract_people.py output). Each
# list is one person; the first "stand" sprite is their default.
ACTORS: dict[str, dict] = {
    "gray_jacket": {
        "height": 1.78,
        "stand": ["20261025-134600-540340-ptz-002040-0", "20261025-134600-540340-ptz-001920-0"],
        "walk": ["20261025-134600-540340-ptz-000600-0", "20261025-134600-540340-ptz-000720-0",
                 "20261025-134600-540340-ptz-001200-0", "20261025-134600-540340-ptz-001320-0",
                 "20261025-134600-540340-ptz-002520-0", "20261025-134600-540340-ptz-003000-0"],
        "gesture": ["20261025-134600-540340-ptz-000600-0"],
        # Appearance references under today's light, for recreate.py.
        "reference": ["20261025-134600-540340-ptz-001560-0", "20261025-134600-540340-ptz-001680-0",
                      "20261025-134600-540340-ptz-002160-0", "20261025-134600-540340-ptz-002970-0",
                      "20261025-134600-540340-ptz-003000-0", "20261025-134600-540340-ptz-004980-1",
                      "20261025-134600-540340-ptz-005010-1", "20261025-134600-540340-ptz-006120-0"],
    },
    "dark_coat": {
        "height": 1.62,
        "stand": ["20261018-151826-788036-ptz-001080-0", "20261018-151826-788036-ptz-001440-0",
                  "20261018-151826-788036-ptz-003960-0"],
        "walk": ["20261018-151826-788036-ptz-000960-0", "20261018-151826-788036-ptz-002040-0",
                 "20261018-151826-788036-ptz-002520-0", "20261018-151826-788036-ptz-003720-0",
                 "20261018-151826-788036-ptz-000840-0", "20261018-151826-788036-ptz-001560-0"],
        "gesture": ["20261018-151826-788036-ptz-002040-0"],
    },
    "olive_jacket": {
        "height": 1.75,
        "stand": ["20261011-140345-139096-ptz-003840-0", "20261011-140345-139096-ptz-003960-0"],
        "walk": ["20261011-140345-139096-ptz-004080-0", "20261011-140345-139096-ptz-003960-0"],
    },
    "white_saree": {"height": 1.58, "stand": ["20261011-140345-139096-ptz-003960-1"]},
    "white_jacket": {"height": 1.60, "stand": ["20261018-143807-556804-audience-001320-0"]},
    "masked_coat": {"height": 1.60, "stand": ["20261018-143807-556804-ptz-003000-0"]},
    # Shawl and long dress, the second person in the 2026-10-25 tests
    # (recreate.classify_sprites, full-body cut-outs from test R).
    "shawl": {
        "height": 1.60,
        "stand": ["20261025-134600-540340-ptz-004680-0", "20261025-134600-540340-ptz-004530-0"],
        "walk": ["20261025-134600-540340-ptz-004260-0", "20261025-134600-540340-ptz-004290-0",
                 "20261025-134600-540340-ptz-004590-0", "20261025-134600-540340-ptz-004620-0",
                 "20261025-134600-540340-ptz-004650-0", "20261025-134600-540340-ptz-004710-0",
                 "20261025-134600-540340-ptz-004740-0", "20261025-134600-540340-ptz-004770-0",
                 "20261025-134600-540340-ptz-004830-0", "20261025-134600-540340-ptz-004860-0"],
    },
}

SILHOUETTE_COLUMNS, SILHOUETTE_ROWS = 14, 34


def _measure(sprite_id: str) -> dict | None:
    meta_path = PEOPLE_DIR / f"{sprite_id}.json"
    image_path = PEOPLE_DIR / f"{sprite_id}.png"
    if not meta_path.is_file() or not image_path.is_file():
        return None
    meta = json.loads(meta_path.read_text())
    image = cv2.imread(str(image_path), cv2.IMREAD_UNCHANGED)
    alpha = image[:, :, 3] > 128
    h, w = alpha.shape
    rows = np.nonzero(alpha.any(axis=1))[0]
    top, bottom = rows[0] / h, (rows[-1] + 1) / h
    samples = []
    for j in range(SILHOUETTE_ROWS):
        for i in range(SILHOUETTE_COLUMNS):
            x, y = (i + 0.5) / SILHOUETTE_COLUMNS, (j + 0.5) / SILHOUETTE_ROWS
            if alpha[min(h - 1, int(y * h)), min(w - 1, int(x * w))]:
                samples.append([round(x, 4), round(y, 4)])
    # Columns of the alpha edge, so the extent includes thin hands and arms.
    cols = np.nonzero(alpha.any(axis=0))[0]
    for x_px in (cols[0], cols[-1]):
        ys = np.nonzero(alpha[:, x_px])[0]
        samples.append([round((x_px + 0.5) / w, 4), round((ys.mean() + 0.5) / h, 4)])
    samples.append([round(float(np.nonzero(alpha[rows[0]])[0].mean() + 0.5) / w, 4), round(top, 4)])
    return {"id": sprite_id, "file": meta["file"], "size": [w, h], "joints": meta["joints"],
            "full_body": meta["full_body"], "top": round(top, 4), "bottom": round(bottom, 4),
            "silhouette": samples}


@lru_cache(maxsize=1)
def load_cast() -> dict:
    """{"sprites": {id: measured}, "actors": {name: {...}}} for what exists on disk."""
    sprites, actors = {}, {}
    for name, spec in ACTORS.items():
        groups = {}
        for group in ("stand", "walk", "gesture", "seated", "reference"):
            ids = []
            for sprite_id in spec.get(group, []):
                if sprite_id not in sprites:
                    measured = _measure(sprite_id)
                    if measured is None:
                        continue
                    sprites[sprite_id] = measured
                ids.append(sprite_id)
            groups[group] = ids
        if groups["stand"]:
            actors[name] = {"height": spec["height"], **groups}
    # Upper-body cut-outs (cropped by the frame bottom) become congregants
    # seated in the pews: the pew back hides where the picture ends.
    index_path = PEOPLE_DIR / "index.json"
    seated = []
    if index_path.is_file():
        for meta in json.loads(index_path.read_text()):
            joints = meta["joints"]
            if (not meta["full_body"] and "bottom" in meta["touches_edge"] and "top" not in meta["touches_edge"]
                    and "head" in joints and ("left_shoulder" in joints or "right_shoulder" in joints)
                    and 0.45 < meta["size"][0] / meta["size"][1] < 1.1 and meta["size"][1] >= 200):
                shoulder = joints.get("left_shoulder", joints.get("right_shoulder"))
                if 0.15 < shoulder[1] < 0.45:
                    seated.append(meta["id"])
    for k, sprite_id in enumerate(seated[::max(1, len(seated) // 10)][:10]):
        measured = _measure(sprite_id)
        if measured is not None:
            sprites[sprite_id] = measured
            actors[f"congregant_{k}"] = {"height": 1.65, "stand": [sprite_id], "walk": [], "gesture": [],
                                         "seated": [sprite_id], "upper_body": True}
    return {"sprites": sprites, "actors": actors}


def sprite_world_size(sprite: dict, height: float, upper_body: bool = False) -> tuple[float, float, float]:
    """(width, height, feet offset) in metres for a billboard of this sprite.

    A full-body sprite's head-top-to-feet span is the person's height. An
    upper-body sprite is scaled so head top to shoulders is 0.20 of it, and
    its bottom is wherever that puts it (below a pew back).
    """
    w, h = sprite["size"]
    if upper_body or not sprite["full_body"]:
        shoulder = sprite["joints"].get("left_shoulder") or sprite["joints"].get("right_shoulder")
        span = max(0.05, (shoulder[1] if shoulder else 0.3) - sprite["top"])
        metres_per_image = 0.20 * height / span
    else:
        metres_per_image = height / max(0.1, sprite["bottom"] - sprite["top"])
    image_h = metres_per_image
    image_w = metres_per_image * w / h
    feet_offset = (1.0 - sprite["bottom"]) * image_h  # padding below the feet
    return image_w, image_h, feet_offset
