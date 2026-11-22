"""Fit the room and both cameras to the real calibration photos.

Landmarks were read by hand off the live calibration sweep
(calibration-sweeps/20260811-165212): the reference Audience photo, the PTZ
reference pose (43713, 33946, 2238) and the PTZ structural-wide pose (43713,
33946, 1365), all 1920x1080. The same physical points (table corners and
feet, pulpit cap, side-block corners, pew aisle-end posts, door frames) appear
in several photos, so one least-squares fit solves for the Audience camera,
the PTZ mount (position, pan centre, tilt level, lens scale per zoom) and the
room dimensions that could not be measured. The pew spacing (a standard
0.95 m) sets the scale; the table is 0.86 m high.

  python3 -m testing.tools.virtual_stage.fit_room      # prints the fit and residuals
"""
from __future__ import annotations

import json
import math

import numpy as np

from production_hub.integrations.panasonic_awp import speed_model

U = 121.4
TABLE_TOP, PEW_END = 0.86, 0.95

VENUE0 = {"tw": 0.72, "zt": 1.05, "wp": 0.30, "hp": 1.15, "zp": -1.80, "b": 1.5, "h": 0.55, "xl": -4.6, "xr": 4.6,
          "z0": 2.0, "s": 0.95, "a": 0.78, "dxr": 3.45, "dxl": -4.35, "zw": -3.6}
AUD0 = {"x": 0.0, "y": 4.25, "z": 11.4, "yaw": 0.0, "pitch": 24.0, "hfov": 92.0}
PTZ0 = {"x": 0.0, "y": 3.45, "z": 12.6, "pan_center": 43712.0, "tilt_level": 32768.0, "k2238": 1.0, "k1365": 1.0}


# What is known about the layout from the photos, as hard-ish ranges (metres).
# The photos leave one direction loose: camera distance trades against lens
# width (a dolly zoom) for <0.5 px. Inside these ranges the fit lands where
# the PTZ lens agrees with speed_model's measured frame widths (scale ~0.96
# at zoom 2238); that is the solution venue.py and optics.py use.
RANGES = {"zt": (0.3, 1.8), "zp": (-3.0, -1.2), "z0": (1.2, 3.5), "tw": (0.6, 0.9), "hp": (1.0, 1.4)}


def points(v: dict) -> dict:
    p = {
        "table_tl": (-v["tw"], TABLE_TOP, v["zt"]), "table_tr": (v["tw"], TABLE_TOP, v["zt"]),
        "table_fl": (-v["tw"] + 0.02, 0.0, v["zt"]), "table_fr": (v["tw"] - 0.02, 0.0, v["zt"]),
        "pulpit_l": (-v["wp"], v["h"] + v["hp"], v["zp"]), "pulpit_r": (v["wp"], v["h"] + v["hp"], v["zp"]),
        "lblock_in_top": (-v["b"], v["h"], 0.0), "lblock_in_bot": (-v["b"], 0.0, 0.0),
        "rblock_in_top": (v["b"], v["h"], 0.0), "rblock_in_bot": (v["b"], 0.0, 0.0),
        "lblock_out_top": (v["xl"], v["h"], 0.0), "rblock_out_top": (v["xr"], v["h"], 0.0),
        "rdoor_top": (v["dxr"], v["h"] + 2.1, v["zw"]), "rdoor_bot": (v["dxr"], v["h"], v["zw"]),
        "ldoor_top": (v["dxl"], v["h"] + 2.1, v["zw"]),
    }
    for k in range(1, 9):
        z = v["z0"] + (k - 1) * v["s"] + 0.3
        p[f"pew{k}_l"] = (-v["a"], PEW_END, z)
        p[f"pew{k}_r"] = (v["a"], PEW_END, z)
    return p


# Pixel positions (1920x1080) read off the photos.
AUDIENCE_PX = {
    "table_tl": (876, 233), "table_tr": (1049, 233), "table_fl": (885, 337), "table_fr": (1042, 337),
    "pulpit_l": (930, 102), "pulpit_r": (989, 102),
    "lblock_in_top": (820, 241), "lblock_in_bot": (820, 275), "rblock_in_top": (1092, 241), "rblock_in_bot": (1092, 277),
    "lblock_out_top": (600, 241), "rblock_out_top": (1480, 242),
    "rdoor_top": (1305, 40), "ldoor_top": (485, 38),
    "pew1_l": (840, 262), "pew1_r": (1067, 262), "pew2_l": (828, 290), "pew2_r": (1080, 290),
    "pew3_l": (820, 325), "pew3_r": (1090, 325), "pew4_l": (805, 373), "pew4_r": (1105, 375),
    "pew5_l": (765, 435), "pew5_r": (1140, 435), "pew6_l": (728, 523), "pew6_r": (1185, 523),
    "pew7_l": (668, 650), "pew7_r": (1245, 650), "pew8_l": (570, 865), "pew8_r": (1345, 860),
}
PTZ_REF_PX = {  # pose (43713, 33946, 2238)
    "table_tl": (697, 700), "table_tr": (1120, 700), "table_fl": (707, 960), "table_fr": (1112, 960),
    "pulpit_l": (838, 365), "pulpit_r": (980, 365),
    "lblock_in_top": (575, 702), "lblock_in_bot": (575, 868), "rblock_in_top": (1245, 702), "rblock_in_bot": (1250, 860),
    "rdoor_top": (1765, 197), "rdoor_bot": (1765, 585),
    "pew1_l": (590, 835), "pew1_r": (1145, 832), "pew2_l": (540, 945), "pew2_r": (1160, 940),
}
PTZ_WIDE_PX = {  # pose (43713, 33946, 1365)
    "table_tl": (812, 616), "table_tr": (1052, 616), "table_fl": (817, 771), "table_fr": (1041, 771),
    "pulpit_l": (894, 438), "pulpit_r": (972, 438),
    "lblock_in_top": (747, 628), "lblock_in_bot": (747, 714), "rblock_in_top": (1120, 632), "rblock_in_bot": (1120, 714),
    "lblock_out_top": (448, 628), "rdoor_top": (1417, 348), "rdoor_bot": (1417, 558), "ldoor_top": (330, 359),
    "pew1_l": (757, 705), "pew1_r": (1066, 705), "pew2_l": (728, 763), "pew2_r": (1077, 765),
}


def project(position, yaw, pitch, hfov, point):
    y, p = math.radians(yaw), math.radians(pitch)
    sy, cy, sp, cp = math.sin(y), math.cos(y), math.sin(p), math.cos(p)
    forward = np.array([sy * cp, -sp, -cy * cp])
    right = np.array([cy, 0.0, sy])
    up = np.array([sy * sp, cp, -cy * sp])
    d = np.asarray(point) - np.asarray(position)
    tx = math.tan(math.radians(hfov) / 2)
    ty = tx * 9 / 16
    z = d @ forward
    return np.array([(0.5 + (d @ right) / (2 * tx * z)) * 1920, (0.5 - (d @ up) / (2 * ty * z)) * 1080])


def ptz_view(c, pan, tilt, zoom):
    k = c["k2238"] if zoom > 1800 else c["k1365"]
    hfov = speed_model.frame_units("pan", zoom) * k / U
    return (c["x"], c["y"], c["z"]), (c["pan_center"] - pan) / U, (tilt - c["tilt_level"]) / U, hfov


KEYS = [("v", k) for k in VENUE0] + [("a", k) for k in AUD0] + [("p", k) for k in PTZ0]


def unpack(x):
    out = {"v": {}, "a": {}, "p": {}}
    for (group, key), value in zip(KEYS, x):
        out[group][key] = value
    return out


def residuals(x):
    c = unpack(x)
    pts = points(c["v"])
    a = c["a"]
    r = []
    for name, px in AUDIENCE_PX.items():
        weight = 0.5 if name.startswith("pew") else 1.0
        r.extend(weight * (project((a["x"], a["y"], a["z"]), a["yaw"], a["pitch"], a["hfov"], pts[name]) - px))
    for table, pose in ((PTZ_REF_PX, (43713, 33946, 2238)), (PTZ_WIDE_PX, (43713, 33946, 1365))):
        position, yaw, pitch, hfov = ptz_view(c["p"], *pose)
        for name, px in table.items():
            weight = 0.5 if name.startswith("pew") else 1.0
            r.extend(weight * (project(position, yaw, pitch, hfov, pts[name]) - px))
    # Weak priors keep unobserved directions sensible.
    v = c["v"]
    # Pew spacing (a standard 0.95 m) sets the scale; the pulpit stands
    # behind the table, on the deck.
    r.extend([20 * (v["h"] - 0.55), 400 * (v["s"] - 0.95), 30 * (c["p"]["x"] - a["x"]),
              100 * max(0.0, v["zp"] - (v["zt"] - 1.5)), 100 * max(0.0, v["zt"] - v["z0"])]
             + [200 * max(0.0, lo - v[k]) + 200 * max(0.0, v[k] - hi) for k, (lo, hi) in RANGES.items()])
    return np.array(r)


def fit(iterations: int = 200):
    x = np.array([{"v": VENUE0, "a": AUD0, "p": PTZ0}[g][k] for g, k in KEYS], float)
    lam = 1e-2
    cost = float((residuals(x) ** 2).sum())
    for _ in range(iterations):
        r = residuals(x)
        J = np.empty((len(r), len(x)))
        for i in range(len(x)):
            step = 1e-4 * max(1.0, abs(x[i]))
            dx = x.copy()
            dx[i] += step
            J[:, i] = (residuals(dx) - r) / step
        A = J.T @ J
        g = J.T @ r
        while True:
            delta = np.linalg.solve(A + lam * np.diag(np.diag(A) + 1e-9), -g)
            trial = x + delta
            new = float((residuals(trial) ** 2).sum())
            if new < cost:
                x, cost, lam = trial, new, max(1e-7, lam / 3)
                break
            lam *= 4
            if lam > 1e8:
                return unpack(x), cost
        if np.abs(delta).max() < 1e-7:
            break
    return unpack(x), cost


def main() -> None:
    c, cost = fit()
    r = residuals(np.array([c[g][k] for g, k in KEYS]))
    n = len(AUDIENCE_PX) + len(PTZ_REF_PX) + len(PTZ_WIDE_PX)
    errors = np.hypot(r[: 2 * n: 2], r[1: 2 * n: 2])
    print(json.dumps({g: {k: round(v, 4) for k, v in c[g].items()} for g in c}, indent=1))
    print(f"landmark error px: median {np.median(errors):.1f}  p90 {np.quantile(errors, .9):.1f}  max {errors.max():.1f}")
    names = list(AUDIENCE_PX) + list(PTZ_REF_PX) + list(PTZ_WIDE_PX)
    for i, name in enumerate(names):
        print(f"  {name:16s} {'aud' if i < len(AUDIENCE_PX) else 'ref' if i < len(AUDIENCE_PX) + len(PTZ_REF_PX) else 'wide'} "
              f"dx {r[2 * i]:6.1f} dy {r[2 * i + 1]:6.1f}")
    worst = np.argsort(-errors)[:6]
    print("worst:", ", ".join(f"{names[i]}@{'aud' if i < len(AUDIENCE_PX) else 'ptz'} {errors[i]:.0f}px" for i in worst))


if __name__ == "__main__":
    main()
